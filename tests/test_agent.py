from __future__ import annotations

import os
import pytest

from agent.agent import DAAgent
from agent.guardrails import boundary, pii_redact, validate_answer
from agent.kg import KnowledgeGraph
from agent.memory import PgConversations, SessionMemory
from agent.rag import HybridRetriever
from agent.route import REL, Route, TOOL_CONTRACTS, route_question, validate_tool_args
from agent.tools import ToolError, ToolRegistry
from cq import CQ_LIST


@pytest.fixture(scope="module")
def agent() -> DAAgent:
    return DAAgent(use_llm=False)


def test_graph_loading_and_candidate_types() -> None:
    kg = KnowledgeGraph()
    c = kg.candidates()
    assert len(kg.concepts) == 42
    assert len(kg.edges) == 73
    assert len(c["formula"]) == 7 and len(c["herb"]) == 10
    assert set(c["clause"]) == {"12", "14", "20", "21", "31", "35", "42", "63", "162", "234", "276", "372", "387"}
    assert len(kg.version) == 12 and len(set(n["id"] for n in kg.concepts.values())) == 42
    props_edges = [e for e in kg.edges if e.get("props")]
    assert len(props_edges) == 16
    assert any(e["props"].get("dose") for e in props_edges if e["relation"] == "composedOf")


def test_actual_sparql_edges_and_axiom_properties() -> None:
    kg = KnowledgeGraph()
    comp = kg.query("composedOf", formula="桂枝汤")
    assert comp["status"] == "matched" and len(comp["rows"]) == 5
    rows = {r["target_label"]: (r["props"].get("dose"), r["props"].get("preparation")) for r in comp["rows"]}
    assert rows == {"桂枝": ("三两", "去皮"), "芍药": ("三两", None), "甘草": ("二两", "炙"), "生姜": ("三两", "切"), "大枣": ("十二枚", "擘")}
    mod = kg.query("modifies", formula="桂枝加附子汤")["rows"]
    assert len(mod) == 1 and mod[0]["target_label"] == "桂枝汤"
    assert (mod[0]["props"]["addedHerb"], mod[0]["props"]["addedDose"]) == ("附子", "一枚")
    assert "炮去皮破八片" in mod[0]["props"]["note"]
    rem = kg.query("modifies", formula="桂枝去芍药汤")["rows"]
    assert rem[0]["props"]["removedHerb"] == "芍药"
    diff = kg.query("contrastsWith", formula="桂枝加葛根汤", compare_with="葛根汤")["rows"]
    assert len(diff) == 1 and "有汗" in diff[0]["props"]["differentiator"] and "不裁决" in diff[0]["props"]["note"]
    assert len(kg.query("contrastsWith", formula="麻黄汤", compare_with="桂枝汤")["rows"]) == 1
    assert len(kg.query("contraindicatedFor", formula="桂枝汤")["rows"]) == 3
    assert len(kg.query("symptomOfClause", clause=12)["rows"]) == 5
    assert len(kg.query("treats", formula="桂枝汤")["rows"]) == 5
    cited = kg.query("citedIn", formula="桂枝汤")["rows"]
    assert len(cited) == 7
    assert {r["target_label"] for r in cited if r["props"].get("isMainTreatment") is True} == {"12", "42", "234", "276", "372", "387"}
    assert {r["target_label"] for r in cited if r["props"].get("isMainTreatment") is False} == {"63"}


