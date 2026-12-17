"""CQ 覆盖率 + 关系声明约束的回归测试。

运行：
    pytest test_cq.py -q
覆盖：
1. ontology.check_relation / assert_relation / add_relation 的写入前拦截与报错说明；
2. generated_shapes / export_shapes 生成的 SHACL 形状能拦住违规数据；
3. cq.run_all 对本地 ontology 数据的覆盖率 = 100%，逐条 CQ 命中数符合 expect。
"""
from __future__ import annotations

import pytest
from pathlib import Path
from rdflib import Graph, URIRef

import cq
import ontology as ont


# ------------------------------------------------------------------ 关系约束
def test_check_relation_ok():
    assert ont.check_relation("Formula", "composedOf", "Herb") is None
    assert ont.check_relation("Formula", "modifies", "Formula") is None
    assert ont.check_relation("Formula", "contrastsWith", "Formula") is None
    assert ont.check_relation("Clause", "symptomOfClause", "Feature") is None
    assert ont.check_relation("Formula", "contraindicatedFor", "Feature") is None
    assert ont.check_relation("Formula", "citedIn", "Clause") is None
    assert ont.check_relation("Pattern", "represents", "Formula") is None


def test_check_relation_violations():
    # 起点类型错
    assert ont.check_relation("Herb", "composedOf", "Herb")
    # 终点类型错
    assert ont.check_relation("Formula", "composedOf", "Formula")
    # 未定义关系
    assert ont.check_relation("Formula", "noSuchRel", "Herb")
    # 起止都错
    assert ont.check_relation("Clause", "composedOf", "Clause")


def test_assert_relation_raises_with_message():
    with pytest.raises(ont.OntologyViolation) as ei:
        ont.assert_relation("Herb", "composedOf", "Herb")
    msg = str(ei.value)
    assert "起点类型" in msg and "Herb" in msg

    with pytest.raises(ont.OntologyViolation):
        ont.assert_relation("Formula", "composedOf", "Pattern")


def test_add_relation_intercepts_before_write():
    g = Graph()
    src, dst = URIRef("urn:t:f1"), URIRef("urn:t:h1")
    # 违规：直接报错，且图里不会写入
    with pytest.raises(ont.OntologyViolation):
        ont.add_relation(g, src, "composedOf", dst, src_type="Formula", dst_type="Feature")
    assert (src, ont.DAO["composedOf"], dst) not in g
    # 合法：正常写入
    ont.add_relation(g, src, "composedOf", dst, src_type="Formula", dst_type="Herb")
    assert (src, ont.DAO["composedOf"], dst) in g


def test_bulk_relations_atomicity():
    g = Graph()
    good = (URIRef("urn:t:f1"), "treats", URIRef("urn:t:feat1"), "Formula", "Feature")
    bad = (URIRef("urn:t:f1"), "treats", URIRef("urn:t:h1"), "Formula", "Herb")
    with pytest.raises(ont.OntologyViolation):
        ont.bulk_relations(g, [good, bad])
    # 原子性：有任一条违规，整批都不写入
    assert len(g) == 0
    n = ont.bulk_relations(g, [good])
    assert n == 1 and len(g) == 1


# ------------------------------------------------------------------ SHACL 形状
def test_generated_shapes_structure():
    g = ont.generated_shapes()
    from rdflib.namespace import SH, RDF
    d = ont.DAO
    for rel in ont.RELATION_SPEC:
        shape = d[f"{rel}RangeShape"]
        assert (shape, RDF.type, SH.NodeShape) in g
        assert (shape, SH.targetSubjectsOf, d[rel]) in g


def test_generated_shapes_catches_bad_data():
    """由关系声明生成的 SHACL 形状，能拦住一条违规三元组。"""
    from pyshacl import validate
    from rdflib.namespace import RDF, SH

    data = Graph()
    d = ont.DAO
    bad_src = URIRef("urn:t:bad")
    bad_dst = URIRef("urn:t:bad2")
    data.add((bad_src, RDF.type, d.Formula))
    data.add((bad_dst, RDF.type, d.Feature))
    data.add((bad_src, d.composedOf, bad_dst))  # composedOf 应为 Formula → Herb，这里终点是 Feature

    conforms, report, _ = validate(
        data, shacl_graph=ont.generated_shapes(), inference="none"
    )
    assert not conforms
    msgs = " ".join(str(m) for m in report.objects(None, SH.resultMessage))
    assert "composedOf" in msgs and "终点类型" in msgs


def test_local_data_conforms_generated_shapes():
    """本地 data.ttl 应同时通过 shapes.ttl 与生成的范围形状。"""
    from pyshacl import validate

    g = cq.load_graph()
    shapes = ont.all_shapes()
    conforms, _, _ = validate(g, shacl_graph=shapes, inference="none")
    assert conforms, "data.ttl 未通过 shapes.ttl + generated_shapes 校验"


def test_export_shapes_writes_file():
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = ont.export_shapes(Path(td) / "shapes.generated.ttl")
        assert p.exists() and "composedOfRangeShape" in p.read_text(encoding="utf-8")


# ------------------------------------------------------------------ CQ 覆盖率
def test_cq_coverage_full():
    r = cq.run_all()
    assert r["total"] == 8
    assert r["coverage"] == 1.0, [x for x in r["results"] if not x["ok"]]
    assert r["passed"] == 8


@pytest.mark.parametrize("cid", [c[0] for c in cq.CQ_LIST])
def test_each_cq_answerable(cid):
    r = cq.run_all()
    item = next(x for x in r["results"] if x["id"] == cid)
    assert item["ok"], f"{cid} 未通过: {item}"
    assert item["hit"] == item["expected"]
    assert item["hit"] >= 1


def test_cq_detects_missing_query():
    """若 queries.rq 少了某条 CQ，覆盖率应下降且该项标错（不抛异常）。"""
    import tempfile, shutil
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        src = Path(__file__).resolve().parent / "ontology"
        dst = Path(td) / "ontology"
        shutil.copytree(src, dst)
        q = dst / "queries.rq"
        text = q.read_text(encoding="utf-8")
        # 把 CQ-08 的块删掉
        idx = text.find("# ---------------------------------------------------------------- CQ-08")
        q.write_text(text[:idx], encoding="utf-8")
        r = cq.run_all(ontology_dir=dst)
        assert r["total"] == 8
        assert r["passed"] == 7
        assert r["coverage"] == pytest.approx(7 / 8)
        assert r["ok"] is False
        missing = next(x for x in r["results"] if x["id"] == "CQ-08")
        assert "缺少" in (missing["error"] or "")
