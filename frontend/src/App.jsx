import { useEffect, useMemo, useRef, useState } from "react";
import { api, newOwner } from "./api.js";

const EXAMPLES = [
  ["CQ-01", "桂枝汤由哪些药物组成，原文剂量各是多少？"],
  ["CQ-02", "桂枝加附子汤是由哪首方加减而来？加了什么？"],
  ["CQ-03", "桂枝去芍药汤与桂枝汤相比去了什么药？"],
  ["CQ-04", "桂枝加葛根汤与葛根汤如何鉴别？"],
  ["CQ-05", "麻黄汤与桂枝汤的鉴别要点是什么？"],
  ["CQ-06", "条文 12 的主症里，哪些出现在桂枝汤的适应症里？"],
  ["CQ-07", "什么情况下“不可更行桂枝汤”？"],
  ["CQ-08", "以桂枝汤为主治方的条文有哪几条？"],
];

const REL_LABELS = { composedOf: "组成", modifies: "加减", contrastsWith: "鉴别", treats: "主治", symptomOfClause: "条文主症", contraindicatedFor: "禁忌", citedIn: "条文引用", represents: "证候" };
const TYPE_LABELS = { Formula: "方", Herb: "药", Feature: "症候 / 鉴别点", Clause: "条文", Pattern: "证候" };

function inline(text, onCite) {
  return String(text).split(/(\[[0-9]+\])/g).map((piece, i) => {
    const match = piece.match(/^\[(\d+)\]$/);
    if (match) return <button key={i} className="cite-ref" onClick={() => onCite(Number(match[1]))} title="查看这条证据">{piece}</button>;
    return <span key={i}>{piece}</span>;
  });
}

function AnswerBody({ text, onCite }) {
  const paras = text.split(/\n\n+/).filter(Boolean);
  return <div className="answer-body">{paras.map((para, i) => {
    const lines = para.split("\n");
    const bullet = lines.every((l) => /^[-*]\s/.test(l));
    if (bullet) return <ul key={i}>{lines.map((l, j) => <li key={j}>{inline(l.replace(/^[-*]\s/, ""), onCite)}</li>)}</ul>;
    return <p key={i}>{lines.map((l, j) => <span key={j}>{inline(l.replace(/^\*\*|\*\*$/g, ""), onCite)}{j < lines.length - 1 && <br />}</span>)}</p>;
  })}</div>;
}