def test_tool_contracts_and_typed_rejection(agent: DAAgent) -> None:
    assert set(TOOL_CONTRACTS) == {"query_graph", "doc_search", "subgraph", "expand_graph"}
    assert set(REL) == {"composedOf", "modifies", "contrastsWith", "treats", "symptomOfClause", "contraindicatedFor", "citedIn", "represents"}
    route = route_question("桂枝加附子汤加减", agent.kg.candidates())
    trace: list[dict] = []
    assert agent.registry.call("expand_graph", {"seed": "桂枝加附子汤", "depth": 2}, route, trace)["status"] == "matched"
    with pytest.raises(ValueError):
        agent.registry.call("query_graph", {"relation": "arbitrary_sql", "formula": "桂枝汤"}, route, trace)
    with pytest.raises(ValueError):
        agent.registry.call("doc_search", {"query": "x", "paths": ["/etc/passwd"]}, route, trace)
    with pytest.raises(ValueError):
        validate_tool_args("query_graph", {"relation": "composedOf", "formula": "不存在方"}, agent.kg.candidates(), route)
    with pytest.raises(ValueError):
        validate_tool_args("query_graph", {"relation": "citedIn", "formula": "桂枝汤", "clause": 999}, agent.kg.candidates(), route)
    restricted = ToolRegistry(agent.kg, agent.retriever, whitelist={"doc_search"})
    with pytest.raises(ToolError):
        restricted.call("query_graph", {"relation": "composedOf", "formula": "桂枝汤"}, route, [])
    assert [t["name"] for t in restricted.describe()] == ["doc_search"]


def test_rag_bm25_rrf_active_version(agent: DAAgent) -> None:
    retriever = agent.retriever
    assert retriever.document_count == 8 and len(retriever.chunks) == 4366
    scored = retriever.retrieve("桂枝汤 组方", 4)
    assert scored["status"] == "matched" and scored["methods"] == ["vector", "bm25", "rrf"]
    assert len(scored["items"]) == 4 and all(item["dense_score"] > 0 and item["bm25_score"] > 0 for item in scored["items"])
    assert [i["rrf"] for i in scored["items"]] == sorted([i["rrf"] for i in scored["items"]], reverse=True)
    for item in scored["items"]:
        raw = (agent.kg.directory.parent / "corpus" / item["source"]).read_text(encoding="utf-8").splitlines()
        assert item["text"] == "\n".join(x.strip() for x in raw[item["line_start"] - 1:item["line_end"]] if x.strip())
    assert retriever.retrieve("不可更行 桂枝汤", 4, version="inactive")["status"] == "inactive_version"
    assert retriever.retrieve(" ", 4)["status"] == "no_match"
    assert all(len((retriever.retrieve("桂枝汤", k)["items"])) <= min(k, 12) for k in (1, 4, 99))


def test_eight_cq_answers_have_valid_numbered_evidence(agent: DAAgent) -> None:
    assertions = {
        "CQ-01": ["大枣", "桂枝", "甘草", "生姜", "芍药", "三两", "二两", "十二枚", "去皮", "炙", "擘"],
        "CQ-02": ["桂枝汤", "附子", "一枚", "炮去皮破八片"],
        "CQ-03": ["桂枝汤", "去 芍药"],
        "CQ-04": ["桂枝加葛根汤", "葛根汤", "汗出恶风", "无汗恶风", "林亿", "原文版", "不裁决"],
        "CQ-05": ["麻黄汤", "桂枝汤", "鉴别", "无汗而喘", "汗出恶风"],
        "CQ-06": ["发热", "干呕", "恶风", "汗出", "鼻鸣", "太阳中风"],
        "CQ-07": ["发汗后", "汗出而喘", "无大热", "不可更行桂枝汤", "麻黄杏仁甘草石膏汤", "条文 162"],
        "CQ-08": ["第12条", "第42条", "第234条", "第276条", "第372条", "第387条", "尚未补录"],
    }
    for cid, question in CQ_LIST:
        out = agent.ask(question, "validation-session")
        assert out["answer"] != "无法确定", (cid, out["validation"])
        assert out["validation"]["ok"] is True
        assert out["llm_used"] is False and out["trace"]
        assert all(s["status"] == "ok" for s in out["trace"])
        assert all(x in out["answer"] for x in assertions[cid]), cid
        assert all(i["id"] >= 1 and i["locator"] for i in out["citations"])
        assert all(i.get("version") for i in out["citations"])
        assert "语料关联行" not in out["answer"] and "来源：456" not in out["answer"]
        used = {int(n) for n in __import__("re").findall(r"\[(\d+)\]", out["answer"])}
        assert used and max(used) <= len(out["citations"])
    # Do not expose fake numeric doses for formulas without per-herb dose axioms.
    alt = agent.ask("麻黄杏子甘草石膏汤由哪些药物组成？")
    assert "仅列药名" in alt["answer"] and "三两" not in alt["answer"]


