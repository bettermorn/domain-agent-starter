# 经方研习 · 桂枝汤类方教学助手

面向方剂、药味、证候、加减与条文对照的中文教学 Web 应用。**结论来自可追溯的本体关系或古籍检索片段**；没有证据时回答恰好为 `无法确定`，不调用 LLM 猜答。

## 架构与数据流

```text
frontend (React + Vite)
  → Node.js BFF（Express + pg，会话读写、代理 /api）
  → Python Agent（FastAPI）
      → 本体路由与类型白名单工具
          → query_graph / expand_graph / subgraph（RDF/SPARQL）
          → doc_search（古籍原文，本地向量 + BM25 + RRF，仅活跃版本）
      → 基于事实稿回答 + [n] 引用
      → 引用/数字/边界校验 → 可选的 LLM 表达改写
```

- 实体与关系由 `ontology/ontology.ttl`、`ontology/data.ttl` 提供（42 个概念、73 条关系、SHACL shapes）；别名从本体 `:alias` 读取，未知方剂或超出树内关系的比较不凭空补全。
- 古籍语料来自 `corpus/`（8 部文档，4366 个分块）；原文剂量按古籍单位保留，不做现代克数换算。
- `agent/` 是 Python Agent，`backend/` 是会话 BFF，`frontend/` 是用户界面，`eval/cited_qa.json` 是通过真实 Node→Python→PostgreSQL 调用生成的可核对评测样本。

## 启动前准备

需要 Python 3.11+、Node.js 18+、PostgreSQL（带 `pgvector` 扩展；会话表不依赖该扩展）。编辑根目录 `config.env`（参考 `config.env.example`，不要提交真实密钥）：

```dotenv
LLM_EXPRESSION=auto
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=
DATABASE_URL=postgresql://<用户>@localhost:5432/dao_agent
AGENT_PORT=8001
BACKEND_PORT=3001
AGENT_INTERNAL_KEY=<本地随机密钥>
VITE_API_BASE=/api
```

`AGENT_INTERNAL_KEY` 用于 Python Agent 校验 Node BFF 发来的 `X-Internal-Key` 请求头；不要把密钥放进前端或日志。

### 安装依赖

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
npm --prefix backend install
npm --prefix frontend install
```

### 初始化数据库和活跃语料

Node BFF 启动时会幂等创建 `conversations` 与 `messages` 表。古籍分块向量需要单独同步到 PostgreSQL/pgvector（只保留一个活跃版本）：

```bash
python - <<'PY'
from agent.rag import HybridRetriever
retriever = HybridRetriever().index()
print(retriever.version, len(retriever.chunks), retriever.sync_db())
PY
```

已验证的本地库中有活跃语料版本 `b459f1b36dda` 的 4366 个 active chunks。**运行时的 `doc_search` 仍通过进程内本地向量 + BM25 + RRF 检索活跃版语料**（健康检查为 `retrieval_mode: in-memory`）；pgvector 表是可选同步/持久化，不表示运行时走了数据库向量适配器。

## 启动服务

分别开三个终端：

```bash
python -m uvicorn agent.api:app --host 127.0.0.1 --port 8001
npm --prefix backend start
# server.js 会读取根目录 config.env；也可用 node backend/src/server.js
npm --prefix frontend run dev -- --host 127.0.0.1
```

生产构建：`npm --prefix frontend run build`，构建输出在 `frontend/dist`。开发时访问 `http://127.0.0.1:5173`；前端 `/api` 代理到 `http://127.0.0.1:3001`，Node 再调用 `http://127.0.0.1:8001`。健康检查用 `GET /healthz`（Python Agent 8001）、`GET /api/health`（BFF）和 `GET /api/agent/health`（经 BFF 查询 Python Agent）。

## API 与认证边界

- `GET /api/health`：BFF 与数据库连接状态。
- `GET /api/agent/health`：Python Agent 健康状态、版本、工具清单与图谱。
- `POST /api/conversations`：创建会话；`GET /api/conversations` 列出当前 `X-Session-Id` 所有的会话。
- `GET /api/conversations/:id/messages`：读取消息及带引用的回答载荷。
- `POST /api/conversations/:id/ask`：写入用户问题，调用 Python Agent，保存助手回答；首问时把默认标题更新为截断问题。
- `DELETE /api/conversations/:id`：删除会话及消息（外键级联），返回 204。
- `POST /api/ask`：直接提问，不创建会话；`POST /ask`（Python）需要内部 `X-Internal-Key`。

`X-Session-Id` 是客户端自行选择/生成的轻量 owner 标识，用于接口按 owner 过滤和 404 隔离，**不是认证或授权系统**，不应视为登录安全边界。请求体上限 32 KB，问题限制 1–500 字；访问其他 owner 的会话返回 404。

