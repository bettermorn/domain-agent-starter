"""三层 Agent 记忆（参考 TCMRxAgent 的 mem_session / mem_turns / mem_long 设计，只读参考未修改其仓库）。

1. 工作记忆 WorkingMemory：当前会话的槽位——最近引用的方剂/证候/条文、最近一次澄清追问、最近的话题、轮数。
   会话开始时从内存/LRU 恢复；用于澄清追问、指代（如“它的组成是什么”）与上下文提示。
2. 逐轮记录 TurnLog：每一轮问答（脱敏后）按顺序记录，带路由、引用、风险、版本；持久化可用
   SessionMemory（进程内）或 ``PgMemoryStore``（PostgreSQL 的 agent_turns 表）。
3. 长期记忆 LongTermMemory：跨会话的用户学习画像、常查方剂、高频问题摘要，可按关键词/余弦相似度召回；
   也可使用 ``PgMemoryStore`` 的 agent_long_term 表（自带 384 维向量，pgvector 可选）。

隐私：所有写入前做 PII 脱敏；用户标识（owner）可用 ``user_key`` 做 SHA-256 短期哈希（加盐可选），
避免在长期记忆里保存明文标识。错误/被拦截（L3）的轮次不会写入长期记忆，也不会污染工作记忆槽位。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from collections import OrderedDict, Counter
from typing import Any, Callable

from .guardrails import pii_redact


def _tokens(text: str) -> list[str]:
    """中文单字 + 相邻双字 + 英文/数字词，用于无嵌入依赖时的相似度召回。"""
    plain = re.sub(r"\s+", "", text or "").lower()
    return list(plain) + [a + b for a, b in zip(plain, plain[1:])] + re.findall(r"[a-z0-9]+", plain.lower())


def _vector(text: str, dim: int = 64) -> list[float]:
    vals = [0.0] * dim
    for tok in _tokens(text):
        h = hashlib.blake2b(tok.encode(), digest_size=8).digest()
        vals[int.from_bytes(h[:4], "big") % dim] += 1.0 if h[4] % 2 else -1.0
    norm = math.sqrt(sum(v * v for v in vals)) or 1.0
    return [round(v / norm, 6) for v in vals]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _hash_user(user_id: str | None) -> str:
    if not user_id:
        return "anonymous"
    salt = os.getenv("MEMORY_HASH_SALT", "dao-teaching-memory")
    return hashlib.sha256(f"{salt}:{user_id}".encode()).hexdigest()[:24]


def _route(response: dict[str, Any]) -> dict[str, Any]:
    return response.get("route") or {}


class SessionMemory:
    """工作记忆 + 逐轮记录（线程内 LRU，可被 PgMemoryStore 持久化替换）。"""

    def __init__(self, max_turns: int = 200, max_sessions: int = 500):
        self.max_turns = max_turns
        self.max_sessions = max_sessions
        self._turns: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        self._slots: dict[str, dict[str, Any]] = {}
        self.turn_log: list[dict[str, Any]] = []

    def _ensure(self, session_id: str) -> None:
        if session_id not in self._turns:
            self._turns[session_id] = []
            self._slots[session_id] = {
                "recent_formulas": [],
                "recent_features": [],
                "recent_clauses": [],
                "last_question": "",
                "last_relations": [],
                "clarification": None,
                "turn_count": 0,
                "updated_at": "",
            }
            if len(self._turns) > self.max_sessions:
                oldest, _ = self._turns.popitem(last=False)
                self._slots.pop(oldest, None)
        self._turns.move_to_end(session_id)

    def add(self, session_id: str, question: str, response: dict[str, Any], *, turn_id: str | None = None, user_key: str | None = None, risk: dict[str, Any] | None = None) -> dict[str, Any]:
        """记录一轮（脱敏）；返回逐轮记录条目。失败/被阻断轮次不会覆盖槽位中的上一个有效话题。"""
        self._ensure(session_id)
        route = _route(response)
        question_clean = pii_redact(question)
        answer = pii_redact(response.get("answer", "") or "")
        formulas = list(route.get("formulas") or [])
        features = list(route.get("features") or [])
        clauses = [str(c) for c in (route.get("clauses") or [])]
        clarification = response.get("clarification")
        # 只有 L3 阻断/越界拒绝（或拒绝类边界）不更新工作记忆槽位；L2 暂停仍记录本轮，等待人工审核。
        blocked = bool((risk or {}).get("blocked")) or route.get("reason") in {"emergency", "injection", "out_of_scope"}
        turn = {
            "id": turn_id or str(uuid.uuid4()),
            "turn_no": len(self._turns[session_id]) + 1,
            "session_id": session_id,
            "user_key": user_key or "anonymous",
            "question": question_clean,
            "answer": answer,
            "answered": bool(response.get("_answered", True)),
            "formulas": formulas,
            "features": features,
            "clauses": clauses,
            "relations": list(route.get("relations") or []),
            "citations": len(response.get("citations") or []),
            "risk": (risk or {}).get("risk", "L0"),
            "action": (risk or {}).get("action", "allow"),
            "paused": bool((risk or {}).get("paused")),
            "versions": {"graph": response.get("graph_version", ""), "corpus": response.get("corpus_version", "")},
            "ts": response.get("created_at") or "",
        }
        self._turns[session_id].append(turn)
        if len(self._turns[session_id]) > self.max_turns:
            self._turns[session_id] = self._turns[session_id][-self.max_turns:]
        self.turn_log.append({k: turn[k] for k in ("id", "turn_no", "session_id", "user_key", "question", "formulas", "risk", "action", "paused", "ts")})
        if len(self.turn_log) > 2000:
            self.turn_log = self.turn_log[-2000:]

        slots = self._slots[session_id]
        slots["turn_count"] += 1
        slots["updated_at"] = turn["ts"]
        if clarification and isinstance(clarification, dict):
            slots["clarification"] = list(clarification.get("formulas") or [])
        elif not blocked:
            slots["clarification"] = None
        if not blocked:
            for value in formulas:
                if value in slots["recent_formulas"]:
                    slots["recent_formulas"].remove(value)
                slots["recent_formulas"].insert(0, value)
            slots["recent_formulas"] = slots["recent_formulas"][:8]
            for value in features:
                if value not in slots["recent_features"]:
                    slots["recent_features"].insert(0, value)
            slots["recent_features"] = slots["recent_features"][:8]
            for value in clauses:
                if value not in slots["recent_clauses"]:
                    slots["recent_clauses"].insert(0, value)
            slots["recent_clauses"] = slots["recent_clauses"][:8]
            if question_clean:
                slots["last_question"] = question_clean
            if turn["relations"]:
                slots["last_relations"] = list(turn["relations"])
        turn["slots"] = self.working_memory(session_id)
        return turn

    def working_memory(self, session_id: str | None) -> dict[str, Any]:
        if not session_id or session_id not in self._slots:
            return {"recent_formulas": [], "recent_features": [], "recent_clauses": [], "last_question": "", "last_relations": [], "clarification": None, "turn_count": 0, "updated_at": ""}
        return json.loads(json.dumps(self._slots[session_id]))

    def turns(self, session_id: str, limit: int = 0) -> list[dict[str, Any]]:
        items = list(self._turns.get(session_id, []))
        return items[-limit:] if limit else items

    def all_turns(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for sid, items in self._turns.items():
            for item in items:
                out.append({k: v for k, v in item.items() if k != "slots"})
        return out

    def last(self, session_id: str | None) -> dict[str, Any] | None:
        items = self._turns.get(session_id or "", [])
        return items[-1] if items else None

    def delete(self, session_id: str) -> None:
        self._turns.pop(session_id, None)
        self._slots.pop(session_id, None)


class LongTermMemory:
    """跨会话长期记忆：学习画像（常查方剂/证候/主题）、问题摘要与向量召回。

    默认进程内字典；传入 ``store``（PgMemoryStore）后写入数据库。写入前脱敏；按 owner 的哈希隔离。
    """

    max_items = 400

    def __init__(self, store: "PgMemoryStore | None" = None):
        self.store = store
        self._items: dict[str, list[dict[str, Any]]] = {}

    def remember(self, user_key: str, question: str, response: dict[str, Any], *, session_id: str | None = None) -> dict[str, Any] | None:
        """从一轮有效回答中提炼长期记忆：只记教学话题、实体与结论摘要，不记个人健康信息。"""
        route = _route(response)
        if route.get("match_source") == "boundary" or response.get("answer") == "无法确定":
            return None
        formulas = list(route.get("formulas") or [])
        features = list(route.get("features") or [])
        relations = list(route.get("relations") or [])
        if not (formulas or features or relations):
            return None
        question_clean = pii_redact(question)[:120]
        summary = pii_redact(str(response.get("answer", ""))).split("\n")[0][:100]
        text = f"用户问过：{question_clean}。涉及方剂[{'、'.join(formulas) or '无'}]；证候[{'、'.join(features) or '无'}]；关系[{'、'.join(relations) or '无'}]。摘录：{summary}"
        item = {
            "user_key": user_key,
            "kind": "episode",
            "text": text,
            "formulas": formulas,
            "features": features,
            "relations": relations,
            "session_id": session_id or "",
            "vector": _vector(text),
            "created_at": "",
        }
        if self.store and self.store.enabled:
            self.store.add_long_term(item)
        bucket = self._items.setdefault(user_key, [])
        bucket.append(item)
        if len(bucket) > self.max_items:
            self._items[user_key] = bucket[-self.max_items:]
        return item

    def items(self, user_key: str) -> list[dict[str, Any]]:
        if self.store and self.store.enabled:
            return self.store.long_term(user_key)
        return list(self._items.get(user_key, []))

    def recall(self, user_key: str, query: str, limit: int = 3) -> list[dict[str, Any]]:
        qv = _vector(query)
        scored = []
        for item in self.items(user_key):
            vec = item.get("vector") or _vector(item.get("text", ""))
            score = _cosine(qv, vec)
            if score > 0.05:
                scored.append({"text": item["text"], "score": round(score, 4), "formulas": item.get("formulas", []), "session_id": item.get("session_id", "")})
        scored.sort(key=lambda x: -x["score"])
        return scored[:limit]

    def profile(self, user_key: str) -> dict[str, Any]:
        items = self.items(user_key)
        formula_counts: Counter[str] = Counter()
        feature_counts: Counter[str] = Counter()
        for item in items:
            formula_counts.update(item.get("formulas", []))
            feature_counts.update(item.get("features", []))
        return {
            "user_key": user_key,
            "episodes": len(items),
            "frequent_formulas": [{"name": k, "count": v} for k, v in formula_counts.most_common(8)],
            "frequent_features": [{"name": k, "count": v} for k, v in feature_counts.most_common(6)],
            "recent": [item.get("text", "")[:160] for item in items[-5:]][::-1],
        }

    def clear(self, user_key: str) -> int:
        removed = 0
        if self.store and self.store.enabled:
            removed = self.store.clear_long_term(user_key)
        removed += len(self._items.pop(user_key, []))
        return removed


class PgMemoryStore:
    """可选的 PostgreSQL 记忆持久化（psycopg2 普通连接池；表不存在时 enabled=False）。"""

    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or os.getenv("DATABASE_URL")
        self.pool = None
        self.error = ""
        self.enabled = False
        if not self.dsn:
            return
        try:
            from psycopg2.pool import SimpleConnectionPool
            self.pool = SimpleConnectionPool(1, 4, dsn=self.dsn)
            self._ensure()
            self.enabled = True
        except Exception as exc:  # 数据库不可用时退回进程内记忆，不阻断问答
            self.pool = None
            self.error = str(exc)[:200]
            self.enabled = False

    def _ensure(self) -> None:
        if not self.pool:
            return
        conn = self.pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("""CREATE TABLE IF NOT EXISTS agent_memory_slots (
                    session_id TEXT PRIMARY KEY, user_key TEXT NOT NULL, slots JSONB NOT NULL DEFAULT '{}', updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
                cur.execute("""CREATE TABLE IF NOT EXISTS agent_turns (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, user_key TEXT NOT NULL, turn_no INT NOT NULL,
                    question TEXT NOT NULL, answer TEXT NOT NULL, formulas JSONB NOT NULL DEFAULT '[]', features JSONB NOT NULL DEFAULT '[]',
                    clauses JSONB NOT NULL DEFAULT '[]', relations JSONB NOT NULL DEFAULT '[]', citations INT NOT NULL DEFAULT 0,
                    risk TEXT NOT NULL DEFAULT 'L0', action TEXT NOT NULL DEFAULT 'allow', paused BOOLEAN NOT NULL DEFAULT false,
                    versions JSONB NOT NULL DEFAULT '{}', created_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
                cur.execute("""CREATE TABLE IF NOT EXISTS agent_long_term (
                    id BIGSERIAL PRIMARY KEY, user_key TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'episode',
                    text TEXT NOT NULL, formulas JSONB NOT NULL DEFAULT '[]', features JSONB NOT NULL DEFAULT '[]',
                    relations JSONB NOT NULL DEFAULT '[]', session_id TEXT, vector JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
                cur.execute("CREATE INDEX IF NOT EXISTS agent_turns_session_idx ON agent_turns(session_id, turn_no)")
                cur.execute("CREATE INDEX IF NOT EXISTS agent_long_term_user_idx ON agent_long_term(user_key, id)")
            conn.commit()
        finally:
            self.pool.putconn(conn)

    def _run(self, sql: str, params: tuple = (), *, fetch: str | None = None) -> Any:
        conn = self.pool.getconn()
        try:
            row = None
            with conn.cursor() as cur:
                cur.execute(sql, params)
                if fetch == "one":
                    row = cur.fetchone()
                elif fetch == "all":
                    row = cur.fetchall()
                conn.commit()
                return row
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def delete_session(self, session_id: str) -> None:
        if self.enabled:
            self._run("DELETE FROM agent_turns WHERE session_id=%s", (session_id,))
            self._run("DELETE FROM agent_memory_slots WHERE session_id=%s", (session_id,))

    def save_turn(self, turn: dict[str, Any]) -> None:
        if not self.enabled:
            return
        sid = turn["session_id"]
        self._run(
            """INSERT INTO agent_turns(id,session_id,user_key,turn_no,question,answer,formulas,features,clauses,relations,citations,risk,action,paused,versions)
               VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s,%s,%s::jsonb) ON CONFLICT (id) DO NOTHING""",
            (turn["id"], sid, turn.get("user_key", "anonymous"), turn.get("turn_no", 0), turn["question"], turn.get("answer", ""),
             json.dumps(turn.get("formulas", []), ensure_ascii=False), json.dumps(turn.get("features", []), ensure_ascii=False),
             json.dumps(turn.get("clauses", []), ensure_ascii=False), json.dumps(turn.get("relations", []), ensure_ascii=False),
             turn.get("citations", 0), turn.get("risk", "L0"), turn.get("action", "allow"), bool(turn.get("paused")),
             json.dumps(turn.get("versions", {}), ensure_ascii=False)),
        )
        if turn.get("slots") is not None:
            self._save_slots(sid, turn.get("user_key", "anonymous"), turn["slots"])

    def _save_slots(self, session_id: str, user_key: str, slots: dict[str, Any]) -> None:
        self._run(
            """INSERT INTO agent_memory_slots(session_id,user_key,slots,updated_at) VALUES(%s,%s,%s::jsonb,now())
               ON CONFLICT (session_id) DO UPDATE SET slots=EXCLUDED.slots, updated_at=now()""",
            (session_id, user_key, json.dumps(slots, ensure_ascii=False)),
        )

    def slots(self, session_id: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        row = self._run("SELECT slots FROM agent_memory_slots WHERE session_id=%s", (session_id,), fetch="one")
        return row[0] if row else None

    def turns(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        rows = self._run("SELECT id, turn_no, session_id, user_key, question, answer, formulas, features, clauses, relations, citations, risk, action, paused, versions, created_at FROM agent_turns WHERE session_id=%s ORDER BY turn_no", (session_id,), fetch="all")
        items = [self._turn(dict(zip(("id", "turn_no", "session_id", "user_key", "question", "answer", "formulas", "features", "clauses", "relations", "citations", "risk", "action", "paused", "versions", "ts"), row))) for row in rows]
        return items[-limit:] if limit and limit > 0 else items

    def recent_turns(self, limit: int = 50, user_key: str | None = None) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        if user_key:
            rows = self._run("SELECT id, turn_no, session_id, user_key, question, answer, formulas, features, clauses, relations, citations, risk, action, paused, versions, created_at FROM agent_turns WHERE user_key=%s ORDER BY created_at DESC LIMIT %s", (user_key, limit), fetch="all")
        else:
            rows = self._run("SELECT id, turn_no, session_id, user_key, question, answer, formulas, features, clauses, relations, citations, risk, action, paused, versions, created_at FROM agent_turns ORDER BY created_at DESC LIMIT %s", (limit,), fetch="all")
        return [self._turn(dict(zip(("id", "turn_no", "session_id", "user_key", "question", "answer", "formulas", "features", "clauses", "relations", "citations", "risk", "action", "paused", "versions", "ts"), row))) for row in rows]

    @staticmethod
    def _turn(d: dict[str, Any]) -> dict[str, Any]:
        return {**d, "ts": d["ts"].isoformat() if hasattr(d.get("ts"), "isoformat") else (d.get("ts") or ""), "citations": d.get("citations") or 0}

    def add_long_term(self, item: dict[str, Any]) -> None:
        if not self.enabled:
            return
        self._run(
            "INSERT INTO agent_long_term(user_key,kind,text,formulas,features,relations,session_id,vector) VALUES(%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s::jsonb)",
            (item["user_key"], item.get("kind", "episode"), item["text"], json.dumps(item.get("formulas", []), ensure_ascii=False),
             json.dumps(item.get("features", []), ensure_ascii=False), json.dumps(item.get("relations", []), ensure_ascii=False), item.get("session_id") or None,
             json.dumps(item.get("vector", []))),
        )

    def long_term(self, user_key: str) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        rows = self._run("SELECT text, formulas, features, relations, session_id, vector, created_at FROM agent_long_term WHERE user_key=%s ORDER BY id DESC LIMIT 400", (user_key,), fetch="all")
        return [{"text": r[0], "formulas": r[1] or [], "features": r[2] or [], "relations": r[3] or [], "session_id": r[4] or "", "vector": r[5] or [], "created_at": r[6].isoformat() if hasattr(r[6], "isoformat") else str(r[6])} for r in reversed(rows)]

    def clear_long_term(self, user_key: str) -> int:
        if not self.enabled:
            return 0
        row = self._run("DELETE FROM agent_long_term WHERE user_key=%s RETURNING id", (user_key,), fetch="all")
        return len(row or [])


# 兼容旧引用：PgConversations 适配器仍可用，内部表结构不变。
class PgConversations:
    """后端数据库持久化的可选适配器；默认使用本地存储。"""

    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or os.getenv("DATABASE_URL")
        self.pool = None

    def connect(self) -> bool:
        if not self.dsn:
            return False
        try:
            from psycopg2.pool import SimpleConnectionPool
            self.pool = SimpleConnectionPool(1, 4, dsn=self.dsn)
            self._ensure()
            return True
        except Exception:
            self.pool = None
            return False

    def _ensure(self) -> None:
        if not self.pool:
            return
        conn = self.pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("CREATE TABLE IF NOT EXISTS conversations (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now())")
                cur.execute("CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL, payload JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            conn.commit()
        finally:
            self.pool.putconn(conn)

    def create(self, user_id: str, title: str) -> str:
        ident = str(uuid.uuid4())
        if not self.pool:
            return ident
        conn = self.pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO conversations(id,user_id,title) VALUES(%s,%s,%s)", (ident, user_id, pii_redact(title)[:70]))
            conn.commit()
        finally:
            self.pool.putconn(conn)
        return ident

    def append(self, conversation_id: str, user_id: str, question: str, answer: dict[str, Any]) -> bool:
        if not self.pool:
            return False
        conn = self.pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM conversations WHERE id=%s AND user_id=%s", (conversation_id, user_id))
                if cur.fetchone() is None:
                    raise ValueError("会话不存在")
                cur.execute("INSERT INTO messages(id,conversation_id,role,content) VALUES(%s,%s,'user',%s)", (str(uuid.uuid4()), conversation_id, pii_redact(question)))
                cur.execute("INSERT INTO messages(id,conversation_id,role,content,payload) VALUES(%s,%s,'assistant',%s,%s::jsonb)", (str(uuid.uuid4()), conversation_id, pii_redact(answer["answer"]), json.dumps(answer, ensure_ascii=False)))
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            return False
        finally:
            self.pool.putconn(conn)


class AgentMemory:
    """把三层记忆组合成 Agent 使用的一个门面。

    - ``session``：SessionMemory（工作记忆 slots + 进程内逐轮记录）
    - ``long_term``：LongTermMemory（跨会话，按 owner 哈希隔离）
    - ``store``：可选 PgMemoryStore；启用后逐轮/槽位/长期记忆同时落库，可按会话从库恢复。
    """

    def __init__(self, store: PgMemoryStore | None = None):
        self.store = store
        self.session = SessionMemory()
        self.long_term = LongTermMemory(store=store)
        self._restored: set[str] = set()

    def _ensure_session(self, session_id: str | None) -> None:
        if not session_id or not (self.store and self.store.enabled) or session_id in self._restored:
            return
        self._restored.add(session_id)
        try:
            slots = self.store.slots(session_id)
            if slots:
                self.session._ensure(session_id)
                self.session._slots[session_id] = {**self.session._slots[session_id], **slots}
            for turn in self.store.turns(session_id):
                self.session._ensure(session_id)
                self.session._turns[session_id].append(turn)
                self.session._slots[session_id]["turn_count"] = max(self.session._slots[session_id]["turn_count"], turn.get("turn_no", 0))
        except Exception:
            pass

    def working(self, session_id: str | None) -> dict[str, Any]:
        self._ensure_session(session_id)
        return self.session.working_memory(session_id)

    def history(self, session_id: str | None, limit: int = 50) -> list[dict[str, Any]]:
        if not session_id:
            return []
        self._ensure_session(session_id)
        return self.session.turns(session_id, limit)

    def record_turn(self, session_id: str, user: str | None, question: str, response: dict[str, Any], *, risk: dict[str, Any] | None = None) -> dict[str, Any]:
        self._ensure_session(session_id)
        user_key = _hash_user(user)
        turn = self.session.add(session_id, question, response, user_key=user_key, risk=risk)
        if self.store and self.store.enabled:
            try:
                self.store.save_turn(turn)
            except Exception:
                pass
        # 只有正常回答（非 L3 阻断/非待审核草稿）才进入长期记忆，避免把被拒或未审内容记成知识。
        if not (risk or {}).get("blocked") and not (risk or {}).get("paused"):
            self.long_term.remember(user_key, question, response, session_id=session_id)
        return turn

    def recall(self, user: str | None, query: str, limit: int = 3) -> list[dict[str, Any]]:
        return self.long_term.recall(_hash_user(user), query, limit)

    def profile(self, user: str | None) -> dict[str, Any]:
        return self.long_term.profile(_hash_user(user))

    def recent_turns(self, limit: int = 30, user: str | None = None) -> list[dict[str, Any]]:
        user_key = _hash_user(user) if user else None
        if self.store and self.store.enabled:
            try:
                return self.store.recent_turns(limit, user_key)
            except Exception:
                pass
        rows = [t for t in self.session.all_turns() if not user_key or t.get("user_key") == user_key]
        return list(reversed(rows[-limit:]))

    def delete_session(self, session_id: str | None) -> None:
        if not session_id:
            return
        self.session.delete(session_id)
        self._restored.discard(session_id)
        if self.store and self.store.enabled:
            try:
                self.store.delete_session(session_id)
            except Exception:
                pass

    def forget_long_term(self, user: str) -> int:
        return self.long_term.clear(_hash_user(user))
