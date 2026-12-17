#!/usr/bin/env python3
"""OA-CQ-v0.1 本体检查脚本。

流程：
1. 用 rdflib 加载 ontology.ttl（本体）与 data.ttl（实例）；
2. 用 pyshacl 按 shapes.ttl 校验数据；
3. 逐条执行 ontology/queries.rq 中的 CQ 查询，打印每条 CQ 的命中行数。

用法：python scripts/check_ontology.py
退出码：0 = 全部通过；1 = 有形状违规或 CQ 命中数为 0。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from rdflib import Graph

ROOT = Path(__file__).resolve().parents[1]
ONT_DIR = ROOT / "ontology"

CQ_BLOCK_RE = re.compile(r"^#\s*(CQ-\d+)\b", re.MULTILINE)


def split_queries(text: str) -> dict[str, str]:
    """按 `# CQ-XX` 注释切分 queries.rq，返回 {CQ 编号: SPARQL}。"""
    matches = list(CQ_BLOCK_RE.finditer(text))
    blocks: dict[str, str] = {}
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[m.start():end].strip()
        # 去掉注释行后交给 rdflib 执行
        sparql = "\n".join(
            line for line in block.splitlines() if not line.lstrip().startswith("#")
        ).strip()
        blocks[m.group(1)] = sparql
    return blocks


def main() -> int:
    try:
        from pyshacl import validate
    except ImportError:
        print("pyshacl 未安装：pip install pyshacl", file=sys.stderr)
        return 2

    ontology = Graph().parse(ONT_DIR / "ontology.ttl", format="turtle")
    data = Graph().parse(ONT_DIR / "data.ttl", format="turtle")
    shapes = Graph().parse(ONT_DIR / "shapes.ttl", format="turtle")

    print(f"[ontology] {len(ontology)} 三元组")
    print(f"[data]     {len(data)} 三元组")
    print(f"[shapes]   {len(shapes)} 三元组")

    # 1) SHACL 校验（inference="none"：只按 data.ttl 中显式声明的类型校验，
    #    避免 rdfs 推理把无 domain 约束的个体并进其它 shape）
    conforms, _, report = validate(
        data, shacl_graph=shapes, ont_graph=ontology, inference="none"
    )
    print(f"\n[SHACL] conforms = {conforms}")
    if not conforms:
        print(report)

    # 2) 逐条 CQ 查询
    print("\n[CQ] 查询命中行数：")
    queries = split_queries((ONT_DIR / "queries.rq").read_text(encoding="utf-8"))
    ok = bool(conforms)
    for cq, sparql in queries.items():
        try:
            rows = list(data.query(sparql))
        except Exception as exc:  # 查询语法/执行错误要显式报出
            print(f"  {cq}: ERROR {exc}")
            ok = False
            continue
        print(f"  {cq}: {len(rows)} rows")
        if not rows:
            ok = False
    if not queries:
        print("  (queries.rq 中没有找到 # CQ-XX 块)")
        ok = False

    print("\nRESULT:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
