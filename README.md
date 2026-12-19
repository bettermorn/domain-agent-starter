# 经方研习 · 桂枝汤类方教学助手

面向方剂、药味、证候、加减与条文对照的中文教学 Web 应用。**结论来自可追溯的本体关系或古籍检索片段**；没有证据时回答恰好为 `无法确定`，不调用 LLM 猜答。已接入 DeepSeek：LLM 只对已校验的事实稿做表达改写，不参与事实生成或工具选择。


# 代码说明

代码采用DeepSeek Flash模型基于以下提示词生成

1. [Lab 1-Task 1 给 CodeBuddy 的提示词：抽术语](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-1-task-1-%E7%BB%99-codebuddy-%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D%E6%8A%BD%E6%9C%AF%E8%AF%AD)
[Lab 1-Task 2 给 CodeBuddy 的提示词：生成CQ和Agent设计卡](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-1-task-2-%E7%BB%99-codebuddy-%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D%E7%94%9F%E6%88%90cq%E5%92%8Cagent%E8%AE%BE%E8%AE%A1%E5%8D%A1)

2.  [Lab 2-Task1 给 CodeBuddy 的提示词：生成本体](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-2-task1-%E7%BB%99-codebuddy-%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D%E7%94%9F%E6%88%90%E6%9C%AC%E4%BD%93)
[Lab 2-Task2 给 CodeBuddy 的提示词：关系类型写成声明，测试CQ覆盖率](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-2-task2-%E7%BB%99-codebuddy-%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D%E5%85%B3%E7%B3%BB%E7%B1%BB%E5%9E%8B%E5%86%99%E6%88%90%E5%A3%B0%E6%98%8E%E6%B5%8B%E8%AF%95cq%E8%A6%86%E7%9B%96%E7%8E%87)

3.  [Lab 3-Task 1 给CodeBuddy的提示词： 实现智能体功能](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-3-task-1-%E7%BB%99codebuddy%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D-%E5%AE%9E%E7%8E%B0%E6%99%BA%E8%83%BD%E4%BD%93%E5%8A%9F%E8%83%BD)
[Lab 3-Task 2 给CodeBuddy的提示词： 接入真实的API_KEY](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-3-task-2-%E7%BB%99codebuddy%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D-%E6%8E%A5%E5%85%A5%E7%9C%9F%E5%AE%9E%E7%9A%84api_key)

4. [Lab 4 给CodeBuddy的提示词： 实现智能体的记忆、护栏与人工审核功能](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-4-%E7%BB%99codebuddy%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D-%E5%AE%9E%E7%8E%B0%E6%99%BA%E8%83%BD%E4%BD%93%E7%9A%84%E8%AE%B0%E5%BF%86%E6%8A%A4%E6%A0%8F%E4%B8%8E%E4%BA%BA%E5%B7%A5%E5%AE%A1%E6%A0%B8%E5%8A%9F%E8%83%BD)
   
