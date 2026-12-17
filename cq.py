"""能力问句（CQ）覆盖率检查（参考 OffshoreWindOnMAgent 的 windom/cq.py + TCM 的 cq_results）。

- CQ 定义：OA-CQ-v0.1 的 8 条问题，每条对应 ontology/queries.rq 里一个 SPARQL 查询；
- 每条查询头上有 `# expect: N`，命中行数等于 N 才算通过；
- CQ 覆盖率 = 通过条数 / 总条数（可加最小覆盖率门禁）。

用法：
    python cq.py            # 打印每条 CQ 命中行数与覆盖率，非 100% 时退出码 1
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from rdflib import Graph

ROOT = Path(__file__).resolve().parent
ONT_DIR = ROOT / "ontology"

# --------------------------------------------------------------------------
# CQ 清单：编号 -> 问题（与 docs/oa/OA-CQ-v0.1.md 一致）
# --------------------------------------------------------------------------
CQ_LIST: list[tuple[str, str]] = [
    ("CQ-01", "桂枝汤由哪些药物组成，原文剂量各是多少？"),
    ("CQ-02", "桂枝加附子汤是由哪首方加减而来？加了什么？"),
    ("CQ-03", "桂枝去芍药汤与桂枝汤相比去了什么药？"),
    ("CQ-04", "桂枝加葛根汤与葛根汤如何鉴别？"),
    ("CQ-05", "麻黄汤与桂枝汤的鉴别要点是什么？"),
    ("CQ-06", "条文 12 的主症里，哪些出现在桂枝汤的适应症里？"),
    ("CQ-07", "什么情况下“不可更行桂枝汤”？"),
    ("CQ-08", "以桂枝汤为主治方的条文有哪几条？"),
]

CQ_ID_RE = re.compile(r"^#\s*(CQ-\d+)", re.MULTILINE)
EXPECT_RE = re.compile(r"^#\s*expect:\s*(\d+)", re.MULTILINE)


@dataclass
class CQResult:
    id: str
    question: str
    expected: int | None
    hit: int = 0
    ok: bool = False
    error: str | None = None
    rows: list[tuple[str, ...]] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "question": self.question,
            "expected": self.expected,
            "hit": self.hit,
            "ok": self.ok,
            "error": self.error,
            "rows": self.rows[:5],
        }


def parse_queries(text: str) -> dict[str, tuple[str, str]]:
    """解析 queries.rq，返回 {CQ 编号: (SPARQL 文本, 期望行数文本)}。"""
    blocks = list(CQ_ID_RE.finditer(text))
    out: dict[str, tuple[str, str]] = {}
    for i, m in enumerate(blocks):
        end = blocks[i + 1].start() if i + 1 < len(blocks) else len(text)
        block = text[m.start():end]
        cid = m.group(1)
        exp = EXPECT_RE.search(block)
        sparql = "\n".join(
            line for line in block.splitlines() if not line.lstrip().startswith("#")
        ).strip()
        out[cid] = (sparql, exp.group(1) if exp else "")
    return out


def load_graph(ontology_dir: Path | str = ONT_DIR) -> Graph:
    """加载 ontology.ttl + data.ttl 为一张图（CQ 查询在实例图上执行）。"""
    d = Path(ontology_dir)
    g = Graph()
    for name in ("ontology.ttl", "data.ttl"):
        p = d / name
        if p.exists():
            g.parse(str(p), format="turtle")
    return g


def run_all(
    graph: Graph | None = None,
    ontology_dir: Path | str = ONT_DIR,
    min_coverage: float = 1.0,
) -> dict:
    """运行全部 CQ，返回 {total, passed, coverage, results, ok}。

    - ``ok``：覆盖率 >= min_coverage（默认要求 100%）。
    - 每条 CQ 返回 CQResult 字典，含命中行数与前几行结果。
    """
    d = Path(ontology_dir)
    queries = parse_queries((d / "queries.rq").read_text(encoding="utf-8"))
    g = graph if graph is not None else load_graph(d)

    results: list[CQResult] = []
    for cid, question in CQ_LIST:
        item = CQResult(id=cid, question=question, expected=None)
        if cid not in queries:
            item.error = f"queries.rq 中缺少 {cid} 查询"
            results.append(item)
            continue
        sparql, exp_text = queries[cid]
        item.expected = int(exp_text) if exp_text else None
        try:
            rows = list(g.query(sparql))
            item.rows = [tuple(str(v) for v in r) for r in rows]
            item.hit = len(rows)
            if item.expected is None:
                item.ok = item.hit >= 1
                item.error = None if item.ok else "命中 0 行"
            else:
                item.ok = item.hit == item.expected
                if not item.ok:
                    item.error = f"命中 {item.hit} 行，期望 {item.expected} 行"
        except Exception as exc:  # 查询失败要显式呈现，不吞掉
            item.error = f"查询异常: {exc}"
        results.append(item)

    total = len(results)
    passed = sum(1 for r in results if r.ok)
    coverage = passed / total if total else 0.0
    return {
        "total": total,
        "passed": passed,
        "coverage": coverage,
        "ok": coverage >= min_coverage,
        "results": [r.as_dict() for r in results],
    }


def main() -> int:
    report = run_all()
    print(f"CQ 覆盖率: {report['passed']}/{report['total']} = {report['coverage']:.1%}")
    for r in report["results"]:
        mark = "PASS" if r["ok"] else "FAIL"
        exp = f"expect {r['expected']}" if r["expected"] is not None else "no expect"
        extra = f"  [{r['error']}]" if r["error"] else ""
        print(f"  [{mark}] {r['id']}  hit={r['hit']}  ({exp})  {r['question']}{extra}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