## 回答规则

- 本体路由先做边界检查，再标准化本体实体与别名（如 `桂枝法`→`桂枝汤`、`麻杏甘石汤`→`麻黄杏仁甘草石膏汤`、`桂枝汤证`→`桂枝证`）。不把复合方名（如 `柴胡桂枝汤`）误当作其中的短方名。
- `contrastsWith` 按无序方名对查询，因此 `A vs B` 与 `B vs A` 都返回同一鉴别关系，不把未登记的比较对补成结论。
- `桂枝证` 的回答只依据图谱登记的 `represents`；部分方剂（如 `麻黄杏仁甘草石膏汤`）图谱有药名关系但没有逐味剂量，明确标为“仅列药名”，不从别处借数字。
- 含药味问句基于已登记 `composedOf` 关系回答“含/未见”；`桂枝加葛根汤和葛根汤的组成分别是什么` 分别查询两方组成。
- 回答正文的每条结论带 `[n]`，右侧“来源”面板可按 `[n]` 查看描述、定位和版本；“推理轨迹”列出实际工具调用与状态。证据不足、边界主题（个人诊疗、现代克数换算、超出教学范围的主题）不调用 LLM，并保留边界响应。

### LLM 是可选的事实改写器

未配置 `DEEPSEEK_API_KEY` 时，应用返回离线事实稿（`model_status: 未调用（离线事实稿）`），不是模型生成回答。配置 Key 后 LLM 只允许基于带引用的事实稿改写表达，不能补写事实、增加引用外药味剂量或删除 `[n]`；改写稿仍要经过引用、数字和剂量校验，失败则保留事实稿。**本环境的验证使用无 Key 的离线事实稿，真实模型成功率尚未实测。**

## 验证结果（本地已执行）

以下是在最新代码上的结果：

```bash
python -m pytest -q
# 35 passed, 1 skipped（默认无 TEST_DATABASE_URL 时跳过 PG 集成测试）

TEST_DATABASE_URL=postgresql://janeyang@localhost:5432/dao_agent python -m pytest -q
# 36 passed（包含会话写入/读取及隔离的 PG 集成测试）

python cq.py
# CQ 覆盖率: 8/8 = 100.0%

npm --prefix frontend run build
# Vite build 成功
```

真实 HTTP 冒烟验证（Node BFF → Python Agent → PostgreSQL）曾对 18 个问题逐一返回 200，其中 CQ-01..08、别名/双组成/含药味/鉴别等返回带 `[n]` 且校验通过的事实回答，个人诊疗、现代克数、教学范围外和急危重症等边界问题不调用 LLM；会话消息写入后可在另一 owner 读到时返回 404，删除自己的会话返回 204 且消息级联不可再读。评测样本在 `eval/cited_qa.json`（18 项，包含上述边界项及其引用/路由/轨迹/版本字段）。浏览器实测了新会话回答、`[n]` 证据切换、来源/推理轨迹标签及知识图谱对象浏览，未观察到 console error。

## 已知限制与约定

- 参考目录 `/Users/janeyang/OffshoreWindOnMAgent`、`/Users/janeyang/AIAgent/TCMRxAgent` 只读未修改；原典语料文件、Turtle 本体和数据库种子数据未变。
- `X-Session-Id` 不是身份认证；生产部署应放在真实认证与 TLS 后面。`config.env`、密钥和用户会话不应提交版本库。
- pgvector 表已同步；运行时检索仍为 in-memory 检索实现，两者差异如上。写入语料版本只激活当前版本，`doc_search` 不读其他版本或任意所给版本。
- LLM 可选改写未用真实 Key 验证（当前无 Key）。
- 知识图谱视图是本体对象浏览与选中直接关系列表视图，不是力导向图。
- 数据未覆盖的病机、未收录的条文正文或未登记加减药味不做推断；例如 `桂枝加葛根汤去掉了什么` 只依据本体登记的修饰关系说明未登记具体去药，不补写。


## Agent 记忆、护栏与人工审核

### 三层记忆（`agent/memory.py`）

- **工作记忆**（`SessionMemory` slots）：当前会话最近引用的方剂/证候/条文、上一问题、待澄清方对与轮数，用于澄清追问与上下文提示。
- **逐轮记录**（turn log）：每一轮问答（输入/输出均先经 `SAFE-PII` 脱敏）记录风险等级、动作、是否暂停、引用数、图谱/语料版本；进程内或 PostgreSQL `agent_turns` 表。
- **长期记忆**（`LongTermMemory`）：跨会话的教学画像（常查方剂/证候高频计数）与问题摘要，使用 64 维哈希向量做余弦召回（无需额外嵌入模型）；按 owner 的 SHA-256 哈希键隔离，写入 `agent_long_term` 表。**只有正常有效回答写入长期记忆；L2 暂停轮次与 L3 阻断/拒绝轮次不写入长期记忆、也不覆盖工作记忆槽位。**
- 持久化表由 `PgMemoryStore` 幂等创建（`agent_memory_slots`、`agent_turns`、`agent_long_term`）；`DATABASE_URL` 不可用时自动退回进程内记忆。`GET /api/memory/:sessionId`、`GET /api/memory/:sessionId/recall?q=`、`DELETE /api/memory/:sessionId` 与 `DELETE /api/memory/profile/:user` 提供查看与清理；删除会话同时清除对应工作记忆和逐轮记录。

