"""知识治理：候选 → 审核 → 生效（知识记录与本体版本）。

规则（硬规则，带理由）：
1. 知识候选项新建时为 pending，不能自动生效；审核动作只有 approve / reject / edit。
2. 审核人不得与提案人相同（SAFE-PROPOSAL-REVIEW）：避免自提自审。
3. 本体版本流转严格按 draft → in_review → effective → deprecated；只有 in_review 可由非提案人
   评审通过后生效，且新的 effective 版本会弃用旧的 effective 版本。
4. 任何发布（发布候选项或生效本体版本）都必须先批准去重、类型校验（RELATION_SPEC）与安全规则检查。
5. 审核链不可绕过：发布已批准记录需显式调用 activate；仅批准不生效的知识记录不会被 Agent 检索使用。

实现参考 OffshoreWindOnMAgent 的 windom/services/ontology_gov.py 与 knowledge_eng.py（只读）。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ontology import RELATION_SPEC, OntologyViolation, check_relation, safety_violations

ROOT = Path(__file__).resolve().parent.parent

STATUS_LABELS = {
    "pending": "待审核",
    "approved": "已批准（未生效）",
    "rejected": "已驳回",
    "effective": "已生效",
    "in_review": "评审中",
    "draft": "草稿",
    "deprecated": "已弃用",
}

ALLOWED_RELATION_MODES = {"approve", "reject", "edit"}
QUEUE_LABELS = {
    "pending_review": "高风险暂停·待人工审核",
    "approved": "已批准·待发布生效",
    "rejected": "人工驳回·保持暂停边界提示",
    "published": "人工审核通过·已发布",
}
ALLOWED_ONTOLOGY_MODE = {"approve", "reject", "edit"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(value: Any, limit: int = 500) -> str:
    return str(value or "").strip()[:limit]


def validate_candidate_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """规范化知识候选 payload 并做结构校验；返回 (规范化 payload, 错误列表)。"""
    kind = _clean(payload.get("kind") or "relation", 30)
    errors: list[str] = []
    out: dict[str, Any] = {"kind": kind}
    if kind == "relation":
        out.update({
            "src_label": _clean(payload.get("src_label"), 80),
            "rel": _clean(payload.get("rel"), 40),
            "dst_label": _clean(payload.get("dst_label"), 80),
            "src_type": _clean(payload.get("src_type"), 30),
            "dst_type": _clean(payload.get("dst_type"), 30),
            "note": _clean(payload.get("note"), 500),
            "source": _clean(payload.get("source"), 200),
        })
        if not (out["src_label"] and out["src_type"] and out["rel"] and out["dst_label"] and out["dst_type"]):
            errors.append("关系候选必须填写起点、关系、终点及起点/终点类型")
        if not out["source"]:
            errors.append("关系候选必须提供原文/典籍来源定位（source），无来源不可入库")
        if out["rel"] and out["rel"] not in RELATION_SPEC:
            errors.append(f"关系 {out['rel']} 不在本体 RELATION_SPEC 中")
        if not errors:
            msg = check_relation(out["src_type"], out["rel"], out["dst_type"])
            if msg:
                errors.append(msg)
    elif kind == "ontology":
        changes = payload.get("changes")
        if isinstance(changes, str):
            changes = [line.strip() for line in changes.splitlines() if line.strip()]
        if not isinstance(changes, list) or not changes:
            errors.append("本体变更候选必须列出至少一条拟变更项（changes）")
            changes = []
        out["changes"] = [_clean(x, 300) for x in changes][:30]
        out["note"] = _clean(payload.get("note"), 500)
        out["base_version"] = _clean(payload.get("base_version"), 60)
    else:
        errors.append("未知候选类型，仅支持 relation（知识记录）或 ontology（本体版本）")
    return out, errors


def _row_candidate(row: tuple) -> dict[str, Any]:
    keys = ("id", "kind", "title", "payload", "status", "proposer", "reviewer", "review_decision", "review_comment", "created_at", "reviewed_at", "activated_at")
    item = dict(zip(keys, row))
    item["payload"] = item.get("payload") or {}
    for key in ("created_at", "reviewed_at", "activated_at"):
        value = item.get(key)
        item[key] = value.isoformat() if hasattr(value, "isoformat") else value
    item["status_label"] = STATUS_LABELS.get(item["status"], item["status"])
    item["can_review"] = False  # 由调用方按当前审核人计算
    item["reasons"] = _candidate_reasons(item, "approve" if item["status"] == "pending" else item["status"])
    return item


def _candidate_reasons(item: dict[str, Any], target: str) -> list[str]:
    """给页面/审核人看的理由：为什么可/不可进入某状态（硬规则说明）。"""
    if target == "approve":
        return [
            "候选先进入 pending，不能直接生效；须由非提案人审核（SAFE-PROPOSAL-REVIEW）。",
            "本规则防止提案人自审自批导致未经校勘的知识进入图谱或长期记忆。",
            "批准后仍为“已批准（未生效）”，必须显式执行生效（activate）才会被 Agent 使用。",
        ]
    if target == "reject":
        return ["驳回需填写驳回理由，记录留痕且不生效；被驳回候选不会进入 Agent 检索。" ]
    if target == "activate":
        return ["只有已批准且审核人≠提案人的候选才能生效（SAFE-ACTIVATE）；生效前再次校验关系类型与重复。" ]
    return []


class KnowledgeReview:
    """候选 → 审核 → 生效的工作流；支持进程内字典或 PostgreSQL 存储。"""

    def __init__(self, *, database_url: str | None = None, store_in_db: bool = False, memory: Any | None = None):
        self.items: dict[str, dict[str, Any]] = {}
        self.versions: dict[str, dict[str, Any]] = {}
        self.pool = None
        self.store_in_db = False
        self.error = ""
        if store_in_db:
            dsn = database_url or os.getenv("DATABASE_URL")
            if dsn:
                try:
                    from psycopg2.pool import SimpleConnectionPool
                    self.pool = SimpleConnectionPool(1, 4, dsn=dsn)
                    self._ensure()
                    self.store_in_db = True
                except Exception as exc:
                    self.pool = None
                    self.error = str(exc)[:200]
                    self.store_in_db = False
        self.memory = memory

    def _ensure(self) -> None:
        if not self.pool:
            return
        conn = self.pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("""CREATE TABLE IF NOT EXISTS review_queue (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, question TEXT NOT NULL, proposed TEXT NOT NULL,
                    reasons JSONB NOT NULL DEFAULT '[]', violations JSONB NOT NULL DEFAULT '[]', risk TEXT NOT NULL DEFAULT 'L2',
                    risk_name TEXT NOT NULL DEFAULT '高风险·暂停', session_id TEXT, message_id TEXT, turnaround_id TEXT,
                    citations JSONB NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending_review', proposer TEXT NOT NULL,
                    reviewer TEXT, decision TEXT, comment TEXT, published_text TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), reviewed_at TIMESTAMPTZ, activated_at TIMESTAMPTZ, effective_at TIMESTAMPTZ)""")
                cur.execute("CREATE INDEX IF NOT EXISTS review_queue_turnaround_idx ON review_queue(status, created_at DESC)")
                cur.execute("""CREATE TABLE IF NOT EXISTS knowledge_candidates (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, payload JSONB NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending', proposer TEXT NOT NULL,
                    reviewer TEXT, review_decision TEXT, review_comment TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), reviewed_at TIMESTAMPTZ, activated_at TIMESTAMPTZ)""")
                cur.execute("""CREATE TABLE IF NOT EXISTS ontology_versions (
                    id TEXT PRIMARY KEY, version TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
                    changes JSONB NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'draft',
                    proposer TEXT NOT NULL, reviewer TEXT, review_decision TEXT, review_comment TEXT,
                    base_version TEXT, snapshot_hash TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    reviewed_at TIMESTAMPTZ, effective_at TIMESTAMPTZ, deprecated_at TIMESTAMPTZ)""")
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

    # ------------------------------------------------------------------ 知识记录候选
    def propose(self, *, proposer: str, title: str, payload: dict[str, Any]) -> dict[str, Any]:
        proposer = _clean(proposer, 80)
        if not proposer:
            raise ValueError("提案人（proposer）不能为空")
        clean_payload, errors = validate_candidate_payload(payload or {})
        if errors:
            raise OntologyViolation("；".join(errors))
        violations = safety_violations(proposed_relation=clean_payload if clean_payload["kind"] == "relation" else None, stage="proposal")
        if violations:
            raise OntologyViolation(violations[0]["message"])
        if not _clean(title, 120):
            if clean_payload["kind"] == "relation":
                title = f"{clean_payload['src_label']} {clean_payload['rel']} {clean_payload['dst_label']}"
            else:
                title = f"本体评审：{clean_payload['changes'][0][:60]}"
        # 同一提案内容的重复待审记录合并（返回已有记录）
        duplicate = next((item for item in self.list_candidates() if item["status"] == "pending" and item["kind"] == clean_payload["kind"] and item["payload"] == clean_payload), None)
        if duplicate:
            return duplicate
        ident = str(uuid.uuid4())
        now = _now()
        title = _clean(title, 120)
        if self.store_in_db:
            self._run(
                "INSERT INTO knowledge_candidates(id,kind,title,payload,status,proposer,created_at) VALUES(%s,%s,%s,%s::jsonb,'pending',%s,%s)",
                (ident, clean_payload["kind"], title, json.dumps(clean_payload, ensure_ascii=False), proposer, now),
            )
        else:
            self.items[ident] = {"id": ident, "kind": clean_payload["kind"], "title": title, "payload": clean_payload, "status": "pending", "proposer": proposer, "reviewer": None, "review_decision": None, "review_comment": None, "created_at": now, "reviewed_at": None, "activated_at": None}
        return self.get_candidate(ident)

    def list_candidates(self, status: str | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if self.store_in_db:
            if status and status != "all":
                raw = self._run("SELECT id,kind,title,payload,status,proposer,reviewer,review_decision,review_comment,created_at,reviewed_at,activated_at FROM knowledge_candidates WHERE status=%s ORDER BY created_at DESC", (status,), fetch="all")
            else:
                raw = self._run("SELECT id,kind,title,payload,status,proposer,reviewer,review_decision,review_comment,created_at,reviewed_at,activated_at FROM knowledge_candidates ORDER BY created_at DESC", fetch="all")
            rows = [_row_candidate(r) for r in raw]
        else:
            rows = [self._public(dict(v)) for v in sorted(self.items.values(), key=lambda x: x.get("created_at", ""), reverse=True) if not status or status == "all" or v["status"] == status]
        return rows

    def get_candidate(self, cand_id: str) -> dict[str, Any]:
        if self.store_in_db:
            raw = self._run("SELECT id,kind,title,payload,status,proposer,reviewer,review_decision,review_comment,created_at,reviewed_at,activated_at FROM knowledge_candidates WHERE id=%s", (cand_id,), fetch="one")
            if not raw:
                raise KeyError("候选不存在")
            return _row_candidate(raw)
        if cand_id not in self.items:
            raise KeyError("候选不存在")
        return self._public(dict(self.items[cand_id]))

    @staticmethod
    def _public(item: dict[str, Any]) -> dict[str, Any]:
        status = item.get("status", "")
        item["status_label"] = STATUS_LABELS.get(status, status)
        item["reasons"] = _candidate_reasons(item, "approve" if status == "pending" else status)
        return item

    def review_candidate(self, cand_id: str, *, reviewer: str, decision: str, comment: str = "") -> dict[str, Any]:
        """审核候选项：只允许 pending 上的 approve / reject；评审人不能是提案人。"""
        reviewer = _clean(reviewer, 80)
        decision = _clean(decision, 20)
        if not reviewer:
            raise ValueError("审核人（reviewer）不能为空")
        if decision not in {"approve", "reject"}:
            raise ValueError("审核决定只能是 approve 或 reject")
        item = self.get_candidate(cand_id)
        if reviewer == item["proposer"]:
            raise PermissionError("硬规则 SAFE-PROPOSAL-REVIEW：评审人不能是提案人")
        if item["status"] != "pending":
            raise ValueError(f"候选当前状态为 {item['status']}，不能再次审核")
        target = "approved" if decision == "approve" else "rejected"
        now = _now()
        comment = _clean(comment, 500)
        if decision == "approve" and not item["payload"].get("source") and item["kind"] == "relation":
            raise OntologyViolation("知识候选缺少来源定位，不能批准")
        if self.store_in_db:
            self._run("UPDATE knowledge_candidates SET status=%s, reviewer=%s, review_decision=%s, review_comment=%s, reviewed_at=%s WHERE id=%s AND status='pending'", (target, reviewer, decision, comment, now, cand_id))
        else:
            self.items[cand_id].update({"status": target, "reviewer": reviewer, "review_decision": decision, "review_comment": comment, "reviewed_at": now})
        return self.get_candidate(cand_id)

    def activate(self, cand_id: str, *, actor: str | None = None) -> dict[str, Any]:
        """审核通过的知识记录显式生效：再次确认已批准、审核人≠提案人、类型合法。"""
        item = self.get_candidate(cand_id)
        if item["status"] != "approved":
            raise ValueError("硬规则 SAFE-ACTIVATE：只有已批准（approved）的候选才能生效，待审核/已驳回记录不能生效")
        if not item.get("reviewer") or item["reviewer"] == item["proposer"]:
            raise PermissionError("硬规则 SAFE-PROPOSAL-REVIEW：缺独立审核人，不能生效")
        if item["kind"] != "relation":
            raise ValueError("本体候选请通过本体版本发布（/ontology-versions/:version/publish）生效")
        violations = safety_violations(proposed_relation=item["payload"], stage="proposal")
        if violations:
            raise OntologyViolation(violations[0]["message"])
        now = _now()
        if self.store_in_db:
            self._run("UPDATE knowledge_candidates SET status='effective', activated_at=%s WHERE id=%s AND status='approved'", (now, cand_id))
        else:
            self.items[cand_id].update({"status": "effective", "activated_at": now})
        return self.get_candidate(cand_id)

    def effective_knowledge(self) -> list[dict[str, Any]]:
        """已生效的知识记录；Agent 的附加上下文只读取这里（已批准且已生效）。"""
        return self.list_candidates("effective")

    # ------------------------------------------------------------------ 本体版本评审
    def _public_version(self, v: dict[str, Any]) -> dict[str, Any]:
        v["status_label"] = STATUS_LABELS.get(v.get("status", ""), v.get("status", ""))
        return v

    def submit_version(self, version: str) -> dict[str, Any]:
        """draft -> in_review：提案人提交评审后，等待其他评审人批准或驳回。"""
        v = self.get_version(version)
        if v["status"] != "draft":
            raise ValueError(f"本体版本当前状态为 {v['status']}，只有 draft 才能提交评审")
        now = _now()
        if self.store_in_db:
            self._run("UPDATE ontology_versions SET status='in_review' WHERE version=%s AND status='draft'", (version,))
        else:
            self.versions[version]["status"] = "in_review"
        return self.get_version(version)

    def propose_version(self, *, proposer: str, title: str, changes: list[str] | str, base_version: str = "", note: str = "") -> dict[str, Any]:
        proposer = _clean(proposer, 80)
        if not proposer:
            raise ValueError("提案人（proposer）不能为空")
        if isinstance(changes, str):
            changes = [line.strip() for line in changes.splitlines() if line.strip()]
        if not changes:
            raise ValueError("本体版本评审必须列出拟变更项（changes）")
        if self.store_in_db:
            # 版本号按时间戳+随机后缀生成，避免重复标题冲突。
            version = "v" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
            ident = str(uuid.uuid4())
            now = _now()
            self._run(
                "INSERT INTO ontology_versions(id,version,title,changes,status,proposer,base_version,created_at) VALUES(%s,%s,%s,%s::jsonb,'draft',%s,%s,%s)",
                (ident, version, _clean(title, 120) or "本体版本评审", json.dumps(changes, ensure_ascii=False), proposer, _clean(base_version, 60), now),
            )
            return self.get_version(version)
        version = "v" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
        self.versions[version] = {"version": version, "title": _clean(title, 120) or "本体版本评审", "changes": list(changes)[:30], "status": "draft", "proposer": proposer, "reviewer": None, "review_decision": None, "review_comment": None, "base_version": _clean(base_version, 60), "note": _clean(note, 500), "snapshot_hash": None, "created_at": _now(), "reviewed_at": None, "effective_at": None, "deprecated_at": None}
        return dict(self.versions[version])

    def get_version(self, version: str) -> dict[str, Any]:
        if self.store_in_db:
            raw = self._run("SELECT version,title,changes,status,proposer,reviewer,review_decision,review_comment,base_version,created_at,reviewed_at,effective_at,deprecated_at,snapshot_hash FROM ontology_versions WHERE version=%s", (version,), fetch="one")
            if not raw:
                raise KeyError("本体版本不存在")
            keys = ("version", "title", "changes", "status", "proposer", "reviewer", "review_decision", "review_comment", "base_version", "created_at", "reviewed_at", "effective_at", "deprecated_at", "snapshot_hash")
            v = dict(zip(keys, raw))
            for key in ("created_at", "reviewed_at", "effective_at", "deprecated_at"):
                v[key] = v[key].isoformat() if hasattr(v.get(key), "isoformat") else v.get(key)
            return self._public_version(v)
        if version not in self.versions:
            raise KeyError("本体版本不存在")
        return self._public_version(dict(self.versions[version]))

    def list_versions(self) -> list[dict[str, Any]]:
        if self.store_in_db:
            raw = self._run("SELECT version,title,changes,status,proposer,reviewer,review_decision,review_comment,base_version,created_at,reviewed_at,effective_at,deprecated_at,snapshot_hash FROM ontology_versions ORDER BY created_at DESC", fetch="all")
            keys = ("version", "title", "changes", "status", "proposer", "reviewer", "review_decision", "review_comment", "base_version", "created_at", "reviewed_at", "effective_at", "deprecated_at", "snapshot_hash")
            out = []
            for r in raw:
                v = dict(zip(keys, r))
                for key in ("created_at", "reviewed_at", "effective_at", "deprecated_at"):
                    v[key] = v[key].isoformat() if hasattr(v.get(key), "isoformat") else v.get(key)
                out.append(self._public_version(v))
            return out
        return [self._public_version(dict(v)) for v in sorted(self.versions.values(), key=lambda x: x.get("created_at", ""), reverse=True)]

    def review_version(self, version: str, *, reviewer: str, decision: str, comment: str = "") -> dict[str, Any]:
        reviewer = _clean(reviewer, 80)
        if not reviewer:
            raise ValueError("评审人（reviewer）不能为空")
        if decision not in {"approve", "reject"}:
            raise ValueError("本体版本评审决定只能是 approve 或 reject")
        v = self.get_version(version)
        if reviewer == v["proposer"]:
            raise PermissionError("硬规则 SAFE-PROPOSAL-REVIEW：本体版本评审人不能是提案人")
        if v["status"] != "in_review":
            raise ValueError(f"本体版本当前状态为 {v['status']}，只有 in_review 才能评审（先提交评审）")
        target = "effective" if decision == "approve" else "draft"
        now = _now()
        if self.store_in_db:
            if decision == "approve":
                self._run("UPDATE ontology_versions SET status='deprecated', deprecated_at=%s WHERE status='effective' AND version<>%s", (now, version))
                self._run("UPDATE ontology_versions SET status='effective', reviewer=%s, review_decision=%s, review_comment=%s, reviewed_at=%s, effective_at=%s WHERE version=%s AND status='in_review'", (reviewer, decision, _clean(comment, 500), now, now, version))
            else:
                self._run("UPDATE ontology_versions SET status='draft', reviewer=%s, review_decision=%s, review_comment=%s, reviewed_at=%s WHERE version=%s AND status='in_review'", (reviewer, decision, _clean(comment, 500), now, version))
        else:
            if decision == "approve":
                for other in self.versions.values():
                    if other["status"] == "effective" and other["version"] != version:
                        other.update({"status": "deprecated", "deprecated_at": now})
                self.versions[version].update({"status": "effective", "reviewer": reviewer, "review_decision": decision, "review_comment": _clean(comment, 500), "reviewed_at": now, "effective_at": now})
            else:
                self.versions[version].update({"status": "draft", "reviewer": reviewer, "review_decision": decision, "review_comment": _clean(comment, 500), "reviewed_at": now})
        return self.get_version(version)

    def publish_version(self, version: str) -> dict[str, Any]:
        """生效版本发布（审批流程的外显步骤）：已 effective 才能发布，版本快照写入 TTL 真相源的当前内容摘要。"""
        v = self.get_version(version)
        if v["status"] != "effective":
            raise ValueError("只有已评审通过的本体版本才能发布生效")
        digest = _ontology_digest()
        if self.store_in_db:
            self._run("UPDATE ontology_versions SET snapshot_hash=%s WHERE version=%s", (digest, version))
        else:
            self.versions[version]["snapshot_hash"] = digest
        return self.get_version(version)


    # ------------------------------------------------------------------ 高风险问答暂停队列
    def _row_queue(self, row: tuple) -> dict[str, Any]:
        keys = ("id", "title", "question", "proposed", "reasons", "violations", "risk", "risk_name", "session_id", "message_id", "turnaround_id", "citations", "status", "proposer", "reviewer", "decision", "comment", "published_text", "created_at", "reviewed_at", "activated_at", "effective_at")
        item = dict(zip(keys, row))
        for key in ("created_at", "reviewed_at", "activated_at", "effective_at"):
            value = item.get(key)
            item[key] = value.isoformat() if hasattr(value, "isoformat") else value
        item["reasons"] = item.get("reasons") or []
        item["violations"] = item.get("violations") or []
        item["citations"] = item.get("citations") or []
        item["status_label"] = QUEUE_LABELS.get(item["status"], item["status"])
        item["reasons_text"] = "；".join(str(x) for x in item["reasons"])
        return item

    def add_queue_item(self, question: str, response: dict[str, Any], *, owner: str | None = None, message_id: str | None = None, turnaround_id: str | None = None) -> dict[str, Any] | None:
        """把高风险暂停的问答写入暂停队列（pending_review），等待独立审核人通过/驳回/修改。"""
        if not self.store_in_db:
            return None
        ident = turnaround_id or str(uuid.uuid4())
        existing = self._run("SELECT id FROM review_queue WHERE id=%s", (ident,), fetch="one")
        if existing:
            return None
        now = _now()
        reasons = list(response.get("guardrail_reasons") or [])
        violations = (response.get("safety") or {}).get("violations") or []
        citations = response.get("citations") or []
        question_clean = _clean(question, 500)
        proposed = _clean(response.get("answer", ""), 1500)
        risk = str(response.get("risk") or "L2")
        risk_name = str((response.get("safety") or {}).get("risk_name") or "高风险·暂停")
        title = f"问答风险暂停：{question_clean[:30]}"
        self._run(
            """INSERT INTO review_queue(id,title,question,proposed,reasons,violations,risk,risk_name,session_id,citations,status,proposer,created_at)
               VALUES(%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s::jsonb,'pending_review','风险评估器',%s) ON CONFLICT (id) DO NOTHING""",
            (ident, title, question_clean, proposed, json.dumps(reasons, ensure_ascii=False), json.dumps(violations, ensure_ascii=False), risk, risk_name, response.get("session_id"), json.dumps(citations, ensure_ascii=False), now),
        )
        return self.get_queue_item(ident)

    def bind_queue_item(self, item_id: str, *, message_id: str | None = None, session_id: str | None = None) -> dict[str, Any]:
        """关联会话消息，便于人工审核通过后替换原会话里的暂定回答。"""
        if not self.store_in_db:
            raise KeyError("暂停审核记录不存在")
        item = self.get_queue_item(item_id)
        if message_id:
            self._run("UPDATE review_queue SET message_id=%s WHERE id=%s", (_clean(message_id, 100), item_id))
        if session_id:
            self._run("UPDATE review_queue SET session_id=%s WHERE id=%s", (_clean(session_id, 100), item_id))
        return self.get_queue_item(item["id"])

    def get_queue_item(self, item_id: str) -> dict[str, Any]:
        if not self.store_in_db:
            raise KeyError("暂停审核记录不存在")
        raw = self._run(
            "SELECT id,title,question,proposed,reasons,violations,risk,risk_name,session_id,message_id,turnaround_id,citations,status,proposer,reviewer,decision,comment,published_text,created_at,reviewed_at,activated_at,effective_at FROM review_queue WHERE id=%s",
            (item_id,), fetch="one")
        if not raw:
            raise KeyError("暂停审核记录不存在")
        return self._row_queue(raw)

    def list_queue(self, action: str = "all") -> list[dict[str, Any]]:
        if not self.store_in_db:
            return []
        if action and action != "all":
            raw = self._run("SELECT id,title,question,proposed,reasons,violations,risk,risk_name,session_id,message_id,turnaround_id,citations,status,proposer,reviewer,decision,comment,published_text,created_at,reviewed_at,activated_at,effective_at FROM review_queue WHERE status=%s ORDER BY created_at DESC LIMIT 100", (action,), fetch="all")
        else:
            raw = self._run("SELECT id,title,question,proposed,reasons,violations,risk,risk_name,session_id,message_id,turnaround_id,citations,status,proposer,reviewer,decision,comment,published_text,created_at,reviewed_at,activated_at,effective_at FROM review_queue ORDER BY created_at DESC LIMIT 100", fetch="all")
        return [self._row_queue(r) for r in raw]

    def act_on_queue_item(self, item_id: str, *, reviewer: str, action: str, comment: str = "", publish_text: str = "", citations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """人工审核暂停问答：身份不能是“风险评估器”（硬规则 SAFE-PROPOSAL-REVIEW）；approve 可附带人工修改稿
        并再次经过输出护栏（硬规则 SAFE-ABS-ASSERTION / SAFE-MODERN-DOSE-OUT / SAFE-ADVICE-OUT / SAFE-INTERNAL）；
        通过后仍需显式调用 activate_queue_item 才会发布替换原回答。"""
        reviewer = _clean(reviewer, 80)
        if not reviewer:
            raise ValueError("审核人（reviewer）不能为空")
        if action not in {"approve", "reject"}:
            raise ValueError("审核动作只能是 approve 或 reject")
        item = self.get_queue_item(item_id)
        if reviewer == item["proposer"]:
            raise PermissionError("硬规则 SAFE-PROPOSAL-REVIEW：暂停由风险评估器发起，必须由人工审核人处理")
        if item["status"] != "pending_review":
            raise ValueError(f"该暂停记录当前状态为 {item['status_label']}，不能重复审核")
        comment = _clean(comment, 500)
        if action == "reject" and not comment:
            raise ValueError("驳回需填写理由，便于追溯")
        now = _now()
        if action == "reject":
            self._run("UPDATE review_queue SET status='rejected', reviewer=%s, decision='reject', comment=%s, reviewed_at=%s WHERE id=%s AND status='pending_review'", (reviewer, comment, now, item_id))
            return self.get_queue_item(item_id)
        replacement = _clean(publish_text, 1500)
        published = item["proposed"]
        if replacement and replacement != item["proposed"]:
            from ontology import safety_violations
            flags = [v for v in safety_violations(replacement, stage="output") if v["rule"] in {"SAFE-ABS-ASSERTION", "SAFE-MODERN-DOSE-OUT", "SAFE-ADVICE-OUT", "SAFE-INTERNAL"}]
            if flags:
                raise OntologyViolation(f"修改后的回答未通过输出护栏（{flags[0]['rule']}）：{flags[0]['reason']}")
            published = replacement
        self._run("UPDATE review_queue SET status='approved', reviewer=%s, decision='approve', comment=%s, published_text=%s, reviewed_at=%s WHERE id=%s AND status='pending_review'", (reviewer, comment, published, now, item_id))
        return self.get_queue_item(item_id)

    def activate_queue_item(self, item_id: str, *, actor: str | None = None) -> dict[str, Any]:
        """人工审核通过后的显式发布：仅 approved 且有独立审核人才能发布生效。"""
        item = self.get_queue_item(item_id)
        if item["status"] != "approved":
            raise ValueError("硬规则 SAFE-ACTIVATE：只有人工审核通过（approved）的暂停记录才能发布生效")
        if not item.get("reviewer") or item["reviewer"] == item["proposer"]:
            raise PermissionError("硬规则 SAFE-PROPOSAL-REVIEW：缺独立审核人，不能发布")
        now = _now()
        self._run("UPDATE review_queue SET status='published', effective_at=%s WHERE id=%s AND status='approved'", (now, item_id))
        return self.get_queue_item(item_id)


def _ontology_digest() -> str:
    import hashlib
    base = ROOT / "ontology"
    h = hashlib.sha256()
    for name in ("ontology.ttl", "data.ttl", "shapes.ttl"):
        p = base / name
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def empty_review() -> KnowledgeReview:
    return KnowledgeReview()
