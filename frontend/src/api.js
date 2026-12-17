async function request(url, options = {}) {
  const response = await fetch(url, options);
  let body = null;
  try { body = await response.json(); } catch { /* no response body */ }
  if (!response.ok) throw new Error(body?.detail || `请求失败（${response.status}）`);
  return body;
}

export function newOwner() {
  const initial = globalThis.crypto?.randomUUID?.() || String(Date.now());
  if (!sessionStorage.getItem("dao-owner")) sessionStorage.setItem("dao-owner", initial);
  return sessionStorage.getItem("dao-owner");
}

export const api = {
  health: () => request("/api/health"),
  agentHealth: () => request("/api/agent/health"),
  list: (owner) => request("/api/conversations", { headers: { "X-Session-Id": owner } }).then((x) => x.items),
  create: (owner, title = "新会话") => request("/api/conversations", { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify({ title }) }),
  messages: (owner, id) => request(`/api/conversations/${id}/messages`, { headers: { "X-Session-Id": owner } }).then((x) => x.items),
  remove: (owner, id) => request(`/api/conversations/${id}`, { method: "DELETE", headers: { "X-Session-Id": owner } }),
  async ask(owner, id, question) {
    const x = await request(`/api/conversations/${id}/ask`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify({ question }) });
    return x;
  },
  guardrailCatalog: () => request("/api/guardrails/catalog"),
  checkGuardrail: (stage, text) => request("/api/guardrails/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ stage, text }) }),
  memory: (owner, sessionId) => request(`/api/memory/${encodeURIComponent(sessionId)}`, { headers: { "X-Session-Id": owner } }),
  memoryRecall: (owner, sessionId, q) => request(`/api/memory/${encodeURIComponent(sessionId)}/recall?q=${encodeURIComponent(q || "")}`, { headers: { "X-Session-Id": owner } }),
  clearMemory: (owner, sessionId) => request(`/api/memory/${encodeURIComponent(sessionId)}`, { method: "DELETE", headers: { "X-Session-Id": owner } }),
  forgetProfile: (owner) => request(`/api/memory/profile/${encodeURIComponent(owner)}`, { method: "DELETE" }),
  reviewQueue: (owner) => request("/api/review-queue", { headers: { "X-Session-Id": owner } }).then((x) => x.items || []),
  reviewQueueAction: (owner, id, action, body) => request(`/api/review-queue/${id}/${action}`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify(body) }),
  candidates: (owner, status = "") => request(`/api/review/candidates${status ? `?status=${status}` : ""}`, { headers: { "X-Session-Id": owner } }).then((x) => x.items || []),
  proposeCandidate: (owner, payload) => request("/api/review/candidates", { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify(payload) }),
  reviewCandidate: (owner, id, body) => request(`/api/review/candidates/${id}/review`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify(body) }),
  activateCandidate: (owner, id) => request(`/api/review/candidates/${id}/activate`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify({}) }),
  versions: (owner) => request("/api/review/ontology-versions", { headers: { "X-Session-Id": owner } }).then((x) => x.items || []),
  proposeVersion: (owner, body) => request("/api/review/ontology-versions", { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify(body) }),
  submitVersion: (owner, version) => request(`/api/review/ontology-versions/${encodeURIComponent(version)}/submit`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify({}) }),
  reviewVersion: (owner, version, body) => request(`/api/review/ontology-versions/${encodeURIComponent(version)}/review`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify(body) }),
  publishVersion: (owner, version) => request(`/api/review/ontology-versions/${encodeURIComponent(version)}/publish`, { method: "POST", headers: { "Content-Type": "application/json", "X-Session-Id": owner }, body: JSON.stringify({}) }),
};