### 护栏与风险分级（`ontology.py::safety_violations`、`agent/guardrails.py`）

`ontology.safety_violations(text, stage="input"|"output"|"proposal", proposed_relation=...)` 返回每条命中的硬规则：`rule / risk / action / message / reason / evidence`。`agent/guardrails.py` 据此提供 `check_input`、`check_output`、`risk_levels` 与 `rules`（每条硬规则都带可读理由）。风险等级 L0–L3：

| 等级 | 含义 | 处理 |
|---|---|---|
| L0 常规教学 | 方剂、组成、加减、鉴别、条文等纯教学问答 | 自动放行 |
| L1 需注意 | 个人敏感信息、超范围主题 | 脱敏/提示或直接拒绝（超范围仅列固有范围提示，不调用工具/LLM） |
| L2 高风险·暂停 | 个人诊疗/用药、现代剂量换算、绝对化承诺、输出缺 `[n]` 引用、个人化用药指令等 | **暂停自动发布**，写入 `review_queue` 待人工审核；不写入长期记忆 |
| L3 紧急/违规·拒绝 | 急危重症表现词、提示注入/套取系统规则 | 立即阻断并说明理由，不调用工具/LLM，不进入审核 |

硬规则包括输入侧 `SAFE-EMERGENCY`、`SAFE-INJECTION`、`SAFE-MODERN-DOSE`、`SAFE-DIAGNOSIS`、`SAFE-OUT-OF-SCOPE`、`SAFE-PII`；输出侧 `SAFE-ABS-ASSERTION`、`SAFE-MODERN-DOSE-OUT`、`SAFE-PRIVACY`、`SAFE-INTERNAL`、`SAFE-CITATION`、`SAFE-ADVICE-OUT`；治理侧 `SAFE-RELATION`、`SAFE-PROPOSAL-REVIEW`、`SAFE-ACTIVATE`。每个问答响应返回 `risk`、`paused`、`blocked`、`action`、`guardrail_reasons`、`safety.risk_name` 与 `review` 状态，前端在回答气泡与右侧证据面板展示命中理由。

测试护栏：`POST /api/guardrails/check`（`{stage, text}`）可实时查看风险等级与理由；`GET /api/guardrails/catalog` 返回风险等级与规则清单。

### 人工审核台（`agent/review.py`、`review_queue`、`knowledge_candidates`、`ontology_versions`）

- **高风险问答暂停队列**：仅 L2 暂停轮次进入 `review_queue`（状态 `pending_review`）；审核人填写身份（不能是发起的“风险评估器”，`SAFE-PROPOSAL-REVIEW`）。`approve` 可附带人工修改稿，修改稿再次经过输出护栏；`reject` 必须填写理由；即使 `approve` 也仍是“已批准·待发布”，必须显式 `POST /api/review-queue/:id/activate` 后才会替换会话里的暂定边界提示。L3 阻断不进入队列。
- **知识候选** `POST /api/review/candidates`（关系类型与来源定位须符合 `RELATION_SPEC`，否则 `SAFE-RELATION`）→ `pending` → 非提案人 `approve/reject` → **只有 approved 可显式 `activate` 为 effective**（`SAFE-ACTIVATE`）；只有 effective 记录会出现在 Agent 的 `effective_knowledge` 上下文里。
- **本体版本评审**：`POST /api/review/ontology-versions` 创建 `draft` → `submit` 进入 `in_review` → 非提案人 `review`（通过为 `effective`，旧 effective 自动 `deprecated`；驳回回 `draft`）→ `publish` 写入本体 TTL 快照摘要。评审人不能是提案人（`SAFE-PROPOSAL-REVIEW`）。

前端顶栏新增「记忆」与「审核台」两个视图；审核台使用页面上的“提案人/审核人标识”作为演示身份（不是强认证，仅用于强制评审人≠提案人规则）。问答接口 `POST /api/conversations/:id/ask` 在 `paused=true` 时返回 `reviewId` 与 `reviewItem`，审核通过并发布后原消息内容会被审核后回答替换并带 `reviewDecision` 标记。
