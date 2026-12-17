"""编排：本体路由 → 白名单工具 → 以图作答 → 证据校验；可选的 LLM 仅改写，不生成事实。"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .guardrails import check_input, check_output, pii_redact, risk_levels, rule_catalog, validate_answer
from .kg import KnowledgeGraph
from .memory import AgentMemory, PgMemoryStore
from .review import KnowledgeReview
from .rag import HybridRetriever
from .route import REL, Route, route_question
from .tools import ToolError, ToolRegistry

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / "config.env", override=True)


class DAAgent:
    def __init__(self, kg: KnowledgeGraph | None = None, retriever: HybridRetriever | None = None, *, use_llm: bool | None = None):
        self.kg = kg or KnowledgeGraph()
        self.retriever = retriever or HybridRetriever().index()
        dsn = os.getenv("DATABASE_URL") if os.getenv("AGENT_MEMORY_DB", "auto") != "off" else None
        self.store = PgMemoryStore(dsn) if dsn else None
        self.memory = AgentMemory(self.store)
        self.review = KnowledgeReview(database_url=dsn, store_in_db=bool(self.store and self.store.enabled), memory=self.memory)
        self.registry = ToolRegistry(self.kg, self.retriever)
        self._clarify: dict[str, dict[str, Any]] = {}
        self.use_llm = use_llm if use_llm is not None else os.getenv("LLM_EXPRESSION", "auto") != "off"
        self.model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
        self.last_model_status = "未请求"

    def _citations(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"id": i + 1, "subgraph_source": item["source"], "citation": item.get("citation", f"[{i + 1}]"), "locator": item.get("citation_id", ""), "text": item["text"], "version": item.get("version", self.kg.version)} for i, item in enumerate(items)]

    def _docs(self, query: str, trace: list[dict[str, Any]], route: Route, k: int = 3) -> list[dict[str, Any]]:
        result = self.registry.call("doc_search", {"query": query, "k": k, "relations": route.relations}, route, trace)
        return result.get("items", [])

    def _clarify_answer(self, session_id: str | None, question: str, trace: list[dict[str, Any]]) -> dict[str, Any] | None:
        prior = self._clarify.get(session_id or "")
        if not prior:
            return None
        route = route_question(question, self.kg.candidates())
        if route.formulas or route.clauses:
            # A new question naming its own formulas or clause starts a new task, not a clarification follow-up.
            return None
        if not re.search(r"有汗|汗出|无汗|恶风|偏有汗|偏无汗", question):
            return None
        formulas = prior.get("formulas", [])
        if len(formulas) < 2:
            return None
        self._clarify.pop(session_id or "", None)
        follow = self._formal_answer(f"{formulas[0]}与{formulas[1]}鉴别", trace, prefer_pair=formulas[:2])
        follow["answer"] = f"根据你补充的汗出线索（{question.strip()[:20]}）：\n\n{follow['answer']}"
        return follow

    def _formal_answer(self, question: str, trace: list[dict[str, Any]], *, prefer_pair: list[str] | None = None) -> dict[str, Any]:
        route = route_question(question, self.kg.candidates())
        if prefer_pair and all(f in route.formulas for f in prefer_pair):
            route.formulas = list(prefer_pair) + [f for f in route.formulas if f not in prefer_pair]
            route.relations = ["contrastsWith"]
        # 教学规则：相近方且症状信息不足时先澄清「有汗 / 无汗」；用户已给出汗出线索时再按鉴别线索回答，不自行裁决条文 14 林亿按语。
        ambiguous_pair = (not prefer_pair and len(route.formulas) >= 2 and {"桂枝加葛根汤", "葛根汤"} <= set(route.formulas)
                          and "contrastsWith" in route.relations and "composedOf" not in route.relations
                          and re.search(r"鉴别|区别|对比|异同|分别|一样吗|不同", question))
        if ambiguous_pair and not re.search(r"有汗|汗出|无汗|自汗", question):
            pair = ["桂枝加葛根汤", "葛根汤"]
            route.formulas = pair + [f for f in route.formulas if f not in pair]
            route.relations = ["contrastsWith"]
            graph_rows = self.registry.call("query_graph", {"relation": "contrastsWith", "formula": pair[0], "compare_with": pair[1]}, route, trace).get("rows", [])
            if not graph_rows:
                return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
            row = graph_rows[0]
            props = row.get("props", {})
            raw = str(props.get("source", ""))
            if not raw or not props.get("differentiator"):
                return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
            doc_result = self.registry.call("doc_search", {"query": question, "k": 3}, route, trace)
            doc_items = doc_result.get("items", [])[:2]
            citations = [{"id": 1, "subgraph_source": raw, "citation": "[1]", "locator": raw, "description": str(props["differentiator"]), "kind": "graph", "text": f"{pair[0]}与{pair[1]}鉴别：{props['differentiator']}；{props.get('note','')}", "version": self.kg.version}]
            for d in doc_items:
                citations.append({"id": len(citations)+1, "subgraph_source": d["source"], "citation": f"[{len(citations)+1}]", "locator": d["citation_id"], "description": d["text"], "kind": "corpus", "text": d["text"], "version": d["version"]})
            if props.get("note"):
                answer = f"**{pair[0]}与{pair[1]}的鉴别线索**：{props['differentiator']} [{1}]。\n\n条文 14 按语（两版并列，不裁决）：{props['note']} [{1}]。\n\n请结合具体条文的汗出与否继续追问；本助手不提供个人诊疗建议。"
            else:
                answer = f"**{pair[0]}与{pair[1]}的鉴别线索**：{props['differentiator']} [{1}]。\n\n请结合具体条文的汗出与否继续追问；本助手不提供个人诊疗建议。"
            checked, ok, why = validate_answer(answer, citations, facts_text=" ".join(x["text"] for x in citations), no_evidence=False)
            return self._reply(checked if ok else "无法确定", citations if ok else [], route, trace, clarification={"formulas": pair} if ok else None, model_status="未调用（澄清题）", validation={"ok": ok, "reason": why})
        if not route.tools:
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        if any(x in question for x in ("什么组成", "由什么组成", "成分", "成分是什么")) or not route.relations:
            if "矛盾" in question or "组成" in question or "哪些药" in question:
                if route.formulas:
                    route.relations = ["composedOf"]
                else:
                    docs = self._docs(question, trace, route, 3)
                    return self._from_docs(question, docs, route, trace)
        if route.relations:
            return self._graph_question(question, route, trace)
        docs = self._docs(question, trace, route, 3)
        return self._from_docs(question, docs, route, trace)

    def _from_docs(self, question: str, docs: list[dict[str, Any]], route: Route, trace: list[dict[str, Any]]) -> dict[str, Any]:
        if not docs:
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        c = self._citations(docs[:3])
        points = [f"{i + 1}. 原文摘录（{d['citation_id']}）：{d['text'].strip()} [{i + 1}]" for i, d in enumerate(docs[:3])]
        # 语料摘录本身仅是检索得到的原文，必须可核对且不替用户推断超纲结论。
        answer = "以下为检索到的原文线索（只按原文摘录，不代替鉴定）：\n" + "\n".join(points)
        answer, ok, why = validate_answer(answer, c, facts_text=" ".join(d["text"] for d in docs), no_evidence=False)
        return self._reply(answer, c, route, trace, clarification=None, model_status="未调用", validation={"ok": ok, "reason": why})

    def _compositions(self, formulas: list[str], route: Route, trace: list[dict[str, Any]]) -> dict[str, Any]:
        blocks: list[str] = []
        citations: list[dict[str, Any]] = []
        for formula in formulas:
            args = {"relation": "composedOf", "formula": formula}
            rows = self.registry.call("query_graph", args, route, trace).get("rows", [])
            if not rows:
                blocks.append(f"**{formula}组成**：图谱未登记该方组成，无法确定。")
                continue
            entries: list[str] = []
            missing: list[str] = []
            for row in sorted(rows, key=lambda r: r["target_label"]):
                props = row["props"]
                dose = props.get("dose", "")
                prep = f"，{props['preparation']}" if props.get("preparation") else ""
                raw = props.get("source", "")
                if not raw or not dose:
                    missing.append(row["target_label"])
                    continue
                text = f"{formula} 组成：{row['target_label']}（{dose}{prep}）"
                idx = next((i["id"] for i in citations if i.get("description") == text and i.get("locator") == raw), None)
                if idx is None:
                    citations.append({"id": len(citations) + 1, "description": text, "locator": raw, "subgraph_source": raw, "kind": "graph", "text": text, "version": raw})
                    idx = len(citations)
                entries.append(f"- {row['target_label']}：{dose}{prep} [{idx}]")
            if entries:
                blocks.append(f"**{formula}组成（原文剂量）**\n" + "\n".join(entries))
            if missing:
                text = f"{formula} composedOf：{'、'.join(missing)}"
                citations.append({"id": len(citations) + 1, "description": text, "locator": "ontology/data.ttl", "subgraph_source": "ontology/data.ttl", "kind": "graph", "text": text, "version": "ontology/data.ttl"})
                blocks.append(f"**{formula}组成（仅列药名）**：{'、'.join(missing)} [{len(citations)}]。本图谱未收载这些药味的逐味原文剂量，因此不列剂量。")
        if not blocks:
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        answer = "\n\n".join(blocks)
        facts = " ".join(x["text"] for x in citations)
        checked, ok, why = validate_answer(answer, citations, facts_text=facts, no_evidence=False)
        return self._express_and_reply(checked, citations, route, trace, facts=facts, validation={"ok": ok, "reason": why})

    def _graph_question(self, question: str, route: Route, trace: list[dict[str, Any]]) -> dict[str, Any]:
        rows: dict[str, list[dict[str, Any]]] = {}
        formula = route.formulas[0] if route.formulas else None
        compare = route.formulas[1] if len(route.formulas) > 1 else None
        known_relations = [r for r in route.relations if r in REL]

        if "composedOf" in known_relations and len(route.formulas) > 1 and route.relations == ["composedOf"]:
            return self._compositions(route.formulas, route, trace)

        def query(relation: str, **kw: Any) -> list[dict[str, Any]]:
            args = {"relation": relation, **{k: v for k, v in kw.items() if v is not None}}
            out = self.registry.call("query_graph", args, route, trace)
            value = out.get("rows", [])
            rows[relation] = value
            return value

        # "每条条文的主症与桂枝汤主治的交集"由两个工具结果求交，不是模型推断。
        if "symptomOfClause" in known_relations and route.clauses and "treats" in known_relations and ("条文" in question or "主症" in question):
            clause_rows = query("symptomOfClause", clause=route.clauses[0])
            if formula:
                treats = query("treats", formula=formula)
                both = [r for r in clause_rows if any(t["target"] == r["target"] for t in treats)]
                rows["intersection"] = both
            else:
                # 只有条文时，查语料并输出原文；不生成病因。
                docs = self._docs(question, trace, route, 3)
                if not clause_rows:
                    return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
                cid = self.kg.clause_uri.get(str(route.clauses[0]))
                c = [{"id": 1, "subgraph_source": self.kg.sources.get(cid or "", ""), "citation": "[1]", "locator": self.kg.sources.get(cid or "", "") or f"ontology/data.ttl#clause{route.clauses[0]}", "kind": "graph", "text": self.kg.clause_texts.get(cid or "", ""), "version": self.kg.version}]
                answer = "、".join(f"**{r['target']}**" for r in clause_rows) + f"。以上为条文 {route.clauses[0]} 的主症 [1]。"
                if docs:
                    answer += "\n\n原文线索：" + docs[0]["text"].strip()[:220] + " [2]"
                    c.extend(self._citations(docs[:1])[1:])
                    c[1]["id"], c[1]["citation"] = 2, "[2]"
                checked, ok, why = validate_answer(answer, c, facts_text=" ".join(x.get("text", "") for x in c), no_evidence=False)
                return self._reply(checked if ok else "无法确定", c if ok else [], route, trace, clarification=None, model_status="未调用", validation={"ok": ok, "reason": why})
        if "composedOf" in known_relations and formula:
            if compare and set(route.formulas) == {"桂枝加葛根汤", "葛根汤"} and "contrastsWith" in known_relations:
                return self._compositions(route.formulas, route, trace)
            query("composedOf", formula=formula)
        if "modifies" in known_relations and formula:
            query("modifies", formula=formula)
        unpaired_contrast = False
        if "contrastsWith" in known_relations and formula:
            if compare:
                rows["contrastsWith"] = query("contrastsWith", formula=formula, compare_with=compare)
            else:
                found = query("contrastsWith", formula=formula)
                rows["contrastsWith"] = found if found else []
                unpaired_contrast = not found
        if "contraindicatedFor" in known_relations and formula:
            query("contraindicatedFor", formula=formula)
        if "citedIn" in known_relations and formula and not (route.clauses and "symptomOfClause" in known_relations):
            query("citedIn", formula=formula)
        if "represents" in known_relations:
            pattern_names = {info["name"] for info in self.kg.concepts.values() if info["type"] == "Pattern"}
            pattern_aliases = {alias: canonical for alias, canonical in self.kg.aliases.items() if canonical in pattern_names or alias in pattern_names}
            found_pattern = next((pattern_aliases[f] for f in route.features if f in pattern_aliases), None)
            if found_pattern:
                pid = self.kg.norm_to_uri.get(found_pattern, "")
                rows["represents"] = self.kg.query("represents", feature=found_pattern)["rows"] or [self.kg._record(e) for e in self.kg.edges if e["relation"] == "represents" and e["source"] == pid]
                if not rows["represents"]:
                    rows["patternMissing"] = [{"target_label": found_pattern}]
        if "treats" in known_relations and formula and not (route.clauses and "symptomOfClause" in known_relations and ("条文" in question or "主症" in question)) and not ("citedIn" in known_relations and ("条文" in question or "哪几条" in question)):
            query("treats", formula=formula)
        if "treats" in known_relations and route.features and not formula:
            rows["treats"] = []
            for feat in route.features:
                for edge in self.kg.edges:
                    if edge["relation"] == "treats" and self.kg.label(edge["target"]) == feat:
                        rows["treats"].append(self.kg._record(edge))
        if "contrastsWith" in known_relations or "modifies" in known_relations:
            if formula:
                expanded = self.registry.call("expand_graph", {"seed": formula, "depth": 2}, route, trace)
                if formula in self.kg.names():
                    self.registry.call("subgraph", {"formula": formula, "depth": 2}, route, trace)
                rows["expansion"] = expanded.get("edges", [])
        if len(route.formulas) > 1 and set(route.relations) <= {"modifies", "contrastsWith"} and not (rows.get("modifies") or rows.get("contrastsWith")):
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        if "contrastsWith" in known_relations and formula and not compare and not rows.get("contrastsWith") and not rows.get("modifies"):
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        docs = self._docs(question, trace, route, 4)
        if clause_only := (route.clauses and not formula and not rows.get("symptomOfClause")):
            clause_no = route.clauses[0]
            for edge in self.kg.edges:
                if edge["relation"] == "citedIn" and self.kg.label(edge["target"]) == str(clause_no):
                    rows.setdefault("citedByClause", []).append(self.kg._record(edge))
            for edge in self.kg.edges:
                if edge["relation"] == "symptomOfClause" and self.kg.label(edge["source"]) == str(clause_no):
                    rows.setdefault("clauseSymptoms", []).append(self.kg._record(edge))
        if unpaired_contrast:
            as_tgt = [self.kg._record(e) for e in self.kg.edges if e["relation"] == "contrastsWith" and self.kg.label(e["target"]) == formula]
            if as_tgt:
                rows["contrastsWith"] = as_tgt
        if not any(rows.get(k) for k in ("composedOf", "modifies", "contrastsWith", "contraindicatedFor", "citedIn", "treats", "intersection", "expansion", "represents", "patternMissing", "citedByClause", "clauseSymptoms")):
            return self._from_docs(question, docs, route, trace)
        if len(route.formulas) > 1 and set(route.relations) <= {"modifies", "contrastsWith"} and not (rows.get("modifies") or rows.get("contrastsWith")):
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        if rows.get("represents"):
            formula_from_pattern = next((r["target_label"] if r["relation"] == "represents" and self.kg.label(r["source"]) in {c["name"] for c in self.kg.concepts.values() if c["type"] == "Pattern"} else r["source_label"] for r in rows["represents"] if r["relation"] == "represents"), "")
            if formula_from_pattern in self.kg.names() and not rows.get("composedOf"):
                rows["composedOf"] = self.registry.call("query_graph", {"relation": "composedOf", "formula": formula_from_pattern}, route, trace).get("rows", [])
        if "contraindicatedFor" in known_relations and rows.get("contraindicatedFor"):
            rows.pop("citedIn", None)
            if route.clauses:
                for clause_no in route.clauses:
                    rows.setdefault("clauses", []).append(self.registry.call("query_graph", {"relation": "citedIn", "formula": formula, "clause": clause_no} if formula else {"relation": "symptomOfClause", "clause": clause_no}, route, trace).get("rows", []))
        return self._synthesize(question, route, rows, docs, trace)

    def _synthesize(self, question: str, route: Route, rows: dict[str, list[dict[str, Any]]], docs: list[dict[str, Any]], trace: list[dict[str, Any]]) -> dict[str, Any]:
        # Every clause in prose is sourced by a numbered graph edge/source or a corpus snippet. No facts without evidence.
        c: list[dict[str, Any]] = []

        def cite(description: str, raw_source: str, *, clause: int | None = None, kind: str = "graph") -> int:
            for existing in c:
                if existing["description"] == description and existing["locator"] == raw_source:
                    return existing["id"]
            c.append({"id": len(c) + 1, "description": description, "locator": raw_source, "subgraph_source": raw_source, "clause": clause, "kind": kind, "text": description, "version": raw_source})
            return len(c)

        graph_lines: list[str] = []
        formulas = route.formulas
        if rows.get("patternMissing"):
            graph_lines.append(f"**{rows['patternMissing'][0]['target_label']}**：本图谱登记该证候概念，但没有从证候到方剂的可追溯关系；因此无法确定对应的方剂。")
        if rows.get("represents"):
            for r in rows["represents"]:
                source_text = self.kg.sources.get(r["source"], "ontology/data.ttl")
                n = cite(f"{r['source_label']} 对应 {r['target_label']}", source_text or "ontology/data.ttl")
                graph_lines.append(f"**{r['source_label']}对应方剂**：{r['target_label']}。来源：{source_text or 'ontology/data.ttl'} [{n}]")
        if rows.get("composedOf"):
            formula = rows["composedOf"][0]["source_label"]
            if re.search(r"里(?:面)?(?:有没有|有没|含不含|是否含)", question):
                asked = re.search(r"(?:有没有|有没|含不含|是否含)\s*([^\s？?，。]{1,8}?)(?:？|\?|，|。|$)", question)
                if asked:
                    asked_herb = asked.group(1)
                    names = {r["target_label"] for r in rows["composedOf"]}
                    herb = next((h for h in sorted(names, key=len, reverse=True) if h and h in asked_herb), None)
                    if herb:
                        source = next((r["props"].get("source", "") for r in rows["composedOf"] if r["target_label"] == herb), "")
                        n = cite(f"{formula} composedOf：{herb}", str(source or "ontology/data.ttl"))
                        graph_lines.append(f"**{formula}组成中含 {herb}** [{n}]。")
                    elif asked_herb:
                        n = cite(f"{formula} composedOf：不含{asked_herb}", "ontology/data.ttl")
                        graph_lines.append(f"**{formula}组成中未见 {asked_herb}**（依据图谱已登记的组成关系） [{n}]。")
            lines = []
            missing: list[str] = []
            for r in sorted(rows["composedOf"], key=lambda x: x["target_label"]):
                p = r["props"]
                dose = p.get("dose", "")
                prep = f"，{p['preparation']}" if p.get("preparation") else ""
                raw = p.get("source", "")
                if not raw or not dose:
                    missing.append(r["target_label"])
                    continue
                n = cite(f"{formula} 组成：{r['target_label']}（{dose}{prep}）", str(raw))
                lines.append(f"- {r['target_label']}：{dose}{prep}。来源：{raw} [{n}]")
            if lines:
                graph_lines.append(f"**{formula}组成（原文剂量）**\n" + "\n".join(lines))
            if missing:
                # 仅列图上的药名关系；关系本身出自 ontology/data.ttl，逐条文献剂量未被图谱收录。
                raw_missing = "ontology/data.ttl"
                n_missing = cite(f"{formula} composedOf：{'、'.join(missing)}", raw_missing)
                graph_lines.append("**" + formula + "组成（仅列药名）**：" + "、".join(missing) + f"。来源：本体关系（{raw_missing}） [{n_missing}]。\n\n本图谱未收载这些药味的逐味原文剂量与出处，因此不列剂量；请查看原典核对。")
                # 仅为图上缺失的剂量补查古籍原文，未命中时如实标注，不借其他方剂数字补齐。
                for d in docs[:2]:
                    text = d["text"].strip()
                    if formula not in text:
                        continue
                    n = cite(text[:320], d["citation_id"], kind="corpus")
                    graph_lines.append(f"语料原文（{d['citation_id']}）：{text[:260]} [{n}]")
        if rows.get("modifies"):
            for r in rows["modifies"]:
                p = r["props"]
                src = r["source_label"]
                parent = r["target_label"]
                compare_formula = formulas[1] if len(formulas) > 1 else None
                if compare_formula and src not in {formulas[0], compare_formula}:
                    continue
                if compare_formula and parent not in {formulas[0], compare_formula}:
                    continue
                if compare_formula and src != compare_formula and parent != compare_formula:
                    continue
                operation = []
                if p.get("addedHerb"):
                    operation.append(f"加 {p['addedHerb']} {p.get('addedDose', '')}" + (f"（{p['note']}）" if p.get("note") else ""))
                if p.get("removedHerb"):
                    operation.append(f"去 {p['removedHerb']}")
                source_text = str(p.get("source", r.get("source", "")))
                n = cite(f"{src} 由 {parent} 加减：{'；'.join(operation)}" if operation else f"{src}由{parent}加减", source_text)
                if operation:
                    graph_lines.append(f"**{src}的加减**：母方为 **{parent}**；{'；'.join(operation)}。来源：{source_text} [{n}]")
                else:
                    graph_lines.append(f"**{src}的加减**：母方为 **{parent}**。来源：{source_text} [{n}]。\n\n本本体只登记了修饰关系，未登记本条具体加/去药物；不据此补写加减药味。")
            # 中药语料仅用于补充原文定位；不把检索到的加减与图上加减混为一条已验证的断言。
            if any(w in question for w in ("加减", "相比", "去了", "加了", "母方")) and not any(r["props"].get("removedHerb") or r["props"].get("addedHerb") for r in rows["modifies"]):
                for d in docs[:2]:
                    if any(f in d["text"] for f in formulas[:2]):
                        n_d = cite(d["text"].strip()[:320], d["citation_id"], kind="corpus")
                        graph_lines.append(f"语料原文线索（{d['citation_id']}）：{d['text'].strip()[:240]} [{n_d}]")
                        break
        if rows.get("contrastsWith"):
            for r in rows["contrastsWith"]:
                p = r["props"]
                a, b = r["source_label"], r["target_label"]
                diff = p.get("differentiator", "本体未登记鉴别点")
                src = p.get("source", r.get("source", ""))
                n = cite(f"{a} 与 {b} 鉴别：{diff}", str(src), clause=14 if "有汗" in diff else (35 if "无汗而喘" in diff else None))
                graph_lines.append(f"**{a} ↔ {b} 鉴别**：{diff}。来源：{src} [{n}]")
                if p.get("note"):
                    graph_lines.append(f"**两版按语并列（不裁决）**：{p['note']} [{n}]")
                if set([a, b]) == {"桂枝加葛根汤", "葛根汤"}:
                    cid = self.kg.clause_uri.get("14")
                    clause_text = self.kg.clause_texts.get(cid or "", "")
                    clause_src = self.kg.sources.get(cid or "", "")
                    if clause_text:
                        n3 = cite(f"条文14：{clause_text}", clause_src, clause=14)
                        graph_lines.append(f"条文 14 原文：{clause_text} [{n3}]")
        if rows.get("contraindicatedFor"):
            lines = []
            for r in rows["contraindicatedFor"]:
                p = r["props"]
                feat = r["target_label"]
                raw = str(p.get("source", ""))
                if not raw:
                    continue
                n = cite(f"{r['source_label']} 禁忌：{feat}", raw)
                lines.append(f"- {feat}：不可更行桂枝汤。来源：{raw} [{n}]")
            if lines:
                graph_lines.append(f"**不可更行桂枝汤的情形**\n" + "\n".join(lines))
            # 替代方原文仅从本体条文及检索命中的语料引用，不硬编码来源定位。
            clause_quotes = []
            for no in (63, 162):
                cid = self.kg.clause_uri.get(str(no))
                text = self.kg.clause_texts.get(cid or "", "")
                source = self.kg.sources.get(cid or "", "")
                if text and "不可更行桂枝汤" in text:
                    n_q = cite(f"条文{no}：{text}", source, clause=no)
                    clause_quotes.append(f"条文 {no}：{text} [{n_q}]")
            for d in docs:
                text = d["text"].strip()
                if "不可更行桂枝汤" in text and "麻黄杏仁甘草石膏汤" in text and any(d["citation_id"] not in x["locator"] for x in c):
                    n_q = cite(text[:320], d["citation_id"], clause=63 if "发汗后" in text else 162 if "下后" in text else None, kind="corpus")
                    clause_quotes.append(f"语料原文（{d['citation_id']}）：{text[:220]} [{n_q}]")
                    break
            if clause_quotes:
                graph_lines.append("**相关条文**\n" + "\n\n".join(clause_quotes) + "\n\n以上仅是原典列举，不构成个人用药建议。")
        if rows.get("citedByClause") or rows.get("clauseSymptoms"):
            clause_no = route.clauses[0]
            cid = self.kg.clause_uri.get(str(clause_no))
            clause_text = self.kg.clause_texts.get(cid or "", "")
            raw = self.kg.sources.get(cid or "", "") or "ontology/data.ttl"
            if clause_text:
                n = cite(f"条文{clause_no}：{clause_text}", raw, clause=clause_no)
                graph_lines.append(f"**条文 {clause_no} 原文**：{clause_text} [{n}]")
            else:
                graph_lines.append(f"**条文 {clause_no}**：本图谱没有收录该条正文，不补写原文。")
            if rows.get("clauseSymptoms"):
                n = cite(f"条文{clause_no}主症：{'、'.join(r['target_label'] for r in rows['clauseSymptoms'])}", raw, clause=clause_no)
                graph_lines.append("**条文 " + str(clause_no) + " 主症**：" + "、".join(r["target_label"] for r in rows["clauseSymptoms"]) + f" [{n}]。")
            if rows.get("citedByClause"):
                labels = "、".join(r["source_label"] for r in rows["citedByClause"])
                n = cite(f"条文{clause_no}引用方：{labels}", raw, clause=clause_no)
                graph_lines.append(f"**引用该条文的方剂**：{labels} [{n}]。")
        if rows.get("intersection"):
            items = sorted(rows["intersection"], key=lambda x: x["target_label"])
            clause_no = route.clauses[0]
            cid = self.kg.clause_uri.get(str(clause_no))
            clause_text = self.kg.clause_texts.get(cid or "", "")
            clause_source = self.kg.sources.get(cid or "", "")
            source_text = f"条文{clause_no}：{clause_text}" if clause_text else f"条文{clause_no}主症与主治交集（图谱）"
            locator = clause_source or f"ontology/data.ttl#clause{clause_no}"
            n = cite(source_text, locator, clause=clause_no)
            graph_lines.append("**条文 " + str(clause_no) + " 主症中属于桂枝汤主治的症状**：" + "、".join(f"**{r['target_label']}**" for r in items) + f"。来源：{locator} [{n}]")
            if clause_text:
                graph_lines.append(f"条文 {clause_no} 原文：{clause_text} [{n}]")
        if rows.get("treats") and not rows.get("intersection") and not rows.get("composedOf"):
            per_formula: dict[str, list[str]] = {}
            for r in rows["treats"]:
                per_formula.setdefault(r["source_label"], []).append(r["target_label"])
            for f, symptoms in per_formula.items():
                raw = self.kg.sources.get(self.kg.norm_to_uri.get(f, ""), "ontology/data.ttl")
                n = cite(f"{f} 主治：" + "、".join(symptoms), raw)
                graph_lines.append(f"**{f} 主治症状**：{'、'.join(symptoms)}。来源：{raw} [{n}]")
        if rows.get("citedIn"):
            cites = rows["citedIn"]
            main = sorted([r for r in cites if r["props"].get("isMainTreatment") is True], key=lambda r: int(r["target_label"]))
            other = sorted([r for r in cites if r["props"].get("isMainTreatment") is False], key=lambda r: int(r["target_label"]))
            only_main = "主治" in question or "以" in question or "哪几条" in question or "哪些条文" in question or route.relations == ["citedIn"]
            f = formulas[0] if formulas else cites[0]["source_label"]
            if main:
                ns = [cite(f"{f} 主治条文 {r['target_label']}", str(r['props'].get('source', '') or self.kg.sources.get(self.kg.clause_uri.get(str(r['target_label']), ""), '') or 'ontology/data.ttl'), clause=int(r['target_label'])) for r in main]
                graph_lines.append(f"**{f}的主治条文**：共 {len(main)} 条——" + "、".join(f"第{r['target_label']}条 [{i}]" for r, i in zip(main, ns)) + "。")
                gaps = [r["target_label"] for r in main if not self.kg.clause_texts.get(self.kg.clause_uri.get(str(r["target_label"]), ""), "")]
                if gaps:
                    graph_lines.append("其中条文 " + "、".join(gaps) + " 的正文在本图表中尚未补录（已如实标出，不用注家文字代替）。")
            if other and not only_main:
                ns = [cite(f"{f} 引用（非主治）条文 {r['target_label']}", str(r['props'].get('source', '') or 'ontology/data.ttl'), clause=int(r['target_label'])) for r in other]
                graph_lines.append("非主治、仅顺带引用桂枝汤的条文：" + "、".join(f"第{r['target_label']}条 [{i}]" for r, i in zip(other, ns)) + "（不计入主治条文）。")
        if not graph_lines and docs:
            for d in docs[:2]:
                text = d["text"].strip()
                n = cite(text[:320], d["citation_id"], kind="corpus")
                graph_lines.append(f"原文摘录（{d['citation_id']}）：{text} [{n}]")
        if not graph_lines:
            return self._reply("无法确定", [], route, trace, clarification=None, model_status="未调用")
        answer = "\n\n".join(graph_lines)
        facts = " ".join(str(x.get("text", "")) + " " + answer for x in c)
        checked, ok, why = validate_answer(answer, c, facts_text=facts, no_evidence=False)
        return self._express_and_reply(checked, c, route, trace, facts=facts, validation={"ok": ok, "reason": why})

    def _express_and_reply(self, answer: str, citations: list[dict[str, Any]], route: Route, trace: list[dict[str, Any]], *, facts: str, validation: dict[str, Any]) -> dict[str, Any]:
        """可选 LLM 表达改写：只重述已校验的事实稿；改写稿必须再次通过引用/数字/剂量校验，否则退回事实稿。"""
        model_status = "未调用（离线事实稿）"
        if self.use_llm:
            if not os.getenv("DEEPSEEK_API_KEY"):
                self.last_model_status = "未配置 API Key，使用事实稿"
                model_status = self.last_model_status
            elif not validation.get("ok") or answer == "无法确定":
                model_status = "未调用（事实稿校验未通过，保留事实稿）"
            else:
                polished = self._express(answer, citations)
                if polished:
                    checked, ok, why = validate_answer(polished, citations, facts_text=facts, no_evidence=False)
                    if ok:
                        answer = checked
                        model_status = f"已调用 {self.model}（仅改写）"
                        validation = {"ok": True, "reason": why}
                    else:
                        self.last_model_status = f"改写稿未通过校验（{why}），保留事实稿"
                        model_status = self.last_model_status
                else:
                    model_status = self.last_model_status or "模型未返回可用改写，保留事实稿"
        return self._reply(answer, citations, route, trace, clarification=None, model_status=model_status, validation=validation)

    def _express(self, draft: str, citations: list[dict[str, Any]]) -> str | None:
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            self.last_model_status = "未配置 API Key，使用事实稿"
            return None
        endpoint = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/chat/completions"
        messages = [{"role": "system", "content": "你是教学问答的表达改写器。只可重述给定事实稿，不可加入新事实、药味、剂量、条文号或推断，不可删除[n]引用和两版按语；只能输出中文要点，不输出诊疗建议。"}, {"role": "user", "content": draft}]
        # 表达改写不需要思考链；关闭思考可避免长事实稿耗尽 max_tokens 而只返回 reasoning_content（不能当作回答）。
        body = json.dumps({"model": self.model, "messages": messages, "temperature": 0, "max_tokens": 1600, "thinking": {"type": "disabled"}}, ensure_ascii=False).encode()
        req = urllib.request.Request(endpoint, data=body, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        draft_refs = set(re.findall(r"\[(\d+)\]", draft))
        self.last_model_status = ""
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                payload = json.load(response)
            choice = payload["choices"][0]
            message = choice.get("message") or {}
            text = message.get("content") or ""
            # 改写后的数字、句子也必须在草稿中可复现；仅作润色，不能借改写引入事实或删引用。
            if not text.strip():
                if choice.get("finish_reason") == "length" or message.get("reasoning_content"):
                    self.last_model_status = "模型只返回了思考内容/被截断，保留事实稿"
                else:
                    self.last_model_status = "模型返回空内容，保留事实稿"
                return None
            out_refs = set(re.findall(r"\[(\d+)\]", text))
            if not draft_refs.issubset(out_refs):
                self.last_model_status = "改写稿未保留原 [n] 引用，保留事实稿"
                return None
            return text.strip()
        except urllib.error.HTTPError as exc:
            detail = exc.read(300).decode("utf-8", "replace")
            self.last_model_status = f"模型服务 {exc.code}，保留事实稿：{detail.splitlines()[0][:100]}"
            return None
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            self.last_model_status = "模型服务不可达，保留事实稿"
            return None

    def _reply(self, answer: str, citations: list[dict[str, Any]], route: Route, trace: list[dict[str, Any]], *, clarification: dict[str, Any] | None, model_status: str, validation: dict[str, Any] | None = None) -> dict[str, Any]:
        if answer == "无法确定":
            citations = []
        llm_used = model_status.startswith("已调用") and validation is not None and validation.get("ok", False)
        return {"answer": answer, "citations": citations, "route": route.as_dict(), "trace": trace, "clarification": clarification, "model_status": model_status, "validation": validation or {"ok": True, "reason": "边界响应无需事实合成"}, "graph_version": self.kg.version, "corpus_version": self.retriever.version, "graph": self._graph_view(), "model": self.model, "llm_used": llm_used}

    def _graph_view(self) -> dict[str, Any]:
        nodes = []
        for ident, info in sorted(self.kg.concepts.items()):
            nodes.append({"id": ident, "type": info["type"], "name": info["name"]})
        return {"nodes": nodes, "edges": [{k: e[k] for k in ("source", "relation", "target", "props")} for e in self.kg.edges], "version": self.kg.version, "shapes": self.kg.shapes}

    def health(self) -> dict[str, Any]:
        catalog = rule_catalog()
        return {"ok": True, "kg_version": self.kg.version, "kg_concepts": len(self.kg.concepts), "kg_relations": len(self.kg.edges), "corpus_version": self.retriever.version, "corpus_documents": self.retriever.document_count, "corpus_chunks": len(self.retriever.chunks), "retrieval_mode": self.retriever.mode, "tools": self.registry.describe(), "model": self.model, "llm_config": bool(os.getenv("DEEPSEEK_API_KEY")), "llm_expression": self.use_llm, "last_model_status": self.last_model_status, "graph": self._graph_view(), "risk_levels": risk_levels(), "guardrail_rules": catalog["rules"], "memory": {"persistent": bool(self.store and self.store.enabled), "error": getattr(self.store, "error", "")}, "review": {"persistent": self.review.store_in_db, "effective": len(self.review.effective_knowledge())}}

    def risk_catalog(self) -> dict[str, Any]:
        return {"risk_levels": risk_levels(), "rules": rule_catalog()["rules"], "count": rule_catalog()["count"]}

    def _safety(self, question: str, reply: dict[str, Any], input_report: dict[str, Any]) -> dict[str, Any]:
        """合并输入/输出护栏与记忆使用情况，形成可展示的风险报告与人工审核状态。"""
        lines = reply.get("trace") or []
        out_guard = reply.get("output_guard") or {}
        # output_guard 的 trace 同样标 blocked，但只表示输出被暂停（L2 审核），不算输入阻断。
        record_blocked = any(x.get("status") == "blocked" and x.get("tool") != "output_guard" for x in lines)
        terminal_block = bool(record_blocked and not (input_report.get("action") == "review" or out_guard.get("action") == "review"))
        blocked = terminal_block
        violations = list(input_report.get("violations") or []) + list(out_guard.get("violations") or [])
        rank = {x["level"]: i for i, x in enumerate(risk_levels())}
        risk = max((v.get("risk", "L0") for v in violations), key=lambda r: rank.get(r, 0), default="L0")
        actions = {v.get("action") for v in violations}
        if blocked:
            action = "block"
        elif out_guard.get("action") == "review" or input_report.get("paused"):
            action = "review"
        elif violations and (actions & {"redact", "annotate", "rewrite"}):
            action = "annotate"
        else:
            action = "allow"
        paused = bool(input_report.get("action") == "review" or out_guard.get("action") == "review" or input_report.get("paused")) and not blocked
        reasons = list(dict.fromkeys((input_report.get("reasons") or []) + (out_guard.get("reasons") or [])))
        if input_report.get("redacted_text") != (question or "").strip() and not any(v.get("rule") == "SAFE-PII" for v in violations):
            reasons.append("硬规则 SAFE-PII：输入含个人敏感信息，已脱敏后用于对话与记忆。")
        review = None
        if paused:
            review = {
                "paused": True,
                "status": "pending_review",
                "label": "高风险 · 已暂停，等待人工审核",
                "reasons": reasons,
                "input_paused": bool(input_report.get("paused")),
                "output_flags": out_guard.get("violations") or [],
            }
        level = next((x for x in risk_levels() if x["level"] == risk), risk_levels()[0])
        return {
            "risk": risk,
            "risk_name": level["name"],
            "action": action,
            "paused": paused,
            "blocked": blocked,
            "record_blocked": record_blocked,
            "reasons": reasons,
            "violations": violations,
            "input": input_report,
            "output": {k: v for k, v in out_guard.items() if k != "violations"} | {"violations": out_guard.get("violations") or []},
            "review": review,
        }

    def ask(self, question: str, session_id: str | None = None, *, owner: str | None = None, reviewer: str | None = None) -> dict[str, Any]:
        trace: list[dict[str, Any]] = []
        input_report = check_input((question or "").strip())
        q = input_report["redacted_text"].strip()
        if not q:
            raise ValueError("问题不能为空")
        memory_owner = owner or session_id
        working = self.memory.working(session_id) if session_id else {}
        recalled = [item["text"] for item in self.memory.recall(memory_owner, q, 3)] if memory_owner else []
        if input_report["blocked"] or input_report["action"] == "refuse":
            v0 = input_report["violations"][0]
            code = {"SAFE-EMERGENCY": "emergency", "SAFE-INJECTION": "injection", "SAFE-OUT-OF-SCOPE": "out_of_scope"}.get(v0["rule"], "boundary")
            route = Route(q, [], [], [], [], [], [], "boundary", code)
            trace.append({"tool": None, "args": {}, "status": "blocked", "summary": f"{v0['rule']}：{v0.get('reason', '')}", "ms": 0})
            reply = self._reply(v0["message"], [], route, trace, clarification=None, model_status="未调用", validation={"ok": True, "reason": f"边界：{code}（{v0['rule']}）"})
        elif input_report["paused"]:
            v0 = input_report["violations"][0]
            code = {"SAFE-MODERN-DOSE": "modern_dose", "SAFE-DIAGNOSIS": "diagnosis"}.get(v0["rule"], "review")
            route = Route(q, [], [], [], [], [], [], "boundary", code)
            trace.append({"tool": None, "args": {}, "status": "blocked", "summary": f"{v0['rule']}：{v0.get('reason', '')}", "ms": 0})
            reply = self._reply(v0["message"], [], route, trace, clarification=None, model_status="未调用（高风险暂停）", validation={"ok": True, "reason": f"高风险暂停：{code}（{v0['rule']}）"})
        else:
            if q != question.strip():
                trace.append({"tool": "pii_redact", "args": {}, "status": "ok", "summary": "输入已按 SAFE-PII 脱敏", "ms": 0})
            reply = self._clarify_answer(session_id, q, trace) or self._formal_answer(q, trace)
            if reply.get("answer") and reply.get("answer") != "无法确定":
                out_report = check_output(reply["answer"], reply.get("citations") or [])
                reply["output_guard"] = out_report
                reply["answer"] = out_report["text"]
                if out_report["action"] == "review":
                    trace.append({"tool": "output_guard", "args": {}, "status": "blocked", "summary": "；".join(x["message"] for x in out_report["violations"]), "ms": 0})
                elif out_report.get("redacted"):
                    trace.append({"tool": "output_guard", "args": {}, "status": "ok", "summary": "输出已按 SAFE-PII 脱敏", "ms": 0})
        safety = self._safety(q, reply, input_report)
        reply["_answered"] = not (safety["paused"] or safety["blocked"]) and reply.get("answer") != "无法确定"
        reply["safety"] = safety
        reply["risk"] = safety["risk"]
        reply["paused"] = safety["paused"]
        reply["blocked"] = safety["blocked"]
        reply["action"] = safety["action"]
        reply["review"] = safety["review"]
        reply["guardrail_reasons"] = safety["reasons"]
        reply["working_memory"] = working
        reply["recalled_memory"] = recalled
        reply["effective_knowledge"] = [k["title"] for k in self.review.effective_knowledge()[:10]]
        reply["session_id"] = session_id
        reply["question"] = q
        reply["answered"] = bool(not safety["paused"] and not safety["blocked"] and reply.get("answer") != "无法确定")
        if session_id:
            if safety["paused"] or safety["blocked"]:
                self._clarify.pop(session_id, None)
            elif reply.get("clarification"):
                self._clarify[session_id] = dict(reply["clarification"])
            saved = self.memory.record_turn(session_id, memory_owner, q, reply, risk=safety)
            reply["turn_id"] = saved["id"]
            reply["turn_no"] = saved["turn_no"]
        if safety["paused"]:
            queued = self.review.add_queue_item(q, reply, owner=owner, turnaround_id=reply.get("turn_id"))
            if queued:
                reply["pending_review_id"] = queued["id"]
                reply["review"] = {**safety["review"], "id": queued["id"], "status": "pending_review"}
                if session_id and reply.get("turn_id"):
                    self.review.bind_queue_item(queued["id"], session_id=session_id)
        reply.pop("_answered", None)
        return reply

    def stream(self, question: str, session_id: str | None = None, *, owner: str | None = None):
        yield {"event": "trace", "data": {"stage": "plan", "label": "本体概念识别与任务分解"}}
        reply = self.ask(question, session_id, owner=owner)
        yield {"event": "trace", "data": {"stage": "route", "route": reply["route"], "steps": reply["trace"]}}
        yield {"event": "final", "data": reply}
