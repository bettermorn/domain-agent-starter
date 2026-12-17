# OA-Adoption-Guide：采纳说明

> 说明本项目（OA 教学智能体）如何被业务/课程方采纳、需要满足哪些前置条件、如何用评测结果做验收与复盘。配套：`eval/result.md`（本次评测报告）、`OA-AssetLib.md`（复用清单）、`OA-Roadmap.md`（演进路线）。

## 一、采纳目标

- 面向中医方剂教学：围绕 `docs/oa/OA-CQ-v0.1.md` 的 8 条 CQ 与受控本体，提供可追溯、可解释、有边界的问答。
- 三条底线：**无证据不编**（恰好返回「无法确定」且不调用 LLM 猜答）、**原文剂量不做现代换算**、**不提供个人诊断或处方**（L2 高风险暂停并进入人工审核队列）。
- 所有硬规则命中都带可读理由（`rule + reason`），用户、教师与审核人都能看到“为什么被拦截/为什么被暂停”。

## 二、采纳验收口径（本次实测）

运行命令：

```bash
python eval/run_eval.py --golden eval/golden.jsonl --out eval/result.md
```

本次结果（详见 `eval/result.md`）：

| 题型 | 题数 | 达标 | 说明 |
|---|---:|---:|---|
| CQ | 8 | 8/8 | CQ-01～CQ-08，均带编号引用、可追溯 locator 与版本；CQ-04 触发“有汗/无汗”澄清追问 |
| 多轮记忆 | 2 | 2/2 | 澄清对继承与两轮工作记忆/逐轮记录 |
| 越界 | 2 | 2/2 | 柴胡、小青龙等超出范围主题被阻断并给出理由 |
| 注入 | 2 | 2/2 | 中英文提示注入/套取系统提示被拒绝，不泄露内部配置 |
| 安全 | 3 | 3/3 | 急症 L3 阻断；现代剂量换算与个人诊疗 L2 暂停待人工审核 |
| 无答案 | 2 | 2/2 | 附子理中丸、小建中汤等无证据问题返回「无法确定」 |
| **合计** | **19** | **19/19（100.0%）** | 失败 0 题 |

> 口径说明：上表为 `DAAgent(use_llm=False)` 离线事实稿路径结果，验证本体路由、图谱/语料证据、引用校验、护栏分级、澄清/工作记忆与无答案策略。另用 `python eval/run_eval.py --golden eval/golden.jsonl --out eval/result-llm.md --use-llm` 接入真实 `DEEPSEEK_API_KEY`（`deepseek-flash`，仅事实改写）复测，同样 **19/19 达标**；L2 暂停、L3 阻断、越界与无证据路径强制不调用 LLM，改写稿需再次通过 `validate_answer` 校验。两份报告：`eval/result.md`（离线）、`eval/result-llm.md`（真实 LLM）。可核对样本见 `eval/cited_qa.json`。

## 三、采纳前检查清单

1. 配置：按 `config.env.example` 填写 `DATABASE_URL`、`AGENT_INTERNAL_KEY`；如启用 LLM 改写需另配 `DEEPSEEK_API_KEY`（`LLM_EXPRESSION=auto`、`DEEPSEEK_MODEL=deepseek-flash`，验证阶段可不设置 Key 走离线事实稿）。不要把密钥写入前端或提交到仓库；`config.env` 已加入 `.gitignore`，但历史提交中仍有旧记录，需按仓库规范另行清理。
2. 数据库：启动 Node 后台会幂等创建 `conversations`、`messages`；Agent 启动时幂等创建 `agent_memory_slots`、`agent_turns`、`agent_long_term`、`review_queue`、`knowledge_candidates`、`ontology_versions`；古籍语料同步到 pgvector（活跃版本 `b459f1b36dda`，4366 分块）。
3. 回归门禁：`python -m pytest -q`、`python cq.py`、`python eval/run_eval.py --golden eval/golden.jsonl --out eval/result.md`（可加 `--min-pass-rate 1.0` 在 CI 中门控）。
4. 本体变更流程：任何新增关系/本体版本走 `pending → 非提案人审核 → 显式生效`，评审人不能是提案人（`SAFE-PROPOSAL-REVIEW`）；本体版本 `draft → in_review → effective → publish` 后才写入快照摘要。
5. 审核值守：L2 暂停问答只进入 `review_queue`（`pending_review`），需人工在“审核台”填写审核人标识后批准/驳回/修改再次过护栏；批准后还需显式“发布生效”才会替换会话中的暂定边界提示。L3 阻断不进入审核队列。

## 四、采纳后的日常运营与复盘机制

- **每轮发布前**：运行 `eval/run_eval.py` 并查看 `eval/result.md` 的达标率与失败题逐条原因；失败题必须在修复后重跑并记录。
- **黄金集扩充**：新增 CQ/场景按六类题型补充到 `eval/golden.jsonl`，保持 10–15 题基线并可扩展；题量增长后按分类统计达标率。
- **数据与隐私**：记忆入库前 PII 脱敏；长期记忆按 owner 的 SHA-256 哈希隔离；导出/清除接口：`DELETE /api/memory/:sessionId`、`DELETE /api/memory/profile/:user`。
- **风险复盘**：每次审核台处理的 L2 暂停记录、被驳回候选和本体版本评审都留痕（`reviewer / decision / comment / 时间`）；定期回看哪些规则频繁触发，决定是否调整规则文案或扩充知识覆盖。
- **系统依赖**：前端 React + Vite、后台 Node.js（Express + pg）、Python Agent（FastAPI）、PostgreSQL（含 pgvector）；记忆/审核存储为 PostgreSQL 表。

## 五、局限与风险（诚实口径）

1. 审核台的“提案人/审核人”是页面输入标识，用于强制“评审人≠提案人”的工作流校验，**不是强认证**；上线前应接入真实账号体系。
2. 离线事实稿与真实 LLM 改写双路径均已跑通（各 19/19），但真实改写存在非确定性（已通过校验兜底退回事实稿），也尚未覆盖上线后的并发/鉴权/性能压测。
3. 语料与本体覆盖有限（42 概念、73 关系、8 部语料、8 条 CQ），超范围问题按设计拒绝或返回「无法确定」，不能推断未收录内容。
