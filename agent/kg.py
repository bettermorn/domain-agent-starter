"""DAO 可追溯图谱：只读版本化 RDF；按类型驱动多跳取证，不向图上写入事实。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from rdflib import Literal, Graph, URIRef

ROOT = Path(__file__).resolve().parent.parent
ONT_DIR = ROOT / "ontology"
PREFIX = "http://example.org/dao#"
LOCAL_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RELATIONS = ("composedOf", "modifies", "contrastsWith", "treats", "symptomOfClause", "contraindicatedFor", "citedIn", "represents")
REL_ZH = {"composedOf": "组成", "modifies": "加减自", "contrastsWith": "与之鉴别", "treats": "主治", "symptomOfClause": "条文主症", "contraindicatedFor": "禁忌用于", "citedIn": "被条文引用", "represents": "对应证候"}


class KnowledgeGraph:
    def __init__(self, directory: str | Path = ONT_DIR):
        self.directory = Path(directory)
        self.graph = Graph()
        self.paths: list[Path] = []
        for f in ("ontology.ttl", "data.ttl"):
            p = self.directory / f
            if p.is_file():
                self.graph.parse(p, format="turtle")
                self.paths.append(p)
        self.concepts: dict[str, dict[str, str]] = {}
        self.aliases: dict[str, str] = {}
        self.sources: dict[str, str] = {}
        for cls in ("Formula", "Herb", "Feature", "Clause", "Pattern"):
            for node in self.graph.subjects(URI(LOCAL_TYPE), URI(PREFIX + cls)):
                name_node = self.graph.value(node, URI("name"))
                clause_node = self.graph.value(node, URI("clauseNo"))
                if name_node is not None or (cls == "Clause" and clause_node is not None):
                    n = str(name_node) if name_node is not None else str(clause_node)
                    ident = _local(node)
                    self.concepts[ident] = {"id": ident, "type": cls, "name": n}
                    self.aliases[n] = n
                    for alias in self.graph.objects(node, URI("alias")):
                        self.aliases.setdefault(str(alias), n)
                    self.sources[ident] = " / ".join(str(x) for x in self.graph.objects(node, URI("source")))
        self.notes: dict[str, str] = {}
        self.clause_texts: dict[str, str] = {}
        for ident in self.concepts:
            for note in self.graph.objects(URI(ident), URI("note")):
                self.notes[ident] = str(note)
            for text in self.graph.objects(URI(ident), URI("clauseText")):
                if str(text).strip():
                    self.clause_texts[ident] = str(text)
        self.edges: list[dict[str, Any]] = []
        for src, rel_node, tgt in self.graph:
            if not str(rel_node).startswith(PREFIX) or _local(rel_node) not in RELATIONS or not str(tgt).startswith(PREFIX):
                continue
            rel = _local(rel_node)
            ann = self._annotation(src, rel_node, tgt)
            props = {}
            if ann is not None:
                for prop, value in self.graph.predicate_objects(ann):
                    key = _local(prop)
                    if key not in ("annotatedSource", "annotatedProperty", "annotatedTarget"):
                        props[key] = value.toPython() if isinstance(value, Literal) else str(value)
            self.edges.append({"source": _local(src), "relation": rel, "target": _local(tgt), "props": props, "trace": _local(ann) if ann is not None else "", "triple": str(src)})
        shape_path = self.directory / "shapes.ttl"
        self.shapes: list[str] = []
        if shape_path.exists():
            shape_graph = Graph().parse(shape_path, format="turtle")
            self.shapes = sorted(_local(s) for s in shape_graph.subjects(URI(LOCAL_TYPE), URI("http://www.w3.org/ns/shacl#NodeShape")))
        self.version = hashlib.sha256(b"".join(p.read_bytes() for p in self.paths)).hexdigest()[:12]
        self.norm_to_uri = {v["name"]: k for k, v in self.concepts.items()}
        self.clause_uri = {v["name"]: k for k, v in self.concepts.items() if v["type"] == "Clause"}

    def _annotation(self, src: Any, rel: Any, tgt: Any) -> Any:
        owl = "http://www.w3.org/2002/07/owl#"
        for ann in self.graph.subjects(URI(owl + "annotatedSource"), src):
            if self.graph.value(ann, URI(owl + "annotatedProperty")) == rel and self.graph.value(ann, URI(owl + "annotatedTarget")) == tgt:
                return ann
        return None

    def _uri(self, local: str, expected: str) -> Any:
        for candidate in (URI(local), self.graph.namespace_manager.expand_curie(local)):
            if candidate and (candidate, URI(LOCAL_TYPE), URI(PREFIX + expected)) in self.graph:
                return candidate
        return URI(local)

    def candidates(self) -> dict[str, list[str] | dict[str, str]]:
        out = {key: sorted({v["name"] for v in self.concepts.values() if v["type"] == key}) for key in ("Formula", "Herb", "Feature", "Pattern")}
        out["Clause"] = sorted({str(v["name"]) for v in self.concepts.values() if v["type"] == "Clause"}, key=int)
        result: dict[str, list[str] | dict[str, str]] = {key.lower(): values for key, values in out.items()}
        result["aliases"] = {alias: canonical for alias, canonical in self.aliases.items() if alias != canonical}
        return result

    def terms(self) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {"formula": [], "feature": [], "clause": []}
        for ident, value in self.concepts.items():
            key = {"Formula": "formula", "Feature": "feature", "Clause": "clause"}.get(value["type"])
            if key:
                result[key].append(value["name"])
            for node, rel, target in self.graph:
                if _local(node) != ident or _local(rel) != "alias":
                    continue
                if key in ("formula", "feature"):
                    result[key].append(str(target))
        return {k: sorted(set(v), key=lambda x: (-len(x), x)) for k, v in result.items()}

    def find_formula(self, query: str) -> str | None:
        name = self.aliases.get(query, query)
        return name if name in self.names() else None

    def names(self) -> set[str]:
        return {v["name"] for v in self.concepts.values() if v["type"] == "Formula"}

    def label(self, ident: str, clause_no: int | None = None) -> str:
        if ident in self.concepts:
            return self.concepts[ident]["name"]
        if clause_no is not None:
            return str(clause_no)
        return ident

    def _record(self, edge: dict[str, Any]) -> dict[str, Any]:
        result = {**edge, "source_label": self.label(edge["source"]), "target_label": self.label(edge["target"]), "relation_zh": REL_ZH[edge["relation"]]}
        # A relation's own owl:Axiom is the provenance anchor for that relation, not other axioms in the ontology.
        property_role = {"composedOf": "object", "modifies": "object", "contrastsWith": "object", "treats": "object", "symptomOfClause": "object", "contraindicatedFor": "object", "citedIn": "object", "represents": "object"}.get(edge["relation"])
        result["props"] = {k: v for k, v in result.get("props", {}).items() if k not in ("type", "label")}
        if property_role is None:
            result["props"] = {}
        return result

    def query(self, relation: str, *, formula: str | None = None, compare_with: str | None = None, clause: int | None = None, feature: str | None = None, mode: str = "relation") -> dict[str, Any]:
        if relation not in RELATIONS:
            return {"rows": [], "methods": [], "status": "invalid_relation"}
        canonical = self.find_formula(formula) if formula else None
        against = self.find_formula(compare_with) if compare_with else None
        reverse_pair = False
        if (formula and not canonical) or (compare_with and not against):
            return {"rows": [], "methods": [f"SPARQL: {relation}"], "status": "unknown_formula"}
        if clause is not None and str(clause) not in {v["name"] for v in self.concepts.values() if v["type"] == "Clause"}:
            return {"rows": [], "methods": [f"SPARQL: {relation}"], "status": "unknown_clause"}
        name = self.aliases.get(feature, feature) if feature else None
        if feature and name not in self.aliases.values():
            return {"rows": [], "methods": [f"SPARQL: {relation}"], "status": "unknown_feature"}
        # Use SPARQL for relation selection and payload; concept normalization is done before selecting typed entities.
        tail_filters = []
        if relation == "contrastsWith" and canonical and against:
            a_id, b_id = self.norm_to_uri[canonical], self.norm_to_uri[against]
            tail_filters.append(f'BIND(<{URI(a_id)}> AS ?cs1) BIND(<{URI(b_id)}> AS ?ct1) BIND(<{URI(b_id)}> AS ?cs2) BIND(<{URI(a_id)}> AS ?ct2)')
            tail_filters.append('FILTER((?s = ?cs1 && ?t = ?ct1) || (?s = ?cs2 && ?t = ?ct2))')
        elif canonical:
            tail_filters.append(f'BIND(<{URI(self.norm_to_uri[canonical])}> AS ?selectedS) FILTER(?s = ?selectedS)')
        if against and relation != "contrastsWith":
            tail_filters.append(f'BIND(<{URI(self.norm_to_uri[against])}> AS ?selectedT) FILTER(?t = ?selectedT)')
        if name:
            named = self.norm_to_uri.get(name, name)
            tail_filters.append(f'BIND(<{URI(named)}> AS ?selectedN) FILTER(?s = ?selectedN)' if relation == "represents" else f'BIND(<{URI(named)}> AS ?selectedN) FILTER(?t = ?selectedN)')
        if clause is not None:
            cid = self.clause_uri.get(str(clause))
            if not cid:
                return {"rows": [], "methods": [f"SPARQL: :{relation}"], "status": "unknown_clause"}
            target_var = "?s" if relation == "symptomOfClause" else "?t"
            tail_filters.append(f'BIND(<{URI(cid)}> AS ?selectedC) FILTER({target_var} = ?selectedC)')
        if relation in ("composedOf", "modifies", "contrastsWith", "treats", "contraindicatedFor", "citedIn") and clause is None and not canonical and not against and not name:
            tail_filters.append('?s a :Formula')
        if relation == "symptomOfClause":
            tail_filters.append('?s a :Clause')
        if relation in ("treats", "contraindicatedFor", "citedIn") and not canonical and not against and not name and clause is None:
            tail_filters.append('?s a :Formula')
        if relation == "represents" and not canonical and not against and not name and clause is None:
            tail_filters.append('?s a :Pattern')
        if relation in ("modifies", "contrastsWith") and not canonical and not against and not name and clause is None and not any("?s a :Formula" in item for item in tail_filters):
            tail_filters.append('{ ?s a :Formula } UNION { ?t a :Formula }')
        label_clause = f'BIND({int(clause)} AS ?label)' if clause is not None else 'OPTIONAL { ?t :name ?label . }'
        sparql = f'''PREFIX : <{PREFIX}>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
SELECT ?s ?t ?st WHERE {{
  ?s :{relation} ?t .
  {' '.join(tail_filters)}
  OPTIONAL {{ ?st owl:annotatedSource ?s ; owl:annotatedProperty :{relation} ; owl:annotatedTarget ?t . FILTER(isBlank(?st)) }}
}}'''
        rows_by_edge: dict[tuple[str, str], dict[str, Any]] = {}
        try:
            for s, t, st in self.graph.query(sparql):
                key = (_local(s), _local(t))
                rec = rows_by_edge.setdefault(key, {"source": _local(s), "target": _local(t), "relation": relation, "props": {}, "trace": _local(st) if st is not None else ""})
                if clause is not None:
                    rec["props"].setdefault("clause_label", []).append(str(clause))
                if st is not None:
                    for prop, val in self.graph.predicate_objects(st):
                        if _local(prop) in {"dose", "preparation", "source", "addedHerb", "removedHerb", "addedDose", "removedDose", "differentiator", "note", "isMainTreatment"}:
                            p = _local(prop)
                            v = val.toPython() if isinstance(val, Literal) else str(val)
                            rec["props"].setdefault(p, []).append(v)
                if relation == "contraindicatedFor":
                    for prop, val in self.graph.predicate_objects(t):
                        if _local(prop) in {"note", "source"}:
                            rec["props"].setdefault(_local(prop), []).append(str(val))
                if relation == "citedIn":
                    for prop, val in self.graph.predicate_objects(t):
                        if _local(prop) in {"clauseText", "source", "clauseNo"}:
                            rec["props"].setdefault(_local(prop), []).append(val.toPython() if isinstance(val, Literal) else str(val))
        except Exception as exc:
            return {"rows": [], "methods": [f"SPARQL failed: {exc}"], "status": "query_error"}
        rows = []
        for edge in rows_by_edge.values():
            labels = edge["props"].pop("clause_label", []) if isinstance(edge["props"], dict) else []
            normalized = {}
            for key, value in (edge["props"].items() if isinstance(edge["props"], dict) else []):
                normalized[key] = value[0] if isinstance(value, list) and len(value) == 1 else value
            if clause is not None:
                edge["clause_no"] = clause
                normalized["clause_no"] = clause
                labels = [str(clause)]
            edge["props"] = normalized
            edge["target_label"] = labels[0] if labels else self.label(edge["target"])
            record = self._record(edge)
            if clause is not None:
                record["clause_no"] = clause
                record["source"] = str(clause)
                record["source_label"] = str(clause)
            if against and relation == "contrastsWith" and canonical:
                record["requested_pair"] = [canonical, against]
            if against and relation == "contrastsWith":
                # Ontology's symmetric contrast records can be stored in either direction; query uses an ordered pair.
                if {record["source_label"], record["target_label"]} != {canonical, against}:
                    continue
            if mode == "predicates":
                record["predicate"] = "；".join(f"{k} = {v}" for k, v in sorted(record["props"].items()))
            rows.append(record)
        return {"rows": sorted(rows, key=lambda r: (str(r["source_label"]), str(r["target_label"]))), "methods": [f"SPARQL: :{relation}"], "status": "matched" if rows else "no_match"}

    def expand(self, seed: str, relation: str | None = None, depth: int = 2) -> dict[str, Any]:
        canonical = self.find_formula(seed)
        if not canonical:
            return {"nodes": [], "edges": [], "paths": [], "status": "unknown_formula"}
        allowed = {"modifies", "composedOf", "contrastsWith", "citedIn", "treats", "contraindicatedFor"}
        rels = {relation} if relation in allowed else allowed
        front, seen = {canonical}, {canonical}
        selected: dict[tuple[str, str, str], dict[str, Any]] = {}
        paths = []
        for step in range(min(max(depth, 1), 3)):
            nxt = set()
            for e in self.edges:
                if e["relation"] not in rels:
                    continue
                src, tgt = self.label(e["source"]), self.label(e["target"])
                reverse = e["relation"] in ("modifies", "contrastsWith") and tgt in front
                forward = e["relation"] != "contrastsWith" and src in front or e["relation"] == "contrastsWith" and src in front
                if not (forward or reverse):
                    continue
                key = e["source"], e["relation"], e["target"]
                outgoing = self._record(e)
                if reverse:
                    outgoing["direction"] = "reverse"
                if key not in selected and len(selected) < 60:
                    selected[key] = outgoing
                node = src if reverse else tgt
                if node not in seen and len(seen) < 40:
                    seen.add(node)
                    nxt.add(node)
                    paths.append({"seed": canonical, "depth": step + 1, "source": outgoing["source_label"], "relation": e["relation"], "target": outgoing["target_label"], "direction": outgoing.get("direction", "forward"), "trace": outgoing["trace"]})
            front = nxt
            if not front:
                break
        return {"nodes": sorted(seen), "edges": list(selected.values()), "paths": paths, "status": "matched" if selected else "no_match"}

    def serialize_subgraph(self, formula: str, depth: int = 2) -> dict[str, Any]:
        ex = self.expand(formula, depth=depth)
        return {"format": "dao-subgraph/v1", "root": ex.get("nodes") and formula or formula, "nodes": ex["nodes"], "paths": ex["paths"], "edges": ex["edges"], "version": self.version, "status": ex["status"]}

    def detail(self, name: str) -> dict[str, Any]:
        canonical = self.find_formula(name)
        if not canonical:
            return {}
        ident = next(k for k, v in self.concepts.items() if v["name"] == canonical)
        return {"name": canonical, "id": ident, "source": self.sources.get(ident, ""), "expansion": self.expand(canonical, depth=2), "subgraph": self.serialize_subgraph(canonical)}


def URI(local: str) -> URIRef:
    return URIRef(PREFIX + local if not local.startswith("http") else local)


def _local(value: Any) -> str:
    return str(value).split("#")[-1]


def load_graph(directory: str | Path = ONT_DIR) -> KnowledgeGraph:
    return KnowledgeGraph(directory)
