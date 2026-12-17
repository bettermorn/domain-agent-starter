"""权威语料层：原文分块、本地特征向量 + BM25 + RRF；只检索显式激活版本。"""
from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus"
EMBEDDED_LIMIT = 12


def _plain(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _terms(text: str) -> list[str]:
    text = _plain(text)
    return list(text) + [a + b for a, b in zip(text, text[1:])]


def _chunks(path: Path, text: str) -> list[dict[str, Any]]:
    rows = text.splitlines()
    chunks, buffer, start, end = [], [], 1, 1

    def flush() -> None:
        nonlocal buffer
        if buffer:
            chunks.append({"id": f"{path.name}:{start}-{end}", "source": path.name, "line_start": start, "line_end": end, "text": "\n".join(buffer), "sha256": hashlib.sha256("\n".join(buffer).encode()).hexdigest()})
            buffer = []

    for number, raw in enumerate(rows, 1):
        line = raw.strip()
        if not line:
            continue
        size = sum(map(len, buffer))
        if buffer and (size + len(line) > 380 or len(buffer) >= 4):
            flush()
        if not buffer:
            start = number
        if len(line) > 380:
            for off in range(0, len(line), 380):
                if buffer:
                    flush()
                    start = number
                buffer.append(line[off:off + 380])
                end = number
                flush()
            continue
        buffer.append(line)
        end = number
    flush()
    return chunks


class HybridRetriever:
    def __init__(self, corpus_dir: str | Path = CORPUS, dim: int = 384):
        self.corpus_dir, self.dim = Path(corpus_dir), dim
        self.chunks: list[dict[str, Any]] = []
        self.version = ""
        self.document_count = 0
        self.documents: list[dict[str, Any]] = []
        self._matrix = np.zeros((0, dim), dtype=np.float32)
        self._df: Counter[str] = Counter()
        self._length = np.zeros(1, dtype=np.float32)
        self._post: dict[str, set[int]] = defaultdict(set)
        self._tf: list[Counter[str]] = []
        self.mode = "in-memory"

    def _embed(self, text: str) -> np.ndarray:
        vals = [0.0] * self.dim
        for term, count in Counter(_terms(text)).items():
            digest = hashlib.blake2b(term.encode(), digest_size=8).digest()
            vals[int.from_bytes(digest[:4], "big") % self.dim] += (1 if digest[4] % 2 else -1) * (1 + math.log(count))
        arr = np.asarray(vals, dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm else arr

    def index(self) -> "HybridRetriever":
        self.chunks, self.documents = [], []
        for path in sorted(self.corpus_dir.glob("*.txt")):
            raw = path.read_text(encoding="utf-8")
            entries = _chunks(path, raw)
            self.chunks.extend(entries)
            self.documents.append({"source": path.name, "lines": len(raw.splitlines()), "chunks": len(entries), "sha256": hashlib.sha256(raw.encode()).hexdigest()[:16], "active": True})
        self.document_count = len(self.documents)
        source_version = "".join(d["sha256"] for d in self.documents)
        self.version = hashlib.sha256(source_version.encode()).hexdigest()[:12]
        self._df, self._post, self._tf = Counter(), defaultdict(set), []
        for i, c in enumerate(self.chunks):
            tf = Counter(_terms(c["text"]))
            self._tf.append(tf)
            for t in tf:
                self._df[t] += 1
                self._post[t].add(i)
        self._length = np.asarray([sum(tf.values()) for tf in self._tf], dtype=np.float32)
        self._matrix = np.vstack([self._embed(c["text"]) for c in self.chunks]) if self.chunks else np.zeros((0, self.dim), dtype=np.float32)
        return self

    def _bm25(self, query: str, limit: int) -> list[tuple[int, float]]:
        terms = list(dict.fromkeys(_terms(query)))
        if not terms or not self.chunks:
            return []
        n, avg = len(self.chunks), max(float(self._length.mean()), 1.0)
        k1, b = 1.5, 0.75
        scores: dict[int, float] = defaultdict(float)
        for t in terms:
            df = self._df[t]
            if not df:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for i in self._post[t]:
                tf = self._tf[i][t]
                scores[i] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * self._length[i] / avg))
        return sorted(((i, round(score, 6)) for i, score in scores.items()), key=lambda p: (-p[1], p[0]))[:limit]

    def retrieve(self, query: str, k: int = 4, *, version: str | None = None) -> dict[str, Any]:
        k = max(1, min(int(k), EMBEDDED_LIMIT))
        if version and version != self.version:
            return {"items": [], "methods": ["vector", "bm25", "rrf"], "version": self.version, "status": "inactive_version"}
        if not self.chunks:
            return {"items": [], "methods": ["vector", "bm25", "rrf"], "version": self.version, "status": "empty"}
        q = self._embed(query)
        dense = np.dot(self._matrix, q)
        dense_ids = [int(i) for i in np.argsort(-dense) if dense[i] > 0]
        sparse = self._bm25(query, max(48, k * 8))
        # Enforce explicitly cited formula names and negative phrase boundaries to reduce lexical drift.
        for label in {x for x in re.findall(r"桂枝加葛根汤|桂枝去芍药汤|桂枝加附子汤|麻黄杏仁甘草石膏汤|麻黄杏子甘草石膏汤|桂枝汤|葛根汤|麻黄汤", query)}:
            sparse = [(i, score) for i, score in sparse if label in _plain(self.chunks[i]["text"])]
        if "不可更行" in query:
            sparse = [(i, score) for i, score in sparse if "不可更行" in _plain(self.chunks[i]["text"])]
        rrf: dict[int, float] = defaultdict(float)
        for rank, i in enumerate(dense_ids, 1):
            rrf[i] += 1 / (60 + rank)
        for rank, (i, _) in enumerate(sparse, 1):
            rrf[i] += 1 / (60 + rank)
        d_rank = {i: rank for rank, i in enumerate(dense_ids, 1)}
        s_rank = {i: rank for rank, (i, _) in enumerate(sparse, 1)}
        s_score = {i: score for i, score in sparse}
        # A query with no lexical support is not silently treated as a useful exact answer.
        eligible = [(i, score) for i, score in rrf.items() if s_rank.get(i, 99) <= 36]
        eligible.sort(key=lambda p: (-p[1], p[0]))
        items = []
        for i, score in eligible[:k]:
            c = self.chunks[i]
            items.append({**c, "citation_id": f"{c['source']}:{c['line_start']}-{c['line_end']}", "citation": f"[{len(items) + 1}]", "excerpt": c["text"][:320], "score": round(score, 6), "rrf": round(score, 6), "dense_rank": d_rank.get(i), "dense_score": round(float(dense[i]), 5), "bm25_rank": s_rank.get(i), "bm25_score": s_score.get(i), "version": self.version})
        return {"items": items, "methods": ["vector", "bm25", "rrf"], "version": self.version, "status": "matched" if items else "no_match"}

    def sync_db(self, dsn: str | None = None) -> str:
        """可选同步：使用 PostgreSQL + pgvector；未配置时内置活跃版本仍可独立工作。"""
        dsn = dsn or os.getenv("DATABASE_URL")
        if not dsn:
            return "not_configured"
        import psycopg2
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute("""CREATE TABLE IF NOT EXISTS corpus_chunks (
                version TEXT NOT NULL, chunk_id TEXT NOT NULL, source TEXT NOT NULL, line_start INT NOT NULL,
                line_end INT NOT NULL, content TEXT NOT NULL, active BOOLEAN NOT NULL DEFAULT true,
                embedding vector(384) NOT NULL, PRIMARY KEY (version, chunk_id))""")
            cur.execute("UPDATE corpus_chunks SET active=false WHERE version<>%s", (self.version,))
            for i, row in enumerate(self.chunks):
                vector = "[" + ",".join(f"{x:.6f}" for x in self._matrix[i]) + "]"
                cur.execute("""INSERT INTO corpus_chunks(version,chunk_id,source,line_start,line_end,content,active,embedding)
                    VALUES(%s,%s,%s,%s,%s,%s,true,%s) ON CONFLICT(version,chunk_id) DO UPDATE SET content=EXCLUDED.content,
                    active=true, embedding=EXCLUDED.embedding""", (self.version, row["id"], row["source"], row["line_start"], row["line_end"], row["text"], vector))
        self.mode = "pgvector"
        return self.mode