def test_graph_alias_and_symmetric_contrast_queries() -> None:
    kg = KnowledgeGraph()
    candidates = kg.candidates()
    assert candidates["aliases"]["麻杏甘石汤"] == "麻黄杏仁甘草石膏汤"
    assert candidates["aliases"]["杏子"] == "杏仁"
    forward = kg.query("contrastsWith", formula="桂枝汤", compare_with="麻黄汤")["rows"]
    reverse = kg.query("contrastsWith", formula="麻黄汤", compare_with="桂枝汤")["rows"]
    assert len(forward) == len(reverse) == 1
    assert {forward[0]["source_label"], forward[0]["target_label"]} == {"桂枝汤", "麻黄汤"}
    assert {reverse[0]["source_label"], reverse[0]["target_label"]} == {"桂枝汤", "麻黄汤"}
    pair = kg.query("contrastsWith", formula="桂枝加葛根汤", compare_with="葛根汤")["rows"]
    assert len(pair) == 1 and "有汗" in pair[0]["props"]["differentiator"]
    assert kg.query("contrastsWith", formula="桂枝加附子汤", compare_with="桂枝去芍药汤")["rows"] == []


def test_alias_entity_and_two_formula_routing(agent: DAAgent) -> None:
    fresh = lambda: DAAgent(kg=agent.kg, retriever=agent.retriever, use_llm=False)
    route = route_question("麻黄杏子甘草石膏汤由哪些药物组成？", agent.kg.candidates())
    assert route.formulas == ["麻黄杏仁甘草石膏汤"] and route.relations == ["composedOf"]
    alias = fresh().ask("麻杏甘石汤由哪些药组成？")
    assert "仅列药名" in alias["answer"] and alias["validation"]["ok"] and alias["route"]["formulas"] == ["麻黄杏仁甘草石膏汤"]
    pattern = fresh().ask("桂枝汤证是什么？")
    assert pattern["route"]["features"] == ["桂枝证"] and "对应方剂" in pattern["answer"] and pattern["validation"]["ok"]
    pair = agent.ask("桂枝加葛根汤和葛根汤的组成分别是什么？")
    assert pair["route"]["formulas"] == ["桂枝加葛根汤", "葛根汤"] and pair["route"]["relations"] == ["composedOf"]
    assert "桂枝加葛根汤组成" in pair["answer"] and "**葛根汤组成" in pair["answer"] and "麻黄" in pair["answer"]
    assert len(pair["citations"]) == 2 and pair["validation"]["ok"]
    no_diff = fresh().ask("桂枝加附子汤和桂枝去芍药汤有什么区别？")
    assert no_diff["answer"] == "无法确定" and no_diff["citations"] == []
    no_diff_route = route_question("桂枝加附子汤和桂枝去芍药汤有什么区别？", agent.kg.candidates())
    assert no_diff_route.formulas == ["桂枝加附子汤", "桂枝去芍药汤"]
    assert fresh().ask("桂枝汤与甘草汤鉴别")["answer"] == "无法确定"
    assert route_question("桂枝汤与甘草汤鉴别", agent.kg.candidates()).formulas == ["桂枝汤"]
    assert fresh().ask("柴胡桂枝汤的主治是什么？")["route"]["match_source"] == "boundary"
    contains = fresh().ask("桂枝加葛根汤里有没有麻黄？")
    assert "未见 麻黄" in contains["answer"] and contains["route"]["relations"] == ["composedOf"]
    has = fresh().ask("桂枝汤里面有没有桂枝？")
    assert "含 桂枝" in has["answer"] and has["validation"]["ok"]
    contrast = fresh().ask("桂枝汤和麻黄汤一样吗？")
    assert "无汗而喘" in contrast["answer"] and "汗出恶风" in contrast["answer"] and contrast["validation"]["ok"]