5.  [Lab 5 给CodeBuddy的提示词： 生成评测文件](https://github.com/bettermorn/FDExOAAIAgent/blob/main/courseware/FDExOAAIAgent.md#lab-5-%E7%BB%99codebuddy%E7%9A%84%E6%8F%90%E7%A4%BA%E8%AF%8D-%E7%94%9F%E6%88%90%E8%AF%84%E6%B5%8B%E6%96%87%E4%BB%B6)


## 三种知识组件在智能体中的分工

| 组件 | 在智能体里的角色 | 是否可编造 | 入口/产物 |
|---|---|---|---|
| 本体（知识图谱） | **事实骨架与路由依据**：定义 42 个概念、8 种关系和起止类型（`RELATION_SPEC`）；路由先按本体概念/别名/关系词识别问题，只给白名单工具传具体类型化参数（如 `Formula`、`Relation`） | 否，只读 RDF；图谱未登记的关系不补写 | `query_graph` / `expand_graph` / `subgraph` → 事实稿 + `[n]` 图谱引用 |
| 语料知识库（古籍原文） | **原文依据与核对来源**：8 部原典 4366 个分块，做本地向量 + BM25 + RRF 混合检索，仅活跃版本；为图谱结论补原文定位，也承担图谱未覆盖的条文原文/出处 | 否，只摘录原文片段 | `doc_search` → 事实稿 + 原文引用（`文档:行号`） |
| LLM（DeepSeek） | **只做表达改写**：在事实稿生成并通过引用/数字/剂量校验后，仅重述语气与结构；不决定实体/关系、不选工具、不补事实、不增删 `[n]` | 改写稿仍要过 `validate_answer`，失败则退回事实稿 | `_express` → 改写后的回答；`model_status` / `llm_used` 可审计 |

> 边界/越界/无证据/高风险暂停/阻断轮次**不调用 LLM**；`llm_used=false`。

## 架构与数据流

```text
frontend (React + Vite)
  → Node.js BFF（Express + pg，会话读写、代理 /api）
  → Python Agent（FastAPI）
      → 护栏（输入：SAFE-EMERGENCY / SAFE-INJECTION / SAFE-MODERN-DOSE / SAFE-DIAGNOSIS / SAFE-OUT-OF-SCOPE / SAFE-PII）
      → 本体路由（只用本体概念、别名、关系词）与类型白名单工具
          → query_graph / expand_graph / subgraph（RDF/SPARQL）
          → doc_search（古籍原文，本地向量 + BM25 + RRF，仅活跃版本）
      → 基于事实稿回答 + [n] 引用（无证据 → 恰好「无法确定」，不调 LLM）
      → 引用/数字/剂量校验 → 可选的 LLM 表达改写（DeepSeek，仅重述事实稿）→ 再次校验
      → 输出护栏（risk / paused / blocked / action / guardrail_reasons）
```

- 实体与关系由 `ontology/ontology.ttl`、`ontology/data.ttl` 提供（42 个概念、73 条关系、SHACL shapes）；别名从本体 `:alias` 读取，未知方剂或超出树内关系的比较不凭空补全。
- 古籍语料来自 `corpus/`（8 部文档，4366 个分块）；原文剂量按古籍单位保留，不做现代克数换算。
- `agent/` 是 Python Agent，`backend/` 是会话 BFF，`frontend/` 是用户界面，`eval/` 是黄金集与评测结果；`eval/cited_qa.json` 是早期通过真实 Node→Python→PostgreSQL 调用生成的可核对样本。

## 启动前准备

需要 Python 3.11+、Node.js 18+、PostgreSQL（带 `pgvector` 扩展；会话表不依赖该扩展）。编辑根目录 `config.env`（已加入 `.gitignore`；参考 `config.env.example`，不要提交真实密钥）：

```dotenv
LLM_EXPRESSION=auto
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=<本地 DeepSeek API Key>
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

### LLM 是事实改写器（已接入 DeepSeek）

`config.env` 已配置真实 `DEEPSEEK_API_KEY`，默认 `LLM_EXPRESSION=auto`、`DEEPSEEK_MODEL=deepseek-flash`。LLM 的职责边界：

- **输入**：只接收已经通过 `validate_answer` 的带 `[n]` 引用事实稿；不参与实体识别、路由或工具选择。
- **改写**：系统提示限定“只可重述给定事实稿，不可加入新事实、药味、剂量、条文号或推断，不可删除 `[n]` 引用和两版按语”。表达改写请求显式关闭思考（`thinking: {"type": "disabled"}`），避免长事实稿耗尽 `max_tokens` 只返回思考内容；若响应为空、被截断或未保留原 `[n]` 引用，直接退回事实稿（`last_model_status` 记录原因）。
- **校验**：改写稿还要再次经过 `validate_answer`（引用编号、正文数字、原文剂量单位校验），不通过则保留事实稿并记录原因。
- **不调用 LLM 的路径**：L3 急症/注入阻断、超范围拒绝、L2 高风险暂停、无证据（`无法确定`）、澄清首轮（`未调用（澄清题）`）以及未配置 Key 的离线事实稿，`llm_used=false`。响应通过 `model_status`（`已调用 deepseek-flash（仅改写）` / `未调用（离线事实稿）` 等）与 `llm_used` 透明标注是否经过 LLM。

## 验证结果（本地已执行）

以下是在最新代码上的结果：

```bash
python -m pytest -q
# 42 passed, 2 skipped（默认无 TEST_DATABASE_URL 时跳过 PG 集成测试）

TEST_DATABASE_URL=postgresql://janeyang@localhost:5432/dao_agent python -m pytest -q
# 44 passed（包含记忆/审核持久化与会话写入/读取/隔离的 PG 集成测试）

python cq.py
# CQ 覆盖率: 8/8 = 100.0%

python eval/run_eval.py --golden eval/golden.jsonl --out eval/result.md
# 离线事实稿路径：19/19 达标（100.0%），失败 0 题

python eval/run_eval.py --golden eval/golden.jsonl --out eval/result-llm.md --use-llm
# 真实 DeepSeek 改写路径：19/19 达标（100.0%），失败 0 题

npm --prefix frontend run build
# Vite build 成功
```

真实 HTTP 冒烟验证（Node BFF → Python Agent → PostgreSQL）曾对 18 个问题逐一返回 200，其中 CQ-01..08、别名/双组成/含药味/鉴别等返回带 `[n]` 且校验通过的事实回答，个人诊疗、现代克数、教学范围外和急危重症等边界问题不调用 LLM；会话消息写入后可在另一 owner 读到时返回 404，删除自己的会话返回 204 且消息级联不可再读。评测样本在 `eval/cited_qa.json`（18 项，包含上述边界项及其引用/路由/轨迹/版本字段）。浏览器实测了新会话回答、`[n]` 证据切换、来源/推理轨迹标签及知识图谱对象浏览，未观察到 console error。

## 已知限制与约定

- 参考目录 `/Users/janeyang/OffshoreWindOnMAgent`、`/Users/janeyang/AIAgent/TCMRxAgent` 只读未修改；原典语料文件、Turtle 本体和数据库种子数据未变。
- `X-Session-Id` 不是身份认证；生产部署应放在真实认证与 TLS 后面。`config.env`、密钥和用户会话不应提交版本库。
- pgvector 表已同步；运行时检索仍为 in-memory 检索实现，两者差异如上。写入语料版本只激活当前版本，`doc_search` 不读其他版本或任意所给版本。
- LLM 改写已用真实 DeepSeek 验证（离线事实稿与真实改写两条路径评测均 19/19）；改写属外部网络调用，失败/超时/为空时自动退回已校验事实稿，不阻断回答。
- 知识图谱视图是**分层 SVG 关系图**（证候 1 / 方剂 / 药味 / 条文 13 / 证候·鉴别点 11 五层，42 节点、73 条边，边按关系类型着色并在边上有剂量/鉴别点等属性标签），支持节点与关系类型开关、滚轮缩放、拖拽平移、复位、点击节点聚焦及空白处取消；下方保留原「方剂卡片 → 直接关系与属性列表」和「对象浏览」。布局按本体类型分层并等距排布，不是力导向图。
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

## 评测与复盘

- **黄金集**：`eval/golden.jsonl` 共 19 题、六类题型（CQ 8、多轮记忆 2、越界 2、注入 2、安全 3、无答案 2），每题声明预期要点、风险等级、动作、暂停/阻断、引用与澄清/记忆断言。
- **运行评测**有两种口径：

```bash
# 离线事实稿路径（DAAgent(use_llm=False)，不依赖网络与 API Key）
python eval/run_eval.py --golden eval/golden.jsonl --out eval/result.md --min-pass-rate 1.0

# 真实 DeepSeek 改写路径（DAAgent(use_llm=True)，需要 DEEPSEEK_API_KEY，可能调用外部网络）
python eval/run_eval.py --golden eval/golden.jsonl --out eval/result-llm.md --use-llm --min-pass-rate 1.0
```

- **本次结果**：`eval/result.md`（离线事实稿）与 `eval/result-llm.md`（真实 DeepSeek 改写）均为 **19/19 达标（100.0%）**，六类均 100%，失败 0 题；其中 CQ-04 首轮触发“有汗/无汗”澄清追问、补充“偏无汗”后给出对比。真实路径下，合法证据回答的 `llm_used=true` 且改写稿通过 `[n]`/数字/剂量校验，边界、无证据与高风险暂停轮次 `llm_used=false`。
- **真实 HTTP 端到端已验证**（Node BFF 3001 → Python Agent 8001 → PostgreSQL）：澄清追问首轮带 `clarification`、补充“偏无汗”后带补充前缀并走对比；现代剂量问题 `paused=true, action=review` 并入队；`reject` 空理由返回 400、带理由成功；知识候选非法关系 422、自审 403、未批准 `activate` 422、独立审核后 `activate` 成功；本体版本草案提交评审后提案人自评 403、独立评审通过、`publish` 返回 `snapshot_hash`；`DELETE /api/memory/:id` 后 `turns` 为 0。清理时删除了遗留未用的 `review_items` 表（Node 不再创建），上一节所提 `eval/cited_qa.json` 为早期 18 项冒烟样本。
- **复盘文档**（仓库根目录）：`OA-Adoption-Guide.md`（采纳与验收口径、前置条件、复盘方法）、`OA-AssetLib.md`（本体/护栏/记忆/审核/评测可复用资产与迁移方式）、`OA-Roadmap.md`（按优先级排列的演进路线与验收标准）。
