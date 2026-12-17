# OA-AssetLib：可复用清单（本体 · 智能体 · 评测资产）

> 本清单记录本项目可被同类「领域本体 + 教学/问答 Agent」直接复用的资产、复用方式与边界条件。参考仓库（OffshoreWindOnMAgent、TCMRxAgent）仅只读参考，未修改。

## 一、本体与知识库资产（ontology/）

| 资产 | 路径 | 内容 | 复用方式 | 注意事项 |
|---|---|---|---|---|
| 本体模式（TBox） | `ontology/ontology.ttl` | 类层级、关系定义 `RELATION_SPEC`、别名规则、SHACL 形状来源 | 复制后替换类/关系与 `:alias` 即可迁移到新领域 | 关系起止类型必须与 `ontology.py::RELATION_SPEC` 一致 |
| 知识实例（ABox） | `ontology/data.ttl` | 42 个概念、73 条关系（组成、加减、鉴别、主治、条文、禁忌、证候） | 新增候选关系走 `KnowledgeReview` 的 `pending → approved → effective`，不直接改 TTL | 每个关系必须有 `source` 原文定位；缺失即 `SAFE-RELATION` 拒收 |
| CQ 查询集 | `ontology/queries.rq` | 8 条 SPARQL，带 `# CQ-XX` 与 `# expect: N` | 用 `python cq.py` 做本体回归；新 CQ 按同一注释约定追加 | `expect` 行数与实体数量变化需同步更新 |
| SHACL 形状 | `ontology/shapes.ttl` + `ontology.py::generated_shapes` | 由关系契约自动导出 | 写入前 `assert_relation` / `add_relation` 拦截违规类型 | 生成逻辑与 `RELATION_SPEC` 单一来源 |
| 活跃语料 | `corpus/` + `agent/rag.py` | 8 部文档、4366 个分块，`doc_search` 仅使用活跃版本 `b459f1b36dda` | 替换语料后运行 `HybridRetriever().sync_db()` 同步 pgvector，旧版本自动置为非活跃 | 回答只摘录原文，不做现代剂量换算 |

## 二、规则与护栏资产

| 资产 | 路径 / 符号 | 复用点 | 复用方式 |
|---|---|---|---|
| 风险分级 L0–L3 | `ontology.py::RISK_LEVELS` | 全链路统一的处理语义（自动/提示/暂停审核/阻断） | 领域可按相同等级扩展 `handling` 文案 |
| 输入/输出/治理硬规则 | `ontology.py::SAFETY_RULES`、`OUTPUT_SAFETY_RULES`、`PRIVACY_RULES`、`safety_violations(stage=...)` | 每条违规返回 `rule / risk / action / reason / evidence`，天然可解释 | 迁移时替换正则与 `message/reason`，保留返回结构；`declarations` 参数可注入领域扩展规则 |
| 输入/输出闸门 | `agent/guardrails.py::check_input`、`check_output` | 统一风险报告（risk/action/paused/blocked/reasons）、PII 脱敏、引用编号越界检查 | 可直接作为任意 Agent 的 pre/post guard |
| 旧兼容边界 | `agent/guardrails.py::boundary`、`validate_answer`、`pii_redact` | 旧调用/测试平滑迁移 | 新代码优先用 `check_input/check_output` |

## 三、Agent 与记忆资产

| 资产 | 路径 / 符号 | 能力 | 复用方式 |
|---|---|---|---|
| 三层记忆门面 | `agent/memory.py::AgentMemory`（`SessionMemory` + `LongTermMemory` + `PgMemoryStore`） | 工作记忆槽位、逐轮脱敏记录、跨会话长期画像与 64 维哈希向量召回 | 直接实例化；`PgMemoryStore` 自动建表，DB 不可用退回进程内 |
| 澄清与追问 | `agent/agent.py::_clarify_answer`、`agent/agent.py` 中相近方先澄清“有汗/无汗”的分支 | 多轮澄清对继承、工作记忆槽位更新 | 新领域替换澄清点（如滑症/症状分型） |
| 图谱路由 + 白名单工具 | `agent/route.py`、`agent/tools.py`、`agent/kg.py` | 本体候选识别、关系词路由、工具契约校验、SPARQL/子图/扩展查询 | 工具参数与返回结构通用；只需换 `candidates()` 来源 |
| 检索与证据校验 | `agent/rag.py`、`agent/agent.py::_synthesize`、`_compositions`、`_formal_answer` | 活跃语料向量+BM25+RRF；事实稿只用图谱/原文，数字不得超出证据；无证据恰好返回「无法确定」 | 复用事实稿合成模板，替换查询关系 |
| LLM 表达改写 | `agent/agent.py::_express_and_reply`、`_express`（DeepSeek `deepseek-flash`，关闭思考） | 仅改写事实稿、保留原 `[n]` 引用编号集合、不新增事实；改写稿再过 `validate_answer`，失败退回事实稿并记 `model_status` | 默认 `LLM_EXPRESSION=auto`；未配置 key 或边界/阻断/暂停/无证据路径不调用 LLM，走离线事实稿 |

## 四、审核与治理资产

| 资产 | 路径 / 符号 | 能力 | 复用方式 |
|---|---|---|---|
| 候选审查 | `agent/review.py::KnowledgeReview`（`propose / review_candidate / activate / effective_knowledge`） | `pending → approved/rejected → effective`；评审人≠提案人；批准后可显式生效 | 新领域只需提供 `RELATION_SPEC` 与 payload 结构 |
| 本体版本评审 | `agent/review.py`（`propose_version / submit_version / review_version / publish_version`） | `draft → in_review → effective → deprecated`，发布写 TTL 快照摘要 | 版本变更记录直接沿用 |
| 高风险问答暂停队列 | `agent/review.py`（`review_queue` 表、`add_queue_item / act_on_queue_item / activate_queue_item`） | L2 暂停入队、驳回必填理由、修改稿过输出护栏、批准后显式发布替换原会话消息 | 队列与规则解耦，可接任意 L2 规则 |
| 后台代理与 UI | `backend/src/app.js`（`/api/review-queue`、`/api/review/*`、`/api/memory/*`）、`frontend/src/App.jsx`（「记忆」「审核台」视图） | 审核台/记忆面板与演示身份校验 | 需接入真实认证后再用于生产 |

## 五、评测资产

| 资产 | 路径 | 用途 | 复用方式 |
|---|---|---|---|
| 黄金集 | `eval/golden.jsonl` | 19 题六类题型（CQ 8、多轮记忆 2、越界 2、注入 2、安全 3、无答案 2） | 按同样 JSONL 字段格式追加新题；字段语义见 `eval/run_eval.py` 文档字符串 |
| 评测运行器 | `eval/run_eval.py` | 逐题验收并生成 Markdown 报告，支持 `--min-pass-rate` 门禁 | 可直接用于 CI；换 Agent 只需替换构造 `DAAgent` 处 |
| 评测报告 | `eval/result.md` | 达标率、分类达标率、逐题结果与失败原因 | 每次运行覆盖生成 |
| 已核实问答样本 | `eval/cited_qa.json` | 真实 Node→Python→PostgreSQL 链路样本 | 作为回归对照 |

## 六、复用约束（不要直接复制的部分）

- `config.env` 含本地内部密钥，不纳入资产库，仅通过 `config.env.example` 分发占位模板。
- `vendor`/参考仓库（OffshoreWindOnMAgent、TCMRxAgent）只作参考，未修改。
- 审核台页面上的“提案人/审核人”是演示身份，不是强认证；生产接入前需替换为真实登录态。