function EvidencePanel({ data, selected, setSelected }) {
  const [tab, setTab] = useState("sources");
  if (!data) return <aside className="evidence empty"><div className="stamp">证据</div><h3>每条结论，回到原文</h3><p>提问后，这里会列出图谱查询、检索版本与逐条 [n] 来源，并在「记忆与风险」展示三层记忆和护栏命中理由。</p></aside>;
  const c = data.citations || [];
  const current = c.find((x) => x.id === selected) || c[0];
  const tools = (data.trace || []).filter((s) => s.tool);
  const blocked = (data.trace || []).find((s) => s.status === "blocked" && s.tool !== "output_guard");
  const safety = data.safety;
  return <aside className="evidence">
    <div className="tabs" role="tablist"><button className={tab === "sources" ? "active" : ""} onClick={() => setTab("sources")}>来源 · {c.length}</button><button className={tab === "trace" ? "active" : ""} onClick={() => setTab("trace")}>推理轨迹 · {tools.length}</button></div>
    {tab === "sources" ? <>
      <div className="version-line">图谱 <b>{data.graph_version}</b> · 语料 <b>{data.corpus_version}</b></div>
      {blocked && <p className="note">边界规则拦截：{blocked.summary}。不取数、不调用 LLM。</p>}
      {data.answer === "无法确定" && <p className="note">当前证据不足，因此不作推断。可以换用确切方名、句号条文或已列出的示例问题。</p>}
      {!c.length && data.answer !== "无法确定" && <p className="note">此回答为规则边界响应，不附原文引用。</p>}
      <div className="citation-list">{c.map((x) => <button key={x.id} className={`citation-card ${current?.id === x.id ? "selected" : ""}`} onClick={() => setSelected(x.id)}>
        <span className="cite-num">[{x.id}]</span><span className="cite-main"><small>{x.kind === "corpus" ? "古籍语料 · 原文" : x.kind === "graph" ? "本体 / 链到原文" : "证据"}</small><b>{x.locator || "无定位"}</b></span>
      </button>)}</div>
      {current && <section className="excerpt"><div className="section-label">证据 [{current.id}] · {current.version}</div><p>{current.kind === "corpus" ? current.text : (current.description || current.text)}</p>{current.kind === "corpus" && <small>摘录仅来自活跃语料版本；请按“文档:行号”回查原文件。</small>}</section>}
      {data.model_status && <p className="model-line">{data.model_status} · {data.validation?.reason}</p>}
    </> : <>
      <div className="route-block"><span className="section-label">本体路由</span><p>{data.route?.match_source === "none" ? "候选之外" : "按本体候选与关系词识别"} · {data.route?.reason}</p><div className="chips">{(data.route?.formulas || []).map((x) => <span key={x} className="chip">{x}</span>)}{(data.route?.features || []).map((x) => <span key={x} className="chip feature">{x}</span>)}{(data.route?.clauses || []).map((x) => <span key={x} className="chip clause">第{x}条</span>)}</div><p className="small">关系：{(data.route?.relations || []).map((x) => REL_LABELS[x] || x).join("、") || "无"}；事实由图谱查询与语料检索给出。</p></div>
      <ol className="trace-list">{(data.trace || []).map((s, i) => <li key={i}><div><b>{s.tool || "guardrail"}</b><span className={`state ${s.status}`}>{s.status === "ok" ? "完成" : s.status === "blocked" ? "拦截" : s.status}</span></div><code>{JSON.stringify(s.args || {}, null, 0)}</code><small>{s.ms} ms · {s.error || s.summary}</small></li>)}</ol>
      <p className="model-line">{data.llm_used ? `模型 ${data.model}：${data.model_status}` : "未调用 LLM 生成事实 · "}{data.validation?.ok === false ? `校验：${data.validation.reason}` : ""}</p>
    </>}
    {safety && <section className="risk-box">
      <div className="section-label">护栏与风险分级</div>
      <div className="risk-line"><span className={`risk-badge ${String(safety.risk).toLowerCase()}`}>{safety.risk} · {safety.risk_name}</span><span className={`state ${safety.paused ? "paused" : safety.blocked ? "blocked" : "ok"}`}>{safety.paused ? "高风险·已暂停待审核" : safety.blocked ? "已阻断/拒绝" : safety.action === "annotate" ? "已提示/脱敏" : "自动放行"}</span></div>
      {data.paused && <p className="note">高风险暂停：输入或输出命中 L2 规则，不立即发布新回答；已进入人工审核队列（审核人≠提案人）。可前往「审核台」通过、驳回或修改后发布；其他相关会话内容继续受证据校验约束。</p>}
      {(safety.reasons || []).length > 0 && <ul className="reason-list">{safety.reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul>}
      <details className="memory-details"><summary>工作记忆（本会话槽位）</summary>
        <p className="small">最近方剂：{(data.working_memory?.recent_formulas || []).join("、") || "无"}；证候：{(data.working_memory?.recent_features || []).join("、") || "无"}；条文：{(data.working_memory?.recent_clauses || []).join("、") || "无"}；轮数：{data.working_memory?.turn_count || 0}</p>
      </details>
      {(data.recalled_memory || []).length > 0 && <details className="memory-details"><summary>长期记忆召回（{data.recalled_memory.length}）</summary><ul className="reason-list">{data.recalled_memory.map((x, i) => <li key={i}>{x}</li>)}</ul></details>}
    </section>}
  </aside>;
}

function MemoryPanel({ owner, activeId }) {
  const [sessionId, setSessionId] = useState(activeId || "");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [recall, setRecall] = useState(null);
  useEffect(() => { if (activeId) setSessionId(activeId); }, [activeId]);
  async function load(id = sessionId) {
    if (!id) { setError("请选择会话或输入会话 ID"); return; }
    setError("");
    try { setData(await api.memory(owner, id)); } catch (e) { setError(e.message); }
  }
  async function doRecall() {
    if (!sessionId) return;
    try { setRecall(await api.memoryRecall(owner, sessionId, q)); } catch (e) { setError(e.message); }
  }
  async function clear() {
    if (!sessionId) return;
    try { await api.clearMemory(owner, sessionId); setData(null); setRecall(null); } catch (e) { setError(e.message); }
  }
  async function forget() {
    try { await api.forgetProfile(owner); setData(null); setRecall(null); } catch (e) { setError(e.message); }
  }
  return <div className="knowledge">
    <div className="k-header"><div><div className="section-label">Agent 记忆</div><h2>工作记忆 · 逐轮记录 · 长期记忆</h2></div>
      <div className="inline-form"><input aria-label="记忆会话 ID" placeholder="会话 ID 或选中的会话" value={sessionId} onChange={(e) => setSessionId(e.target.value)} /><button onClick={() => load()}>查看记忆</button><button className="ghost" onClick={forget}>清除长期画像</button></div></div>
    {error && <p className="note">{error}</p>}
    {!data && <p className="small">选择左侧会话后点击“查看记忆”，或输入会话 ID。记忆写入前脱敏；L3 阻断/待审核内容不进入长期记忆。</p>}
    {data && <div className="memory-grid">
      <section className="panel-card"><div className="section-label">工作记忆（{data.persistent ? "PostgreSQL 持久化" : "进程内"}{data.pendingReviews ? ` · 待审核 ${data.pendingReviews}` : ""}）</div>
        <p className="small">最近方剂：{(data.working?.recent_formulas || []).join("、") || "无"}</p>
        <p className="small">最近证候：{(data.working?.recent_features || []).join("、") || "无"}</p>
        <p className="small">最近条文：{(data.working?.recent_clauses || []).join("、") || "无"}</p>
        <p className="small">上一问题：{data.working?.last_question || "无"}</p>
        <p className="small">轮数：{data.working?.turn_count || 0}{data.working?.clarification ? ` · 待澄清：${data.working.clarification.join(" / ")}` : ""}</p>
        <button className="ghost" onClick={clear}>清除本会话记忆</button>
      </section>
      <section className="panel-card"><div className="section-label">长期记忆画像</div>
        <p className="small">画像键：<code>{data.long_term?.user_key}</code> · episodic {data.long_term?.episodes || 0}</p>
        <p className="small">常查方剂：{(data.long_term?.frequent_formulas || []).map((x) => `${x.name}×${x.count}`).join("、") || "无"}</p>
        <div className="inline-form"><input aria-label="长期记忆召回查询" placeholder="输入问题召回长期记忆" value={q} onChange={(e) => setQ(e.target.value)} /><button onClick={doRecall}>召回</button></div>
        {recall && <ul className="reason-list">{(recall.items || []).map((x, i) => <li key={i}>[{x.score}] {x.text}</li>)}{(recall.items || []).length === 0 && <li className="small">没有匹配的长期记忆</li>}</ul>}
      </section>
      <section className="panel-card full"><div className="section-label">逐轮记录 · {(data.turns || []).length}</div>
        <div className="turn-list">{(data.turns || []).slice().reverse().map((t) => <div key={t.id} className="turn-row"><b>#{t.turn_no}</b><span>{t.question}</span><span className={`risk-chip ${String(t.risk || "l0").toLowerCase()}`}>{t.risk}</span>{t.paused && <span className="state paused">待审核</span>}{t.answered === false && !t.paused ? <span className="state blocked">未回答</span> : null}<small>方剂：{(t.formulas || []).join("、") || "无"} · 引用 {t.citations || 0}</small></div>)}</div>
        {!(data.turns || []).length && <p className="small">暂无逐轮记录</p>}
      </section>
    </div>}
  </div>;
}

function ReviewDesk({ owner, onRefreshPending }) {
  const [queue, setQueue] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [versions, setVersions] = useState([]);
  const [proposer, setProposer] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [msg, setMsg] = useState("");
  const [comment, setComment] = useState({});
  const [publishText, setPublishText] = useState({});
  const [form, setForm] = useState({ src_label: "桂枝汤", src_type: "Formula", rel: "composedOf", dst_label: "甘草", dst_type: "Herb", source: "伤寒论·第12条", note: "" });
  const [vform, setVform] = useState({ title: "本体版本评审", changes: "补充桂枝汤相关条文校勘说明", base_version: "ch-b459f1b36dda" });

  const refresh = async () => {
    try {
      const [q, c, v] = await Promise.all([api.reviewQueue(owner), api.candidates(owner), api.versions(owner)]);
      setQueue(q); setCandidates(c); setVersions(v);
      if (onRefreshPending) onRefreshPending(q.length);
    } catch (e) { setMsg(e.message); }
  };
  useEffect(() => { refresh(); }, [owner]);

  async function act(fn) {
    setMsg("");
    try { await fn(); await refresh(); } catch (e) { setMsg(e.message); }
  }
  const submitCandidate = () => act(async () => { await api.proposeCandidate(owner, { proposer, title: `${form.src_label} ${form.rel} ${form.dst_label}`, payload: { kind: "relation", ...form } }); });
  const submitVersion = () => act(async () => { await api.proposeVersion(owner, { proposer, title: vform.title, changes: vform.changes, base_version: vform.base_version }); });

  return <div className="knowledge">
    <div className="k-header"><div><div className="section-label">人工审核台</div><h2>候选 → 审核 → 生效</h2></div><button className="ghost" onClick={refresh}>刷新</button></div>
    <div className="review-actor-bar"><label>提案人 / 审核人标识（演示身份，评审人不得与提案人相同）</label><div className="inline-form"><input aria-label="提案人" placeholder="提案人，如 teacher-a" value={proposer} onChange={(e) => setProposer(e.target.value)} /><input aria-label="审核人" placeholder="审核人，如 reviewer-b" value={reviewer} onChange={(e) => setReviewer(e.target.value)} /></div></div>
    {msg && <p className="note">{msg}</p>}

    <section className="panel-card"><div className="section-label">高风险问答暂停队列 · {queue.filter((q) => q.status === "pending_review").length} 待审核</div>
      <p className="small">L2 规则（个人诊疗、现代剂量、输出绝对化/缺引用等）触发后暂停自动发布，保存为待人工审核；L3 急症/注入直接阻断不进入此队列。</p>
      {!queue.length && <p className="small">暂无暂停待审的问答</p>}
      <div className="queue-list">{queue.map((item) => <div key={item.id} className={`queue-card ${item.status}`}>
        <div className="queue-head"><b>{item.title}</b><span className="risk-chip l2">{item.risk} · {item.riskName}</span><span className={`state ${item.status === "pending_review" || item.status === "approved" ? "paused" : item.status === "published" ? "ok" : "blocked"}`}>{item.statusLabel}</span></div>
        <p className="small">问题：{item.question}</p>
        <ul className="reason-list">{(item.reasons || []).map((r, i) => <li key={i}>{r}</li>)}</ul>
        {item.status === "pending_review" && <div className="queue-actions">
          <textarea aria-label={`审核意见-${item.id}`} rows="2" placeholder="审核意见（驳回必填）" value={comment[item.id] || ""} onChange={(e) => setComment((old) => ({ ...old, [item.id]: e.target.value }))} />
          <textarea aria-label={`人工发布回答-${item.id}`} rows="2" placeholder="可选：人工修改后的发布回答（留空则采用已校验草稿）" value={publishText[item.id] ?? item.proposed ?? ""} onChange={(e) => setPublishText((old) => ({ ...old, [item.id]: e.target.value }))} />
          <div className="inline-form"><button disabled={!reviewer} onClick={() => act(() => api.reviewQueueAction(owner, item.id, "approve", { reviewer, comment: comment[item.id] || "", publishText: publishText[item.id] ?? item.proposed ?? "" }))}>批准（待发布）</button><button className="ghost" disabled={!reviewer} onClick={() => act(() => api.reviewQueueAction(owner, item.id, "reject", { reviewer, comment: comment[item.id] || "" }))}>驳回</button></div>
        </div>}
        {item.status === "approved" && <div className="inline-form"><button disabled={!item.reviewer} onClick={() => act(() => api.reviewQueueAction(owner, item.id, "activate", { reviewer: item.reviewer }))}>发布生效（替换原暂定回答）</button><span className="small">审核人：{item.reviewer} · 必须显式发布才会生效</span></div>}
        {item.status !== "pending_review" && <p className="small">审核人：{item.reviewer} · 意见：{item.comment || "无"}</p>}
      </div>)}</div>
    </section>

    <div className="review-grid">
      <section className="panel-card"><div className="section-label">知识候选 · 关系记录</div>
        <div className="form-grid">
          <label>起点<input value={form.src_label} onChange={(e) => setForm({ ...form, src_label: e.target.value })} /></label>
          <label>起点类型<input value={form.src_type} onChange={(e) => setForm({ ...form, src_type: e.target.value })} /></label>
          <label>关系<input value={form.rel} onChange={(e) => setForm({ ...form, rel: e.target.value })} /></label>
          <label>终点<input value={form.dst_label} onChange={(e) => setForm({ ...form, dst_label: e.target.value })} /></label>
          <label>终点类型<input value={form.dst_type} onChange={(e) => setForm({ ...form, dst_type: e.target.value })} /></label>
          <label>来源<input value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })} /></label>
        </div>
        <button disabled={!proposer} onClick={submitCandidate}>提交知识候选</button>
        <p className="small">规则理由：候选先 pending；须非提案人 approve/reject；只有 approved 后可显式生效；关系类型须符合 RELATION_SPEC；生效后才会被 Agent 的已生效知识列表使用。</p>
        <div className="queue-list">{candidates.map((c) => <div key={c.id} className="queue-card">
          <div className="queue-head"><b>{c.title}</b><span className={`state ${c.status === "effective" ? "ok" : c.status === "rejected" ? "blocked" : c.status === "pending" ? "paused" : ""}`}>{c.status_label}</span></div>
          <p className="small">提案人：{c.proposer}{c.reviewer ? ` · 审核人：${c.reviewer}（${c.review_decision}）` : ""} · 来源：{c.payload?.source || "无"}</p>
          {(c.reasons || []).length > 0 && <ul className="reason-list">{c.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
          {c.status === "pending" && <div className="inline-form"><button disabled={!reviewer} onClick={() => act(() => api.reviewCandidate(owner, c.id, { reviewer, decision: "approve", comment: comment[c.id] || "内容与来源核对无误" }))}>批准</button><button className="ghost" disabled={!reviewer} onClick={() => act(() => api.reviewCandidate(owner, c.id, { reviewer, decision: "reject", comment: comment[c.id] || "证据不足，驳回" }))}>驳回</button></div>}
          {c.status === "approved" && <div className="inline-form"><button disabled={!reviewer} onClick={() => act(() => api.activateCandidate(owner, c.id))}>生效</button><span className="small">审核人≠提案人后才可生效</span></div>}
        </div>)}</div>
      </section>
      <section className="panel-card"><div className="section-label">本体版本评审</div>
        <div className="form-grid"><label>版本标题<input value={vform.title} onChange={(e) => setVform({ ...vform, title: e.target.value })} /></label><label>基准版本<input value={vform.base_version} onChange={(e) => setVform({ ...vform, base_version: e.target.value })} /></label></div>
        <textarea aria-label="本体变更项" rows="3" placeholder="每行一条拟变更项" value={vform.changes} onChange={(e) => setVform({ ...vform, changes: e.target.value })} />
        <button disabled={!proposer} onClick={submitVersion}>创建草案</button>
        <p className="small">规则理由：draft → in_review（提交评审）→ 非提案人评审 → effective；批准后旧的 effective 版本自动变为 deprecated；发布写入本体 TTL 快照摘要。</p>
        <div className="queue-list">{versions.map((v) => <div key={v.version} className="queue-card">
          <div className="queue-head"><b>{v.title}</b><span className={`state ${v.status === "effective" ? "ok" : v.status === "deprecated" ? "blocked" : v.status === "in_review" ? "paused" : ""}`}>{v.status_label}</span></div>
          <p className="small">版本：{v.version} · 提案人：{v.proposer}{v.reviewer ? ` · 评审人：${v.reviewer}（${v.review_decision}）` : ""}{v.snapshot_hash ? ` · 快照 ${v.snapshot_hash}` : ""}</p>
          <ul className="reason-list">{(v.changes || []).map((x, i) => <li key={i}>{x}</li>)}</ul>
          <div className="inline-form">
            {v.status === "draft" && <button onClick={() => act(() => api.submitVersion(owner, v.version))}>提交评审</button>}
            {v.status === "in_review" && <><button disabled={!reviewer} onClick={() => act(() => api.reviewVersion(owner, v.version, { reviewer, decision: "approve", comment: comment[v.version] || "同意本次本体变更" }))}>通过评审</button><button className="ghost" disabled={!reviewer} onClick={() => act(() => api.reviewVersion(owner, v.version, { reviewer, decision: "reject", comment: comment[v.version] || "需补充依据" }))}>驳回</button></>}
            {v.status === "effective" && <button onClick={() => act(() => api.publishVersion(owner, v.version))}>发布生效快照</button>}
          </div>
        </div>)}</div>
      </section>
    </div>
  </div>;
}

const GRAPH_LAYERS = [
  { key: "pattern", types: ["Pattern"], label: "证候", en: "Pattern", y: 70 },
  { key: "formula", types: ["Formula"], label: "方剂", en: "Formula", y: 230 },
  { key: "herb", types: ["Herb"], label: "药味", en: "Herb", y: 390, x0: 70, x1: 900 },
  { key: "clause", types: ["Clause"], label: "条文", en: "Clause", y: 550, x0: 70, x1: 1280 },
  { key: "feature", types: ["Feature"], label: "证候 / 鉴别点", en: "Feature", y: 710 },
];
const GRAPH_H = 780;
const GRAPH_W = 1280;
const NODE_ORDER = { Pattern: 0, Formula: 1, Herb: 2, Clause: 3, Feature: 4 };

function edgeProp(e) {
  const p = e.props || {};
  if (p.dose) return `${p.dose}${p.preparation ? `，${p.preparation}` : ""}`;
  if (p.differentiator) return p.differentiator;
  if (p.addedHerb) return `加${p.addedHerb}${p.addedDose ? ` ${p.addedDose}` : ""}`;
  if (p.removedHerb) return `去${p.removedHerb}`;
  if (p.isMainTreatment === true) return "主治";
  if (p.isMainTreatment === false) return "非主治引用";
  return "";
}

function edgeLabelText(rel, prop) { return prop ? `${rel} · ${prop}` : rel; }

function labelWidth(text) {
  let w = 0;
  for (const ch of text) w += ch.charCodeAt(0) > 255 ? 12.2 : 6.8;
  return w + 14;
}

function clampNum(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

function buildGraphLayout(graph) {
  const nodes = graph.nodes;
  const edges = graph.edges;
  const name = (id) => graph.nodes.find((n) => n.id === id)?.name || "";
  const layerIndex = new Map(nodes.map((n) => [n.id, NODE_ORDER[n.type] ?? 0]));
  const neighbors = new Map(nodes.map((n) => [n.id, []]));
  for (const e of edges) {
    if (!neighbors.has(e.source) || !neighbors.has(e.target)) continue;
    neighbors.get(e.source).push(e.target);
    neighbors.get(e.target).push(e.source);
  }
  const widthOf = (n) => (n.type === "Clause" ? 34 : Math.max(40, String(n.name).length * 14 + 20));
  const layerOfNode = (n) => GRAPH_LAYERS.find((l) => l.types.includes(n.type)) || { y: 0 };
  // 1) 每层定义水平区间（不重叠），层数固定。
  const ranges = {
    0: [0, 1],
    1: [0.14, 0.86],
    2: [0.02, 0.72],
    3: [0.02, 0.98],
    4: [0.02, 0.98],
  };
  const pos = new Map();
  const xOf = new Map();
  for (const layer of GRAPH_LAYERS) {
    const li = NODE_ORDER[layer.types[0]] ?? 0;
    const [a, b] = ranges[li] || [0.02, 0.98];
    const x0 = a * GRAPH_W, x1 = b * GRAPH_W;
    const items = nodes.filter((n) => layer.types.includes(n.type));
    if (!items.length) continue;
    const total = items.reduce((s, n) => s + widthOf(n), 0);
    const gap = items.length > 1 ? (x1 - x0 - total) / (items.length - 1) : 0;
    // 初始顺序按邻居在上一层的平均位置排序（没有邻居的按名字排序），减少交叉。
    const initial = items.slice().sort((p, q) => {
      const px = xOf.get(p.id) ?? (p.type === "Clause" ? Number(p.name) : 0);
      const qx = xOf.get(q.id) ?? (q.type === "Clause" ? Number(q.name) : 0);
      if (p.type === "Clause" && q.type === "Clause") return Number(p.name) - Number(q.name);
      return px - qx || String(p.name).localeCompare(String(q.name), "zh-Hans-CN");
    });
    let cursor = x0;
    for (const n of initial) { xOf.set(n.id, cursor + widthOf(n) / 2); cursor += widthOf(n) + gap; }
  }
  // 2) 迭代：按邻居平均 x 排序后重新等距铺满本层区间（不越层、不重叠）。
  for (let pass = 0; pass < 8; pass += 1) {
    for (const layer of GRAPH_LAYERS) {
      const li = NODE_ORDER[layer.types[0]] ?? 0;
      const [a, b] = ranges[li] || [0.02, 0.98];
      const x0 = a * GRAPH_W, x1 = b * GRAPH_W;
      const items = nodes.filter((n) => layer.types.includes(n.type));
      if (!items.length) continue;
      const total = items.reduce((s, n) => s + widthOf(n), 0);
      const gap = items.length > 1 ? (x1 - x0 - total) / (items.length - 1) : 0;
      const order = items.slice().sort((p, q) => {
        const avg = (n) => {
          const ns = neighbors.get(n.id) || [];
          const xs = ns.map((id) => xOf.get(id)).filter((v) => typeof v === "number");
          return xs.length ? xs.reduce((s, v) => s + v, 0) / xs.length : xOf.get(n.id);
        };
        return avg(p) - avg(q) || String(p.name).localeCompare(String(q.name), "zh-Hans-CN");
      });
      let cursor = x0;
      for (const n of order) { xOf.set(n.id, cursor + widthOf(n) / 2); cursor += widthOf(n) + gap; }
    }
  }
  for (const n of nodes) pos.set(n.id, { x: xOf.get(n.id), y: layerOfNode(n).y });
  return pos;
}

function bendPoints(e, pos, id) {
  const s = pos.get(e.source), t = pos.get(e.target);
  if (!s || !t) return null;
  if (e.relation === "contrastsWith" || e.relation === "modifies") {
    let seed = 0;
    for (const ch of id) seed = (seed * 31 + ch.charCodeAt(0)) % 97;
    const dir = (seed % 2 === 0 ? 1 : -1) * (e.relation === "contrastsWith" ? 44 : -26);
    const mx = (s.x + t.x) / 2, my = (s.y + t.y) / 2;
    const qx = mx, qy = my + dir;
    return { c: [qx, qy], mid: [0.25 * s.x + 0.5 * qx + 0.25 * t.x, 0.25 * s.y + 0.5 * qy + 0.25 * t.y] };
  }
  return { c: null, mid: [(s.x + t.x) / 2, (s.y + t.y) / 2] };
}

function GraphCanvas({ graph, selected, focusId, setFocusId }) {
  const layout = useMemo(() => buildGraphLayout(graph), [graph]);
  const [vis, setVis] = useState({});
  const [vb, setVb] = useState({ x: 0, y: 0, w: GRAPH_W, h: GRAPH_H });
  const svgRef = useRef(null);
  const drag = useRef(null);
  const nodeById = useMemo(() => new Map(graph.nodes.map((n) => [n.id, n])), [graph]);
  const edgeKey = (e) => `${e.source}|${e.relation}|${e.target}`;
  const neighbors = useMemo(() => {
    const m = new Map();
    for (const e of graph.edges) {
      if (!m.has(e.source)) m.set(e.source, new Set());
      if (!m.has(e.target)) m.set(e.target, new Set());
      m.get(e.source).add(e.target);
      m.get(e.target).add(e.source);
    }
    return m;
  }, [graph]);
  const nodeVisible = (n) => vis[n.type] !== false;
  const edgeVisible = (e) => {
    const a = nodeById.get(e.source), b = nodeById.get(e.target);
    return Boolean(a && b) && nodeVisible(a) && nodeVisible(b) && vis[e.relation] !== false;
  };
  const focus = focusId ? neighbors.get(focusId) : null;
  const isEmphasized = (id) => !focusId || id === focusId || focus.has(id);
  const visCount = graph.nodes.filter(nodeVisible).length;

  const zoom = (factor, cx, cy) => {
    setVb((old) => {
      const nw = clampNum(old.w * factor, 260, GRAPH_W * 1.4);
      const nh = clampNum(old.h * factor, 190, GRAPH_H * 1.4);
      const px = cx ?? old.x + old.w / 2, py = cy ?? old.y + old.h / 2;
      const nx = clampNum(px - (px - old.x) * (nw / old.w), -120, GRAPH_W + 120 - nw);
      const ny = clampNum(py - (py - old.y) * (nh / old.h), -120, GRAPH_H + 120 - nh);
      return { x: nx, y: ny, w: nw, h: nh };
    });
  };
  const localPoint = (evt) => {
    const rect = svgRef.current.getBoundingClientRect();
    return { x: vb.x + ((evt.clientX - rect.left) / rect.width) * vb.w, y: vb.y + ((evt.clientY - rect.top) / rect.height) * vb.h };
  };
  const onWheel = (evt) => {
    evt.preventDefault();
    const p = localPoint(evt);
    zoom(evt.deltaY > 0 ? 1.12 : 0.9, p.x, p.y);
  };
  const onDown = (evt) => {
    if (evt.button !== 0) return;
    const p = localPoint(evt);
    drag.current = { px: p.x, py: p.y, x: vb.x, y: vb.y };
  };
  const onMove = (evt) => {
    if (!drag.current) return;
    const p = localPoint(evt);
    setVb((old) => ({ ...old, x: drag.current.x - (p.x - drag.current.px), y: drag.current.y - (p.y - drag.current.py) }));
  };
  const onUp = () => { drag.current = null; };

  return <div className="graph-canvas-wrap">
    <div className="graph-toolbar">
      <div className="graph-layer-legend" aria-label="节点类型筛选">
        {GRAPH_LAYERS.map((l) => <button key={l.key} className={`graph-toggle ${vis[l.types[0]] === false ? "off" : "on"}`} onClick={() => setVis((old) => ({ ...old, [l.types[0]]: old[l.types[0]] === false }))}><i className={`dot ${l.key}`} />{l.label}<small>{graph.nodes.filter((n) => l.types.includes(n.type)).length}</small></button>)}
      </div>
      <div className="graph-rel-legend">
        {Object.keys(REL_LABELS).map((rel) => <button key={rel} className={`graph-toggle ${vis[rel] === false ? "off" : "on"} rel-${rel}`} onClick={() => setVis((old) => ({ ...old, [rel]: old[rel] === false }))}><i className={`line rel-${rel}`} />{REL_LABELS[rel]}<small>{graph.edges.filter((e) => e.relation === rel).length}</small></button>)}
      </div>
      <div className="graph-actions">
        <button onClick={() => zoom(0.85)} aria-label="放大">＋</button>
        <button onClick={() => zoom(1.18)} aria-label="缩小">－</button>
        <button onClick={() => setVb({ x: 0, y: 0, w: GRAPH_W, h: GRAPH_H })}>复位</button>
        <span className="small">{visCount} / {graph.nodes.length} 概念可见 · 滚轮缩放 · 拖拽平移 · 点击节点聚焦</span>
      </div>
    </div>
    <svg ref={svgRef} className="graph-svg" viewBox={`${vb.x} ${vb.y} ${vb.w} ${vb.h}`} role="img" aria-label="本体关系图" onWheel={onWheel} onMouseDown={onDown} onMouseMove={onMove} onMouseUp={onUp} onMouseLeave={onUp} onClick={(evt) => { if (evt.target === evt.currentTarget) setFocusId(null); }}>
      <defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#b3a48c" /></marker>
        <marker id="arrow-strong" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#9f3529" /></marker>
      </defs>
      <g className="graph-svg-inner">
        {GRAPH_LAYERS.map((l) => <g key={l.key} className="graph-layer-caption"><text x={14} y={l.y - 46}>{l.label} · {l.en}</text><line x1={14} y1={l.y - 38} x2={GRAPH_W - 14} y2={l.y - 38} /></g>)}
        {graph.edges.map((e) => {
          if (!edgeVisible(e)) return null;
          const s = layout.get(e.source), t = layout.get(e.target);
          if (!s || !t) return null;
          const b = bendPoints(e, layout, edgeKey(e));
          if (!b) return null;
          const rel = REL_LABELS[e.relation] || e.relation;
          const prop = edgeProp(e);
          const active = isEmphasized(e.source) && isEmphasized(e.target);
          const strong = focusId && active;
          const d = b.c ? `M${s.x},${s.y} Q${b.c[0]},${b.c[1]} ${t.x},${t.y}` : `M${s.x},${s.y} L${t.x},${t.y}`;
          const mid = b.mid;
          return <g key={edgeKey(e)} className={`graph-edge rel-${e.relation} ${active ? "" : "faded"}`}>
            <title>{`${nodeById.get(e.source)?.name} → ${nodeById.get(e.target)?.name} · ${rel}${prop ? ` · ${prop}` : ""}`}</title>
            <path d={d} markerEnd={strong ? "url(#arrow-strong)" : "url(#arrow)"} stroke={strong ? "#9f3529" : undefined} />
            {active && e.relation !== "composedOf" && <g className="edge-label" transform={`translate(${mid[0]},${mid[1]})`}>
              <rect x={-labelWidth(edgeLabelText(rel, prop)) / 2} y={-10} width={labelWidth(edgeLabelText(rel, prop))} height={20} rx={4} />
              <text textAnchor="middle" y={4}>{edgeLabelText(rel, prop)}</text>
            </g>}
          </g>;
        })}
        {graph.nodes.map((n) => {
          if (!nodeVisible(n)) return null;
          const p = layout.get(n.id);
          if (!p) return null;
          const w = n.type === "Clause" ? 48 : Math.max(44, String(n.name).length * 14 + 22);
          const h = 32;
          const active = isEmphasized(n.id);
          return <g key={n.id} className={`graph-node type-${n.type.toLowerCase()} ${active ? "" : "faded"} ${focusId === n.id ? "focused" : ""}`} transform={`translate(${p.x},${p.y})`} onClick={(evt) => { evt.stopPropagation(); setFocusId(focusId === n.id ? null : n.id); }}>
            <title>{`${n.name}（${TYPE_LABELS[n.type] || n.type}）${(neighbors.get(n.id) || new Set()).size} 个邻居`}</title>
            <rect x={-w / 2} y={-h / 2} width={w} height={h} rx={n.type === "Herb" ? 16 : 7} />
            <text textAnchor="middle" y={5}>{n.type === "Clause" ? `第${n.name}条` : n.name}</text>
          </g>;
        })}
      </g>
    </svg>
    <div className="graph-detail">
      {focusId && nodeById.get(focusId) ? <div><b>{nodeById.get(focusId).name}</b><span className="small">（{TYPE_LABELS[nodeById.get(focusId).type]}） · 点击空白或再次点击节点取消聚焦</span></div> : <span className="small">点击图中任意节点，可高亮其直接相邻的方 / 药 / 条文 / 证候；点击下方卡片查看逐条属性与来源。</span>}
    </div>
  </div>;
}

function GraphPanel({ graph }) {
  const [kind, setKind] = useState("formula");
  const [name, setName] = useState("");
  const [focusId, setFocusId] = useState(null);
  const groups = useMemo(() => {
    if (!graph) return [];
    const map = new Map();
    for (const n of graph.nodes) {
      if (n.type !== "Formula" && n.type !== "Pattern") continue;
      map.set(n.id, { ...n, edges: [] });
    }
    for (const e of graph.edges) {
      if (map.has(e.source)) map.get(e.source).edges.push(e);
    }
    return map.values();
  }, [graph]);
  const groupList = useMemo(() => [...groups], [groups]);
  const selected = groupList.find((g) => g.name === name) || groupList[0];
  if (!graph) return <div className="loading">加载本体…</div>;
  const names = new Map(graph.nodes.map((n) => [n.id, n.name]));
  const incoming = selected ? graph.edges.filter((e) => e.target === selected.id) : [];
  const out = selected ? graph.edges.filter((e) => e.source === selected.id) : [];
  const edgeRow = (e) => {
    const p = e.props || {};
    const value = edgeProp(e);
    return <div key={`${e.source}-${e.relation}-${e.target}`} className="edge-row"><span className="edge-rel">{REL_LABELS[e.relation] || e.relation}</span><span>{names.get(e.source)} → {names.get(e.target)}</span>{value && <em>{value}</em>}{p.source && <code>{p.source}</code>}</div>;
  };
  const filter = kind === "formula" ? "Formula" : kind === "pattern" ? "Pattern" : kind === "herb" ? "Herb" : "Feature";
  const list = graph.nodes.filter((n) => n.type === filter);
  return <div className="knowledge">
    <div className="k-header"><div><div className="section-label">本体图谱 · 版本 {graph.version}</div><h2>从方到药，从条文到方证</h2></div><div className="stats"><span><b>{graph.nodes.length}</b> 概念</span><span><b>{graph.edges.length}</b> 关系</span><span><b>{graph.shapes?.length || 0}</b> SHACL 形状</span></div></div>
    <section className="graph-section"><div className="section-label">关系图 · 证候 → 方剂 → 药味 / 条文 / 证候（按本体 relation 布局，非力导向）</div><GraphCanvas graph={graph} selected={selected} focusId={focusId} setFocusId={setFocusId} /></section>
    <div className="ontology-tables">
      <section><div className="section-label">方剂与加减 / 鉴别 / 主治</div><div className="formula-grid">{groupList.map((g) => <button key={g.id} className={`formula-card ${selected?.id === g.id ? "selected" : ""}`} onClick={() => { setName(g.name); setKind(g.type === "Formula" ? "formula" : "pattern"); setFocusId(g.id); }}><b>{g.name}</b><small>{g.type === "Formula" ? `${g.edges.length} 条直接关系` : TYPE_LABELS[g.type]}</small></button>)}</div></section>
      {selected && <section className="focus-block"><div className="section-label">当前聚焦：{selected.name}</div><p className="small">此视图展示图谱中直接关系及每条边的属性与来源。具体条文正文若为空会原样保留，不补写。</p><div className="edge-stack">{out.map(edgeRow)}{incoming.map(edgeRow)}{!out.length && !incoming.length && <span className="small">无登记关系</span>}</div></section>}
      <section><div className="section-label">对象浏览</div><div className="kind-tabs">{[["formula", "方"], ["herb", "药"], ["feature", "证候 / 鉴别点"], ["pattern", "证候 Pattern"]].map(([k, label]) => <button key={k} className={kind === k ? "active" : ""} onClick={() => setKind(k)}>{label}</button>)}</div><div className="object-cloud">{list.map((n) => <span key={n.id} className={`node ${n.type.toLowerCase()}`} title={n.id}>{n.name}</span>)}</div></section>
    </div>
  </div>;
}

export default function App() {
  const owner = useRef(newOwner()).current;
  const [view, setView] = useState("chat");
  const [items, setItems] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState(null);
  const [graph, setGraph] = useState(null);
  const [selected, setSelected] = useState(null);
  const [pending, setPending] = useState(0);
  const endRef = useRef(null);

  useEffect(() => {
    api.health().then(setStatus).catch((e) => setError(e.message));
    api.agentHealth().then((h) => { if (h.graph) setGraph(h.graph); else api.health().then(() => {}); }).catch(() => {});
    api.list(owner).then(setItems).catch((e) => setError(e.message));
    api.reviewQueue(owner).then((q) => setPending(q.length)).catch(() => {});
  }, [owner]);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [messages, busy]);

  const refreshList = () => api.list(owner).then(setItems).catch(() => {});
  async function createConversation() {
    try { const c = await api.create(owner); setItems((old) => [c, ...old]); setActiveId(c.id); setMessages([]); setError(""); return c; } catch (e) { setError(e.message); return null; }
  }
  async function selectConversation(id) {
    setActiveId(id); setError("");
    try { setMessages(await api.messages(owner, id)); } catch (e) { setError(e.message); }
  }
  async function removeConversation(e, id) {
    e.stopPropagation();
    try { await api.remove(owner, id); if (id === activeId) { setActiveId(null); setMessages([]); } await refreshList(); } catch (err) { setError(err.message); }
  }
  async function ask() {
    const q = question.trim();
    if (!q || busy) return;
    setBusy(true); setError("");
    try {
      let id = activeId;
      let existed = Boolean(id);
      if (!id) { const c = await createConversation(); if (!c) return; id = c.id; }
      setQuestion("");
      const response = await api.ask(owner, id, q);
      const h = await api.agentHealth();
      if (h.graph) setGraph(h.graph);
      setMessages((old) => [...old, response.userMessage, response.message]);
      refreshList();
      setSelected(response.message.payload?.citations?.[0]?.id ?? null);
      if (response.message.payload?.answer === "无法确定" && !response.message.payload?.route?.match_source) setError("当前问题超出已收录的方证范围，未调用模型猜答。可尝试右侧 CQ 示例。");
    } catch (e) {
      setError(e.message);
      if (activeId) api.messages(owner, activeId).then(setMessages).catch(() => {});
    } finally { setBusy(false); }
  }
  function onKeyDown(e) { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); } }
  const conversationTitle = items.find((c) => c.id === activeId)?.title || "新会话";
  const lastAssistant = useMemo(() => {
    const m = [...messages].reverse().find((message) => message.role === "assistant");
    return m ? { ...(m.payload || {}), answer: m.content } : null;
  }, [messages]);
  const dbState = status?.database === "connected" ? "PostgreSQL 已连接" : status?.database === "disabled" ? "未启用持久化" : "持久化未连接";

  return <div className="shell">
    <header className="topbar"><div className="brand"><span className="seal">方</span><div><strong>经方研习</strong><small>DAO TRACE · 桂枝汤类方教学助手</small></div></div><nav><button className={view === "chat" ? "active" : ""} onClick={() => setView("chat")}>问答</button><button className={view === "graph" ? "active" : ""} onClick={() => setView("graph")}>知识图谱</button><button className={view === "memory" ? "active" : ""} onClick={() => setView("memory")}>记忆</button><button className={view === "review" ? "active" : ""} onClick={() => setView("review")}>审核台{pending > 0 && <span className="pending-dot">{pending}</span>}</button></nav><div className={`health ${status?.database === "connected" ? "ok" : ""}`}><i />{status ? dbState : "连接中"}</div></header>
    <div className="scope-banner"><span>范围</span> 仅限桂枝汤类方 · 古籍原文 · 原文剂量 · 教学用途<span className="safety">不诊断、不个体化开方</span></div>
    {error && <div className="error-banner" role="alert">{error}<button onClick={() => setError("")}>×</button></div>}
    {view === "graph" ? <GraphPanel graph={graph} /> : view === "memory" ? <MemoryPanel owner={owner} activeId={activeId} /> : view === "review" ? <ReviewDesk owner={owner} onRefreshPending={setPending} /> : <main className="workspace">
      <aside className="sidebar">
        <button className="new-btn" onClick={createConversation}>＋ 新建会话</button>
        <div className="section-label">我的会话 <small>{items.length}</small></div>
        <div className="history">{!items.length && <p className="small">还没有会话。提问即自动创建。</p>}{items.map((c) => <div key={c.id} role="button" tabIndex={0} className={`history-item ${activeId === c.id ? "active" : ""}`} onClick={() => selectConversation(c.id)} onKeyDown={(e) => { if (e.key === "Enter") selectConversation(c.id); }}><span>{c.title}</span><button aria-label="删除会话" onClick={(e) => removeConversation(e, c.id)}>×</button></div>)}</div>
        <div className="section-label examples-title">可以这样问</div>
        <div className="examples">{EXAMPLES.map(([id, q]) => <button key={id} onClick={() => setQuestion(q)} title={q}><span>{id}</span>{q.replace(/，原文剂量各是多少？$/, "…").slice(0, 18)}</button>)}</div>
        <div className="scope-note"><b>回答如何形成？</b><p>本体路由 → 白名单工具：图谱查询 / 向量 + BM25 + RRF 检索 → 按证据作答 → 校验 [n] 引用。</p><p>没有证据时回答「无法确定」，不调用 LLM；模型只可在有证据时改写。</p></div>
      </aside>
      <section className="conversation">
        <div className="conversation-head"><div><div className="section-label">当前讨论</div><h1>{conversationTitle}</h1></div><div className="version-pill">图谱 {graph?.version || "…"} · {graph ? `${graph.nodes.length} 概念 / ${graph.edges.length} 关系` : "加载中"}</div></div>
        <div className="thread">
          {!messages.length && <div className="welcome"><div className="stamp">证据为本</div><h2>先问原文，<br />再谈方证。</h2><p>从组成、加减、鉴别，到条文引用。每一条结论都带可回到图谱或古籍文本的编号引用。</p><div className="cue-grid">{EXAMPLES.slice(0, 4).map(([id, q]) => <button key={id} onClick={() => setQuestion(q)}><span>{id}</span>{q}</button>)}</div></div>}
          {messages.map((m) => m.role === "user" ? <div className="msg user" key={m.id}><div className="bubble"><span className="section-label">提问</span><p>{m.content}</p></div></div> : <div className="msg assistant" key={m.id}><div className="bubble"><div className="answer-meta"><span className="section-label">依据证据的回答</span>{m.payload?.clarification && <span className="clarify-tag">待澄清 {m.payload.clarification.formulas?.join(" / ")}</span>}{m.payload?.risk && <span className={`risk-chip ${String(m.payload.risk).toLowerCase()}`}>{m.payload.risk} · {m.payload.safety?.risk_name || "风险"}</span>}{m.payload?.paused && <span className="state paused">高风险暂停·待人工审核</span>}{m.payload?.reviewDecision && <span className={`state ${m.payload.reviewDecision.status === "published" ? "ok" : "blocked"}`}>{m.payload.reviewDecision.status === "published" ? "人工审核通过·已发布" : "人工审核驳回"}</span>}<span className={`check ${m.payload?.validation?.ok ? "ok" : "warn"}`}>{m.payload?.validation?.ok ? "引用校验通过" : "证据不足 / 边界"}</span></div><AnswerBody text={m.content} onCite={(n) => setSelected(n)} />{(m.payload?.guardrail_reasons || []).length > 0 && <ul className="reason-list"><li className="reason-head">{m.payload?.paused ? "护栏硬规则暂停理由：" : "护栏命中理由："}</li>{m.payload.guardrail_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}{m.payload?.reviewDecision && <div className="review-decision-note"><b>{m.payload.reviewDecision.reason}</b><span>审核人：{m.payload.reviewDecision.reviewer}{m.payload.reviewDecision.comment ? ` · ${m.payload.reviewDecision.comment}` : ""}</span></div>}<div className="answer-foot">{m.payload?.model_status || (m.payload?.llm_used ? "LLM 仅改写" : "未调用 LLM")} · {m.payload?.citations?.length || 0} 条引用 · 点击 [n] 查看证据</div></div></div>)}
          {busy && <div className="thinking"><i /><i /><i /><span>图谱与语料核验中…</span></div>}
          <div ref={endRef} />
        </div>
        <div className="composer-wrap"><div className="composer"><textarea rows="2" maxLength="500" value={question} onChange={(e) => setQuestion(e.target.value)} onKeyDown={onKeyDown} placeholder="例如：桂枝加葛根汤与葛根汤如何鉴别？" aria-label="输入问题" /><div><small>Enter 发送 · Shift+Enter 换行 · {question.length}/500</small><button disabled={busy || !question.trim()} onClick={ask}>{busy ? "查询中…" : "提问"}</button></div></div><p className="disclaimer">本工具仅提供方证教学与古籍原文对照，不适用于自我诊断、处方或替代专业医疗服务。</p></div>
      </section>
      <EvidencePanel data={lastAssistant} selected={selected} setSelected={setSelected} />
    </main>}
    <footer className="footer"><span>实体关系取自本体 · 原文依据来自活跃语料版本</span><span>{graph ? `SHACL: ${graph.shapes?.join(" · ")}` : ""}</span></footer>
  </div>;
}
