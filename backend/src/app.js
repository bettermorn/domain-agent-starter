import express from "express";
import crypto from "node:crypto";
import { Pool } from "pg";

const SESSION_HEADER = "x-session-id";

function publicMessage(row) {
  return { id: row.id, role: row.role, content: row.content, payload: row.payload ?? null, createdAt: row.created_at };
}

function clampText(value, max = 500) {
  if (typeof value !== "string") return "";
  return value.trim().slice(0, max);
}

function publicReviewRow(row) {
  if (!row) return null;
  const payload = row.payload ?? {};
  const status = row.status;
  return {
    id: row.id,
    title: row.title,
    question: payload.question ?? "",
    reasons: payload.reasons ?? [],
    violations: payload.violations ?? [],
    risk: payload.risk ?? "L2",
    riskName: payload.risk_name ?? "高风险·暂停",
    sessionId: payload.sessionId ?? null,
    conversationId: payload.conversationId ?? null,
    userIdHash: payload.userKey ?? null,
    messageId: payload.messageId ?? null,
    proposer: row.proposer,
    reviewer: row.reviewer ?? null,
    decision: row.decision ?? null,
    comment: row.comment ?? null,
    status,
    statusLabel: row.status_label,
    createdAt: row.created_at,
    reviewedAt: row.reviewed_at,
    effectiveAt: row.effective_at,
    proposed: payload.proposed ?? "",
    note: "高风险规则硬暂停：须独立审核人查看命中理由后通过、驳回或修改，发布结果才会替换原会话中的暂定边界提示；L3 阻断不进入审核。",
  };
}

function sendAgentError(res, error, fallback = "审核服务暂不可用") {
  if (error?.agentDetail) return res.status(error.agentStatus || 502).json({ detail: error.agentDetail });
  return res.status(502).json({ detail: fallback });
}

