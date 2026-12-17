"""白名单工具注册：参数同时标注本体概念类型；无任意 SPARQL/SQL/文件路径参数。"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from .kg import KnowledgeGraph
from .rag import HybridRetriever
from .route import REL, TOOL_CONTRACTS, Route, validate_tool_args


class ToolError(ValueError):
    pass


@dataclass
class Tool:
    name: str
    desc: str
    schema: dict[str, str]
    fn: Callable[[dict[str, Any]], Any]


class ToolRegistry:
    def __init__(self, kg: KnowledgeGraph, retriever: HybridRetriever, whitelist: set[str] | None = None):
        self.kg, self.retriever = kg, retriever
        self.candidates = kg.candidates()
        self._tools: dict[str, Tool] = {}
        self.register("query_graph", "图谱关系查询（组成、加减、鉴别、主治、禁忌、条文引用）", self._query)
        self.register("doc_search", "古籍原文混合检索（向量 + BM25 + RRF），仅活跃版本", self._search)
        self.register("subgraph", "导出以方为中心的可追溯子图", self._subgraph)
        self.register("expand_graph", "沿本体关系扩展多跳证据", self._expand)
        self.whitelist = whitelist if whitelist is not None else set(self._tools)

    def register(self, name: str, desc: str, fn: Callable[[dict[str, Any]], Any]) -> None:
        if name not in TOOL_CONTRACTS:
            raise ToolError(f"工具 {name} 没有本体类型契约")
        self._tools[name] = Tool(name, desc, dict(TOOL_CONTRACTS[name]), fn)

    def describe(self) -> list[dict[str, Any]]:
        return [{"name": t.name, "description": t.desc, "params": t.schema, "whitelisted": t.name in self.whitelist} for t in self._tools.values() if t.name in self.whitelist]

    def call(self, name: str, args: dict[str, Any], route: Route, trace: list[dict[str, Any]]) -> Any:
        if name not in self.whitelist or name not in self._tools:
            raise ToolError(f"工具 {name} 不在白名单")
        tool = self._tools[name]
        step: dict[str, Any] = {"tool": name, "args": args, "status": "running", "ms": 0}
        trace.append(step)
        started = time.perf_counter()
        try:
            checked = validate_tool_args(name, {k: v for k, v in args.items() if v is not None}, self.candidates, route)
            output = tool.fn(checked)
            step.update(status="ok", ms=round((time.perf_counter() - started) * 1000), summary=f"来自 {output.get('methods', [])}; {output.get('status', 'ok')}", schema=tool.schema)
            return output
        except Exception as exc:
            step.update(status="error", ms=round((time.perf_counter() - started) * 1000), error=str(exc))
            if isinstance(exc, ToolError):
                raise
            raise ToolError(str(exc)) from exc

    def _query(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.kg.query(args["relation"], formula=args.get("formula"), compare_with=args.get("compare_with"), clause=args.get("clause"), feature=args.get("feature"), mode=args.get("mode", "relation"))

    def _search(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.retriever.retrieve(args["query"], args.get("k", 4), version=args.get("version"))

    def _subgraph(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.kg.serialize_subgraph(args["formula"], args.get("depth", 2))

    def _expand(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.kg.expand(args["seed"], args.get("relation"), args.get("depth", 2))