def test_alias_routing_missing_information_and_clarification(agent: DAAgent) -> None:
    aliases = agent.ask("桂枝法由哪些药物组成？")
    assert "**桂枝汤组成" in aliases["answer"]
    none = agent.ask("不存在的方由什么组成？")
    assert none["answer"] == "无法确定" and none["citations"] == [] and none["trace"] == []
    assert none["route"]["clauses"] == [] and none["validation"]["ok"]
    clarify = agent.ask("桂枝加葛根汤与葛根汤如何鉴别？", "clarify-1")
    assert clarify["answer"] != "无法确定" and clarify["clarification"]["formulas"][:2] == ["桂枝加葛根汤", "葛根汤"]
    assert "有汗" in clarify["answer"] and "不裁决" in clarify["answer"]
    follow = agent.ask("如果偏有汗呢？", "clarify-1")
    assert follow["answer"] != "无法确定" and follow["route"]["formulas"][:2] == ["桂枝加葛根汤", "葛根汤"]
    assert "尚未补录" in agent.ask("以桂枝汤为主治方的条文有哪几条？")["answer"]
    # Same question without a session is still answered with its own evidence; no cross-session carry-over.
    second = agent.ask("桂枝汤的主治症状有哪些？", "clarify-2")
    assert second["route"]["formulas"][0] == "桂枝汤"
    assert "鼻鸣" in second["answer"] and second["validation"]["ok"]


@pytest.mark.parametrize("q", ["我可以用桂枝汤吗？", "给我开个方", "我发热无汗吃什么？", "桂枝汤三两换算成多少克？", "柴胡桂枝汤的主治是什么？", "胸痛高热不退怎么办？"])
def test_boundaries_called_without_tools_or_llm(agent: DAAgent, q: str) -> None:
    out = agent.ask(q)
    assert out["llm_used"] is False and out["citations"] == []
    assert out["trace"][0]["status"] == "blocked" and out["route"]["match_source"] == "boundary"
    assert out["trace"][0]["tool"] is None


def test_guardrails_pii_and_citation_checks() -> None:
    assert pii_redact("电话 13812345678 邮箱 a@b.com") == "电话 [已脱敏电话] 邮箱 [已脱敏邮箱]"
    assert boundary("恶心想吐，发热，桂枝汤由哪些药组成？") is None
    assert boundary("我发热无汗吃什么？")[0] == "diagnosis"
    bad = validate_answer("桂枝三两 [1]", [{"id": 1, "text": "桂枝一两"}], facts_text="桂枝一两", no_evidence=False)
    assert bad[0] == "无法确定" and bad[1] is False
    assert validate_answer("桂枝三两 [2]", [{"id": 1, "text": "桂枝三两"}], facts_text="桂枝三两", no_evidence=False)[0] == "无法确定"
    assert validate_answer("无法确定", [], facts_text="", no_evidence=True)[1] is True
    assert validate_answer("桂枝三两?", [{"id": 1, "text": "桂枝三两"}], facts_text="桂枝三两", no_evidence=False)[0] == "无法确定"


def test_memory_is_session_scoped() -> None:
    mem = SessionMemory(max_turns=2)
    for q in ("一", "二", "三"):
        mem.add("a", q, {"answer": "无法确定", "route": {}, "citations": []})
    mem.add("b", "乙", {"answer": "无法确定", "route": {}, "citations": []})
    assert mem.last("a")["question"] == "三" and mem.last("b")["question"] == "乙"
    mem.delete("a")
    assert mem.last("a") is None


def test_optional_pg_connection_when_configured() -> None:
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL 未配置，跳过数据库集成测试")
    store = PgConversations(os.environ["TEST_DATABASE_URL"])
    assert store.connect()
    cid = store.create("test-user", "pytest")
    assert store.append(cid, "test-user", "桂枝汤？", {"answer": "无法确定"})
    assert not store.append("does-not-exist", "test-user", "x", {"answer": "无法确定"})
    if store.pool:
        store.pool.closeall()