export function createApp({ databaseUrl, agentUrl, internalKey, fetchImpl = fetch } = {}) {
  const app = express();
  const agent = (agentUrl || process.env.AGENT_URL || "http://127.0.0.1:8001").replace(/\/$/, "");
  const pool = databaseUrl === null ? null : new Pool({ connectionString: databaseUrl || process.env.DATABASE_URL, max: 4 });
  const ready = pool ? pool.query(`CREATE TABLE IF NOT EXISTS conversations (
      id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE TABLE IF NOT EXISTS messages (
      id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
      role TEXT NOT NULL, content TEXT NOT NULL, payload JSONB,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE TABLE IF NOT EXISTS review_items (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, payload JSONB NOT NULL DEFAULT '{}',
      status TEXT NOT NULL DEFAULT 'pending_review', proposer TEXT NOT NULL,
      reviewer TEXT, decision TEXT, comment TEXT,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now(), reviewed_at TIMESTAMPTZ, effective_at TIMESTAMPTZ,
      conversation_id TEXT, message_id TEXT
    );
    CREATE INDEX IF NOT EXISTS review_items_status_idx ON review_items(status, created_at DESC);`).catch((error) => { app.locals.databaseError = error.message; return null; }) : Promise.resolve(null);

  app.locals.ready = ready;
  app.locals.pool = pool;
  app.use(express.json({ limit: "64kb" }));

  const internalKeyHeader = () => internalKey || process.env.AGENT_INTERNAL_KEY || "";
  const agentJson = async (path, options = {}) => {
    const response = await fetchImpl(`${agent}${path}`, {
      ...options,
      headers: { "Content-Type": "application/json", "X-Internal-Key": internalKeyHeader(), ...(options.headers || {}) },
    });
    let body = null;
    try { body = await response.json(); } catch { /* no body */ }
    if (!response.ok) {
      const detail = body?.detail || `Agent 提供服务失败（${response.status}）`;
      const error = new Error(detail);
      error.agentDetail = detail;
      error.agentStatus = response.status;
      throw error;
    }
    return body;
  };
  const syncPublishedMessage = async (item) => {
    if (!pool || !item) return;
    await ready;
    if (!item.message_id) return;
    const msg = await pool.query("SELECT content, payload FROM messages WHERE id=$1", [item.message_id]).catch(() => null);
    if (!msg || !msg.rowCount) return;
    const payload = { ...(msg.rows[0].payload || {}) };
    if (item.status === "published") {
      const text = item.published_text || item.proposed || msg.rows[0].content;
      payload.reviewDecision = { status: "published", reviewer: item.reviewer, comment: item.comment || "人工审核通过", reviewedAt: item.effective_at || item.reviewed_at, publishedText: text, reason: "人工审核通过：已发布审核后回答" };
      await pool.query("UPDATE messages SET content=$1, payload=$2::jsonb WHERE id=$3", [text, JSON.stringify(payload), item.message_id]);
    } else if (item.status === "rejected") {
      payload.reviewDecision = { status: "rejected", reviewer: item.reviewer, comment: item.comment || "", reviewedAt: item.reviewed_at, reason: "人工审核驳回：维持高风险暂停提示，不发布回答" };
      await pool.query("UPDATE messages SET payload=$1::jsonb WHERE id=$2", [JSON.stringify(payload), item.message_id]);
    }
  };
  const dbRequired = async (res) => {
    if (!pool) { res.status(503).json({ detail: "未配置数据库" }); return false; }
    await ready;
    if (app.locals.databaseError) { res.status(503).json({ detail: "数据库尚未就绪" }); return false; }
    return true;
  };

  app.get("/api/health", async (_req, res) => {
    let db = pool ? "unavailable" : "disabled";
    try {
      if (pool) {
        await ready;
        await pool.query("SELECT 1");
        db = app.locals.databaseError ? "unavailable" : "connected";
      }
    } catch (error) {
      db = "unavailable";
      app.locals.databaseError = error.message;
    }
    res.json({ ok: true, database: db, agent });
  });

  app.get("/api/agent/health", async (_req, res) => {
    try {
      const response = await fetchImpl(`${agent}/healthz`);
      res.status(response.status).json(await response.json());
    } catch {
      res.status(502).json({ ok: false, detail: "Python Agent 服务不可用" });
    }
  });

  app.get("/api/guardrails/catalog", async (_req, res) => {
    try {
      res.json(await agentJson("/guardrails/catalog"));
    } catch {
      res.status(502).json({ detail: "护栏规则目录暂不可用" });
    }
  });

  app.post("/api/guardrails/check", async (req, res) => {
    try {
      const body = { stage: clampText(req.body?.stage, 20) || "input", text: String(req.body?.text ?? "").slice(0, 500), citations: Array.isArray(req.body?.citations) ? req.body.citations : [] };
      res.json(await agentJson("/guardrails/check", { method: "POST", body: JSON.stringify(body) }));
    } catch (error) {
      sendAgentError(res, error, "护栏检查暂不可用");
    }
  });

  app.post("/api/conversations", async (req, res) => {
    if (!(await dbRequired(res))) return;
    const owner = clampText(req.get(SESSION_HEADER), 100) || crypto.randomUUID();
    const id = crypto.randomUUID();
    const title = clampText(req.body?.title, 70) || "新会话";
    try {
      await pool.query("INSERT INTO conversations(id,user_id,title) VALUES($1,$2,$3)", [id, owner, title]);
      res.status(201).json({ id, owner, title });
    } catch {
      res.status(500).json({ detail: "创建会话失败" });
    }
  });

  app.get("/api/conversations", async (req, res) => {
    if (!pool) return res.json({ items: [] });
    await ready;
    const owner = clampText(req.get(SESSION_HEADER), 100);
    if (!owner) return res.json({ items: [] });
    try {
      const result = await pool.query("SELECT id, title, created_at FROM conversations WHERE user_id=$1 ORDER BY created_at DESC LIMIT 30", [owner]);
      res.json({ items: result.rows.map((row) => ({ id: row.id, title: row.title, createdAt: row.created_at })) });
    } catch {
      res.status(503).json({ detail: "读取会话失败" });
    }
  });

  app.get("/api/conversations/:id/messages", async (req, res) => {
    if (!pool) return res.json({ items: [] });
    await ready;
    const owner = clampText(req.get(SESSION_HEADER), 100);
    try {
      const own = await pool.query("SELECT 1 FROM conversations WHERE id=$1 AND user_id=$2", [req.params.id, owner]);
      if (!own.rowCount) return res.status(404).json({ detail: "会话不存在" });
      const result = await pool.query("SELECT id, role, content, payload, created_at FROM messages WHERE conversation_id=$1 ORDER BY created_at ASC", [req.params.id]);
      res.json({ items: result.rows.map(publicMessage) });
    } catch {
      res.status(503).json({ detail: "读取消息失败" });
    }
  });

  app.delete("/api/conversations/:id", async (req, res) => {
    if (!(await dbRequired(res))) return;
    const owner = clampText(req.get(SESSION_HEADER), 100);
    try {
      const result = await pool.query("DELETE FROM conversations WHERE id=$1 AND user_id=$2", [req.params.id, owner]);
      if (!result.rowCount) return res.status(404).json({ detail: "会话不存在" });
      await agentJson(`/memory/${encodeURIComponent(req.params.id)}`, { method: "DELETE" }).catch(() => {});
      res.status(204).end();
    } catch {
      res.status(503).json({ detail: "删除会话失败" });
    }
  });

  app.post("/api/conversations/:id/ask", async (req, res) => {
    if (!(await dbRequired(res))) return;
    const owner = clampText(req.get(SESSION_HEADER), 100);
    const question = clampText(req.body?.question);
    if (!question) return res.status(400).json({ detail: "请输入 1–500 字的问题" });
    let userMessageId = null;
    try {
      const own = await pool.query("SELECT 1 FROM conversations WHERE id=$1 AND user_id=$2", [req.params.id, owner]);
      if (!own.rowCount) return res.status(404).json({ detail: "会话不存在" });
      const userMessage = await pool.query("INSERT INTO messages(id,conversation_id,role,content) VALUES($1,$2,'user',$3) RETURNING id, role, content, payload, created_at", [crypto.randomUUID(), req.params.id, question]);
      userMessageId = userMessage.rows[0].id;
      const answer = await agentJson("/ask", { method: "POST", body: JSON.stringify({ question, session_id: req.params.id, owner }) });
      const compact = { ...answer };
      delete compact.graph;
      const paused = Boolean(answer.paused);
      const assistant = await pool.query("INSERT INTO messages(id,conversation_id,role,content,payload) VALUES($1,$2,'assistant',$3,$4::jsonb) RETURNING id, role, content, payload, created_at", [crypto.randomUUID(), req.params.id, String(answer.answer ?? "无法确定"), JSON.stringify(compact)]);
      let reviewItem = null;
      if (paused && answer.pending_review_id) {
        await agentJson(`/review/queue/${encodeURIComponent(answer.pending_review_id)}/bind`, { method: "POST", body: JSON.stringify({ message_id: assistant.rows[0].id, session_id: req.params.id }) }).catch(() => {});
        const linked = { ...compact, reviewId: answer.pending_review_id };
        await pool.query("UPDATE messages SET payload=$1::jsonb WHERE id=$2", [JSON.stringify(linked), assistant.rows[0].id]);
        assistant.rows[0].payload = linked;
        try { reviewItem = await agentJson(`/review/queue/${encodeURIComponent(answer.pending_review_id)}`); } catch { reviewItem = null; }
      }
      await pool.query("UPDATE conversations SET title=$1 WHERE id=$2 AND title='新会话'", [question.slice(0, 24), req.params.id]);
      res.json({ userMessage: publicMessage(userMessage.rows[0]), message: publicMessage(assistant.rows[0]), paused, reviewItem });
    } catch (error) {
      if (error?.agentDetail) return res.status(error.agentStatus || 502).json({ detail: error.agentDetail, userMessage: userMessageId ? { id: userMessageId, role: "user", content: question } : undefined });
      res.status(502).json({ detail: "问答服务暂不可用" });
    }
  });

  app.post("/api/ask", async (req, res) => {
    const question = clampText(req.body?.question);
    if (!question) return res.status(400).json({ detail: "请输入 1–500 字的问题" });
    try {
      const owner = clampText(req.get(SESSION_HEADER), 100) || undefined;
      const sessionId = clampText(req.body?.session_id, 100) || undefined;
      const response = await fetchImpl(`${agent}/ask`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Internal-Key": internalKeyHeader() },
        body: JSON.stringify({ question, session_id: sessionId, owner }),
      });
      const payload = await response.json();
      res.status(response.status).json(payload);
    } catch {
      res.status(502).json({ detail: "Python Agent 服务不可用" });
    }
  });

  // ---------------- 记忆接口（工作记忆 / 逐轮记录 / 长期记忆） ----------------
  app.get("/api/memory/:sessionId", async (req, res) => {
    const owner = clampText(req.get(SESSION_HEADER), 100);
    try {
      const query = owner ? `?user=${encodeURIComponent(owner)}` : "";
      const data = await agentJson(`/memory/${encodeURIComponent(req.params.sessionId)}${query}`);
      let pendingReviews = 0;
      try {
        const q = await agentJson("/review/queue?action=pending_review");
        pendingReviews = (q.items || []).filter((x) => !x.session_id || x.session_id === req.params.sessionId).length;
      } catch { pendingReviews = 0; }
      res.json({ ...data, pendingReviews });
    } catch (error) {
      sendAgentError(res, error, "记忆服务暂不可用");
    }
  });

  app.get("/api/memory/:sessionId/recall", async (req, res) => {
    const owner = clampText(req.get(SESSION_HEADER), 100);
    const q = clampText(req.query?.q, 120);
    try {
      const params = new URLSearchParams({ q });
      if (owner) params.set("user", owner);
      res.json(await agentJson(`/memory/${encodeURIComponent(req.params.sessionId)}/recall?${params.toString()}`));
    } catch (error) {
      sendAgentError(res, error, "长期记忆召回暂不可用");
    }
  });

  app.delete("/api/memory/:sessionId", async (req, res) => {
    try {
      res.json(await agentJson(`/memory/${encodeURIComponent(req.params.sessionId)}`, { method: "DELETE" }));
    } catch (error) {
      sendAgentError(res, error, "清除会话记忆失败");
    }
  });

  app.delete("/api/memory/profile/:user", async (req, res) => {
    try {
      res.json(await agentJson(`/memory/profile/${encodeURIComponent(req.params.user)}`, { method: "DELETE" }));
    } catch (error) {
      sendAgentError(res, error, "清除长期记忆画像失败");
    }
  });

  // ---------------- 高风险问答人工审核队列 ----------------
  const reviewLabels = {
    pending_review: "高风险暂停·待人工审核",
    published: "已发布（人工修改/确认）",
    rejected: "已驳回（保持暂停边界提示）",
  };
  const pendingCount = async () => {
    if (!pool) return 0;
    const r = await pool.query("SELECT COUNT(*)::int AS count FROM review_items WHERE status='pending_review'").catch(() => ({ rows: [{ count: 0 }] }));
    return r.rows[0].count;
  };

  app.get("/api/review-queue", async (req, res) => {
    try {
      const status = clampText(String(req.query?.status || ""), 20);
      const data = await agentJson(`/review/queue${status ? `?action=${encodeURIComponent(status)}` : ""}`);
      res.json({ items: data.items || [], pending: (data.items || []).filter((x) => x.status === "pending_review").length });
    } catch (error) {
      sendAgentError(res, error, "读取审核队列失败");
    }
  });

  app.post("/api/review-queue/:id/:action", async (req, res) => {
    const action = req.params.action;
    if (!["approve", "reject", "activate"].includes(action)) return res.status(404).json({ detail: "未知审核动作" });
    const reviewer = clampText(req.body?.reviewer, 80);
    try {
      if (action === "activate") {
        const item = await agentJson(`/review/queue/${encodeURIComponent(req.params.id)}/activate`, { method: "POST", body: JSON.stringify({ actor: clampText(req.body?.actor, 80) || reviewer || undefined }) });
        await syncPublishedMessage(item);
        return res.json({ item });
      }
      if (!reviewer) return res.status(400).json({ detail: "审核人（reviewer）不能为空" });
      if (action === "reject" && !clampText(req.body?.comment, 500)) return res.status(400).json({ detail: "驳回需填写理由，便于追溯" });
      const item = await agentJson(`/review/queue/${encodeURIComponent(req.params.id)}/action`, {
        method: "POST",
        body: JSON.stringify({
          reviewer,
          action,
          comment: clampText(req.body?.comment, 500),
          publish_text: typeof req.body?.publishText === "string" ? clampText(req.body.publishText, 1500) : "",
          citations: Array.isArray(req.body?.citations) ? req.body.citations : [],
        }),
      });
      await syncPublishedMessage(item);
      res.json({ item });
    } catch (error) {
      sendAgentError(res, error, "处理审核队列失败");
    }
  });

  // ---------------- 知识候选 / 本体版本审核（代理 Python KnowledgeReview） ----------------
  app.get("/api/review/candidates", async (req, res) => {
    try {
      const status = clampText(String(req.query?.status || ""), 20);
      const data = await agentJson(`/review/candidates${status ? `?status=${encodeURIComponent(status)}` : ""}`);
      res.json(data);
    } catch (error) {
      sendAgentError(res, error, "读取知识候选失败");
    }
  });

  app.post("/api/review/candidates", async (req, res) => {
    try {
      const payload = {
        proposer: clampText(req.body?.proposer, 80),
        title: clampText(req.body?.title, 120),
        payload: req.body?.payload || {},
      };
      if (!payload.proposer) return res.status(400).json({ detail: "提案人（proposer）不能为空" });
      res.status(201).json(await agentJson("/review/candidates", { method: "POST", body: JSON.stringify(payload) }));
    } catch (error) {
      sendAgentError(res, error, "提交知识候选失败");
    }
  });

  app.post("/api/review/candidates/:id/review", async (req, res) => {
    try {
      const body = { reviewer: clampText(req.body?.reviewer, 80), decision: clampText(req.body?.decision, 20), comment: clampText(req.body?.comment, 500) };
      res.json(await agentJson(`/review/candidates/${encodeURIComponent(req.params.id)}/review`, { method: "POST", body: JSON.stringify(body) }));
    } catch (error) {
      sendAgentError(res, error, "审核知识候选失败");
    }
  });

  app.post("/api/review/candidates/:id/activate", async (req, res) => {
    try {
      res.json(await agentJson(`/review/candidates/${encodeURIComponent(req.params.id)}/activate`, { method: "POST", body: JSON.stringify({ actor: clampText(req.body?.actor, 80) || undefined }) }));
    } catch (error) {
      sendAgentError(res, error, "知识候选生效失败");
    }
  });

  app.get("/api/review/ontology-versions", async (_req, res) => {
    try {
      res.json(await agentJson("/review/ontology-versions"));
    } catch (error) {
      sendAgentError(res, error, "读取本体版本失败");
    }
  });

  app.post("/api/review/ontology-versions", async (req, res) => {
    try {
      const changes = Array.isArray(req.body?.changes) ? req.body.changes.map((x) => clampText(String(x), 300)).filter(Boolean) : String(req.body?.changes || "").split("\n").map((x) => x.trim()).filter(Boolean);
      const body = {
        proposer: clampText(req.body?.proposer, 80),
        title: clampText(req.body?.title, 120),
        changes,
        base_version: clampText(req.body?.base_version, 60),
        note: clampText(req.body?.note, 500),
      };
      if (!body.proposer) return res.status(400).json({ detail: "提案人（proposer）不能为空" });
      if (!changes.length) return res.status(400).json({ detail: "本体版本评审必须列出至少一条变更项" });
      res.status(201).json(await agentJson("/review/ontology-versions", { method: "POST", body: JSON.stringify(body) }));
    } catch (error) {
      sendAgentError(res, error, "提交本体版本失败");
    }
  });

  app.post("/api/review/ontology-versions/:version/submit", async (req, res) => {
    try {
      res.json(await agentJson(`/review/ontology-versions/${encodeURIComponent(req.params.version)}/submit`, { method: "POST", body: JSON.stringify({}) }));
    } catch (error) {
      sendAgentError(res, error, "提交本体版本评审失败");
    }
  });

  app.post("/api/review/ontology-versions/:version/review", async (req, res) => {
    try {
      const body = { reviewer: clampText(req.body?.reviewer, 80), decision: clampText(req.body?.decision, 20), comment: clampText(req.body?.comment, 500) };
      res.json(await agentJson(`/review/ontology-versions/${encodeURIComponent(req.params.version)}/review`, { method: "POST", body: JSON.stringify(body) }));
    } catch (error) {
      sendAgentError(res, error, "评审本体版本失败");
    }
  });

  app.post("/api/review/ontology-versions/:version/publish", async (req, res) => {
    try {
      res.json(await agentJson(`/review/ontology-versions/${encodeURIComponent(req.params.version)}/publish`, { method: "POST", body: JSON.stringify({}) }));
    } catch (error) {
      sendAgentError(res, error, "发布本体版本失败");
    }
  });

  app.use((error, _req, res, _next) => {
    if (error?.type === "entity.parse.failed" || error?.type === "entity.too.large") return res.status(400).json({ detail: "请求体不是合法的 JSON 或过长" });
    res.status(500).json({ detail: "服务内部错误" });
  });
  return app;
}
