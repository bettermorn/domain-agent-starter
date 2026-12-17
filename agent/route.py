"""有限候选的本体概念识别与工具路由。LLM 不参与决定工具或生成实体。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .kg import KnowledgeGraph


def graph_terms(candidates: dict[str, Any]) -> dict[str, Any]:
    return {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in candidates.items()}


REL = {
    "composedOf": ("组成", "dose"),
    "modifies": ("加减", "加减自"),
    "contrastsWith": ("与之鉴别", "differentiator"),
    "treats": ("主治", "clause_treats"),
    "symptomOfClause": ("条文主症", "symptom_clause"),
    "contraindicatedFor": ("禁忌", "contraindication"),
    "citedIn": ("条文", "citedin"),
    "represents": ("证候", "pattern"),
}
TOOL_CONTRACTS = {
    "query_graph": {"relation": "enum:relation", "formula": "ontology:Formula", "compare_with": "ontology:Formula", "clause": "ontology:Clause", "feature": "ontology:Feature", "mode": "enum:mode", "depth": "int"},
    "doc_search": {"query": "string", "relations": "ontology:Relation[]", "k": "int", "version": "active_version"},
    "subgraph": {"formula": "ontology:Formula", "depth": "int"},
    "expand_graph": {"seed": "ontology:Formula", "relation": "enum:relation", "depth": "int"},
}


@dataclass
class Route:
    question: str
    formulas: list[str]
    features: list[str]
    clauses: list[int]
    relations: list[str]
    tools: list[str]
    terms: list[str]
    match_source: str = "ontology"
    reason: str = "按本体概念和关系识别"

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "relation_types": [REL[r][0] for r in self.relations]}


def _names(text: str, values: Iterable[str]) -> list[str]:
    ordered = sorted(values, key=len, reverse=True)
    found: list[str] = []
    for value in ordered:
        if value in text and not any(value in longer and value != longer for longer in found):
            found.append(value)
    return sorted(found, key=lambda value: text.index(value))


def _number_int(text: str) -> int | None:
    m = re.search(r"(?:条文|第|(?<![\d:]))\s*(\d{1,3})\s*(?:条)?", text)
    return int(m.group(1)) if m else None


def classify_relations(text: str, formula_count: int) -> list[str]:
    """路由只用本体属性及等价教学措辞，不做领域外常识扩展。"""
    found: list[str] = []
    if re.search(r"组成|成分|配伍|原文剂量|剂量|decoction|composition", text, re.I) or re.search(r"由哪.*(?:药|几味|组成)|哪些药(?:物)?(?:组成|构成|入方)", text):
        found.append("composedOf")
    if re.search(r"加减|母方|由哪首方|由哪方|加[了入什么药附味葛桂]|去[了掉什么药芍桂]|减[去掉]|原方", text) or ("相比" in text and re.search("药|味", text)):
        found.append("modifies")
    if re.search(r"区别|鉴别|对比|比较|异同|不一样|一样吗|相同吗|分别|不同|差在哪|差异|versus|[vV][sS]|相似|如何鉴别|鉴别线索", text):
        found.append("contrastsWith")
    if re.search(r"主治条文|主之|哪几条条|哪些条文|哪几条|出处|引用.*条|引用哪|有哪些条|条号|哪条条文", text) or (re.search("条文", text) and "禁忌" in text):
        found.append("citedIn")
    if re.search(r"不可更行|禁忌|不能用|不能用什么|什么情况[下不]|哪些情况|不宜|不可与|不可服", text):
        found.append("contraindicatedFor")
    if re.search(r"主治|适应症|主症|症状|能治|经脉证|证的", text):
        found.extend(["treats", "symptomOfClause"])
    if re.search(r"桂枝证|桂枝症|桂枝汤证|麻黄证|柴胡证|承气证|证候", text):
        found.append("represents")
        found.extend(["composedOf", "treats"])
    return list(dict.fromkeys(found))


def _canonical_aliases(candidates: dict[str, list[str]] | dict[str, Any]) -> dict[str, tuple[str, str]]:
    """将本体以 :alias 登记的别名映射到同类型规范名；只接受本体已登记的名称。"""
    raw = candidates.get("aliases", {})
    out: dict[str, tuple[str, str]] = {}
    for kind in ("formula", "herb", "pattern", "feature"):
        allowed = set(candidates.get(kind, []))
        if kind == "feature":
            allowed |= set(candidates.get("pattern", []))
        for alias, canonical in (raw if isinstance(raw, dict) else {}).items():
            if alias != canonical and canonical in allowed and alias != canonical:
                out.setdefault(alias, (kind, canonical))
    return out


def _matched_values(text: str, valid: Iterable[str], aliases: dict[str, tuple[str, str]], kind: str) -> list[str]:
    valid = set(valid)
    values = valid | {a for a, (k, _c) in aliases.items() if k == kind}
    spans: list[tuple[int, int, str]] = []
    for value in sorted(values, key=len, reverse=True):
        start = text.find(value)
        while start >= 0:
            end = start + len(value)
            if not any(s < end and start < e for s, e, _c in spans):
                canonical = aliases.get(value, (None, None))[1] if value in aliases else value
                if canonical in valid:
                    spans.append((start, end, canonical))
                break
            start = text.find(value, start + 1)
    result: list[str] = []
    for _s, _e, canonical in sorted(spans):
        if canonical not in result:
            result.append(canonical)
    return result


def resolve_query(text: str, candidates: dict[str, list[str]] | dict[str, Any] | None = None) -> dict[str, Any]:
    """模糊映射回本体提供的候选；只识别完整候选或本体登记的别名，不扩展新实体。"""
    candidates = candidates or {}
    aliases = _canonical_aliases(candidates)
    matched: dict[str, list[str]] = {k: [] for k in ("formula", "feature", "clause", "herb")}
    for kind in ("formula", "herb"):
        matched[kind] = _matched_values(text, candidates.get(kind, []), aliases, kind)
    feature_valid = set(candidates.get("feature", [])) | set(candidates.get("pattern", []))
    matched["feature"] = _matched_values(text, feature_valid, aliases, "feature")
    matched["feature"].extend(item for item in candidates.get("pattern", []) if item in text and item not in matched["feature"])
    return matched


def route_question(question: str, candidates: dict[str, list[str]] | dict[str, Any] | None = None, *, fuzzy: bool = False) -> Route:
    terms = graph_terms(candidates) if candidates else {"formula": [], "feature": [], "clause": [], "herb": []}
    text = re.sub(r"\s+", "", question).lower()
    patterns = list((candidates or {}).get("pattern", []))
    aliases = _canonical_aliases(candidates or {})
    n = _number_int(text)
    clauses = [n] if n is not None and (not terms["clause"] or str(n) in terms["clause"]) else []

    # 遮蔽完整候选/本体别名；剩余的表层方剂词若含一个短候选，就是未登记复合名（如柴胡桂枝汤）。
    masked = text
    for term in sorted(set(terms["formula"]) | set(aliases), key=len, reverse=True):
        masked = masked.replace(term, "§")
    compound = [m.group(1) for m in re.finditer(r"([\u4e00-\u9fff]{2,16}?(?:汤|散|丸))", masked)]
    if any(not any(part == f for f in terms["formula"]) and any(f in part for f in terms["formula"]) for part in compound):
        return Route(question, [], [], clauses, [], [], [], "none", "问题包含候选之外方名")

    found_formulas = _matched_values(text, terms["formula"], aliases, "formula")
    found_features = _matched_values(text, set(terms["feature"]) | set(patterns), aliases, "feature")
    if patterns:
        pattern_hit = next((pattern for pattern in patterns if pattern in text or any(alias in text for alias, (kind, c) in aliases.items() if kind == "pattern" and c == pattern)), None)
        if pattern_hit:
            found_features = [pattern_hit]
            found_formulas = []
    explicit_contrast = bool(re.search(r"鉴别|区别|对比|异同", text))
    # 保留问句实际命名的方剂；不因出现“鉴别/区别”就静默替换为默认鉴别对。
    if found_formulas == ["桂枝加葛根汤"] and explicit_contrast and "葛根汤" in text:
        found_formulas.append("葛根汤")

    all_relations = classify_relations(text, len(found_formulas))
    if re.search(r"里(?:面)?(?:有没有|有没|含不含|是否含)", text) and found_formulas:
        all_relations = ["composedOf"]
        found_formulas = [found_formulas[0]]
    if "不可更行" in text:
        all_relations.append("contraindicatedFor")
    if re.search(r"条文\d+.*主症", text) or ("条文" in text and clauses and "主症" in text) or ("主治" in text and "条文" not in text and "主症" not in text and clauses):
        all_relations.append("symptomOfClause")
    if re.search(r"条文|不可更行", text) and not re.search(r"禁忌|哪些情况|什么情况", text):
        if not (clauses and re.search(r"主症|症状|主治", text)):
            all_relations.append("citedIn")
    if clauses and not found_formulas and re.search(r"主症|症状", text):
        all_relations.append("symptomOfClause")
        all_relations = [rel for rel in all_relations if rel not in {"treats", "citedIn"}]
    relations = list(dict.fromkeys(all_relations))
    source = "ontology"
    if not (found_formulas or found_features or clauses or relations) and candidates:
        resolved = resolve_query(text, candidates)
        found_formulas = resolved["formula"]
        found_features = resolved["feature"]
        if not (found_formulas or found_features):
            return Route(question, [], [], clauses, [], [], [], "none", "候选中没有可匹配的概念")
        source = "candidate_fallback"
    tools: list[str] = []
    if relations and (found_formulas or found_features or clauses):
        tools.append("query_graph")
        if "contrastsWith" in relations or "modifies" in relations:
            tools.append("expand_graph")
        tools.append("doc_search")
        if "contrastsWith" in relations or "modifies" in relations:
            tools.append("subgraph")
    elif found_formulas or clauses or found_features:
        tools.append("doc_search")
    return Route(question, found_formulas, found_features, clauses, relations, tools, found_formulas + found_features + [str(v) for v in clauses], source)


def validate_tool_args(name: str, args: dict[str, Any], candidates: dict[str, list[str]], route: Route) -> dict[str, Any]:
    """在工具注册边界执行本体 schema 的实体和关系类型约束。"""
    if name not in TOOL_CONTRACTS:
        raise ValueError(f"未知本体路由工具 {name}")
    contract = TOOL_CONTRACTS[name]
    unknown = set(args) - set(contract)
    if unknown:
        raise ValueError(f"{name} 无此类类型参数: {sorted(unknown)}")
    for key, value in list(args.items()):
        if value is None:
            continue
        expected = contract[key]
        kind = {"formula": "formula", "compare_with": "formula", "seed": "formula", "clause": "clause", "feature": "feature"}.get(key, key)
        if expected == "enum:relation":
            if value not in REL:
                raise ValueError(f"{key} 不是本体关系")
        elif expected == "enum:mode":
            if value not in {"relation", "predicates"}:
                raise ValueError(f"{key} 不是图谱查询模式")
        elif expected == "active_version":
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} 不是活跃版本号")
        elif expected == "ontology:Relation[]":
            if not isinstance(value, list) or any(v not in REL for v in value):
                raise ValueError(f"{key} 必须是本体关系列表")
        elif expected == "ontology:Clause":
            if isinstance(value, bool) or (not isinstance(value, int) and not (isinstance(value, str) and value.isdigit())):
                raise ValueError(f"{key} 并非图中条文")
            if candidates.get("clause") and str(value) not in candidates["clause"]:
                raise ValueError(f"{key} 并非图中条文")
        elif expected.startswith("ontology:") and value not in candidates.get(kind or "", []):
            raise ValueError(f"{key} 不在本体候选 {kind} 类型内")
        elif expected == "int" and (not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 12):
            raise ValueError(f"{key} 超出范围")
        elif expected == "string" and (not isinstance(value, str) or not value.strip() or len(value) > 500):
            raise ValueError(f"{key} 须为 1–500 字的字符串")
    if name == "query_graph":
        if not args.get("relation"):
            raise ValueError("query_graph 缺少本体 Relation 类型参数")
        if args["relation"] in ("composedOf", "treats", "contraindicatedFor", "citedIn") and not args.get("formula"):
            raise ValueError("此关系必须提供本体 Formula")
        if args["relation"] == "symptomOfClause" and not args.get("clause"):
            raise ValueError("条文主症必须提供本体 Clause")
        if args["relation"] == "represents" and not (args.get("formula") or args.get("feature")):
            raise ValueError("证候关系必须提供本体实体")
        if args["relation"] == "contrastsWith" and not args.get("formula"):
            raise ValueError("鉴别必须提供本体 Formula")
        if args.get("compare_with") and args["compare_with"] == args.get("formula"):
            raise ValueError("对比的两个 Formula 必须是不同实体")
    if name == "expand_graph" and not args.get("seed"):
        raise ValueError("expand_graph 需要本体 Formula")
    return args
