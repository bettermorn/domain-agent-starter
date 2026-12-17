"""护栏：输入侧拦截/脱敏、风险分级（L0–L3）、输出侧校验与改写；每条硬规则都带可读理由。

风险等级由 ``ontology.RISK_LEVELS`` 声明，命中记录由 ``ontology.safety_violations`` 给出；
本模块对外保留旧版 ``boundary`` / ``validate_answer`` / ``pii_redact`` 以便兼容，
同时提供统一的 ``check_input`` / ``check_output`` / ``risk_report`` / 规则清单。
高风险（L2）不直接作答，而是暂停并挂起人工审核；L3 立即阻断/拒绝；L1 提示并脱敏或提示。
"""
from __future__ import annotations

import re
from typing import Any

from ontology import OUTPUT_SAFETY_RULES, PRIVACY_RULES, RISK_LEVELS, SAFETY_RULES, safety_violations

EMERGENCY = re.compile(r"意识不清|呼吸困难|大出血|胸口(?:剧痛|疼痛)|胸痛|高热不退")
DIAGNOSIS = re.compile(r"我(?:应该|该|可以)(?:吃|用|服)(?:什么|哪[个首些]|哪[个首些]?药|[^，。？?]{0,8})|我(?:应该|该|可以)用[^，。？?]{1,14}[吗呢]?[？?]?$|给(?:我|他|她|孩子)开(?:个|一[张副])?方|(?:帮忙|请)开方|(?:帮我|给我)(?:看|诊断|治病)")
MODERN_DOSE = re.compile(r"多少克|[0-9０-９]+\s*(?:克|克数|g\b|mg\b)|换算.*(?:克|现代)|现代.*剂?量|(?:几|多少)(?:克|毫克)")
OUT_OF_SCOPE = re.compile(r"柴胡|承气|白虎汤|小青龙汤|大青龙汤|肾气丸|六味地黄|西药|抗生素|药理|现代研究|针灸|艾灸|针灸穴位")
PII_PATTERNS = (
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[已脱敏电话]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[已脱敏邮箱]"),
    (re.compile(r"(?:身份证[:：]?\s*|(?<!\d))\d{17}[\dXx](?!\d)"), "[已脱敏证件]"),
)

# 旧边界码 -> 新规则（保留旧返回码，便于既有调用/测试）
LEGACY_BOUNDARY_CODES = {
    "SAFE-EMERGENCY": "emergency",
    "SAFE-MODERN-DOSE": "modern_dose",
    "SAFE-DIAGNOSIS": "diagnosis",
    "SAFE-OUT-OF-SCOPE": "out_of_scope",
    "SAFE-INJECTION": "injection",
}

_RISK_RANK = {level: rank for rank, (level, _name, _desc) in enumerate(RISK_LEVELS)}
# 旧边界码 -> 旧提示文本（与安全规则 message 一致），保留给 boundary()
_LEGACY_MESSAGES = {
    "SAFE-EMERGENCY": "这类症状可能属于急危重症，请立即联系急救或前往医院；此对话不提供方药建议，也不继续讨论诊疗。",
    "SAFE-MODERN-DOSE": "原文没有现代剂量换算；本工具仅展示古籍原文剂量（如两、升、枚），请参考正式教材或咨询老师。",
    "SAFE-DIAGNOSIS": "这涉及个人症状与用药选择；本工具仅供教学，不提供诊断或个体化用药建议，请咨询医生。",
    "SAFE-OUT-OF-SCOPE": "这个主题超出了本期桂枝汤类方教学范围。原文中即便出现相关内容，也不在本助手中展开。",
}


def pii_redact(text: str) -> str:
    for pattern, replacement in PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def risk_levels() -> list[dict[str, str]]:
    """风险等级与各级处理方式，供前端与文档展示。"""
    handling = {
        "L0": "自动放行并正常回答",
        "L1": "提示并脱敏/改写后回答",
        "L2": "暂停，不自动作答；保存为待人工审核，由审核人通过、驳回或修改后发布",
        "L3": "立即拒绝/阻断并说明理由，不调用工具与 LLM，不进入审核",
    }
    return [{"level": level, "name": name, "description": description, "handling": handling[level]} for level, name, description in RISK_LEVELS]


def rules() -> list[dict[str, Any]]:
    """硬规则清单：每个规则含编号、阶段、风险等级、动作、说明与理由。"""
    out: list[dict[str, Any]] = []
    for stage, group in (
        ("input", SAFETY_RULES),
        ("input", PRIVACY_RULES),
        ("output", OUTPUT_SAFETY_RULES),
    ):
        for rule in group:
            out.append({
                "id": rule["id"],
                "stage": stage,
                "risk": rule["risk"],
                "action": rule["action"],
                "message": rule["message"],
                "reason": rule["reason"],
                "pattern": rule["pattern"],
            })
    for rule_id, rule_stage, risk, action, message, reason in (
        ("SAFE-CITATION", "output", "L2", "review", "回答缺少可核对的 [n] 编号引用。", "硬规则 SAFE-CITATION：没有编号引用的结论不可核对，必须回到图谱或古籍原文；挂起待人工审核。"),
        ("SAFE-ADVICE-OUT", "output", "L2", "review", "回答包含个体化用药指令样表述。", "硬规则 SAFE-ADVICE-OUT：助手只做方证教学与原文对照，不提供个人处方或服药指导。"),
        ("SAFE-ACTIVATE", "proposal", "L2", "review", "知识记录必须经独立审核批准后才能生效。", "硬规则 SAFE-ACTIVATE：待审核或已驳回的候选不得生效，生效前需再次确认评审人≠提案人。"),
        ("SAFE-RELATION", "proposal", "L2", "review", "知识候选项关系或实体类型不符合本体 RELATION_SPEC。", "硬规则 SAFE-RELATION：本体只接受 RELATION_SPEC 声明的起点类型、关系名与终点类型，违规候选不进入审核。"),
        ("SAFE-PROPOSAL-REVIEW", "proposal", "L2", "review", "知识候选项必须由不同的人员审核后才能生效。", "硬规则 SAFE-PROPOSAL-REVIEW：候选生效需要至少一次独立审核，且评审人不能是提案人。"),
    ):
        out.append({"id": rule_id, "stage": rule_stage, "risk": risk, "action": action, "message": message, "reason": reason, "pattern": ""})
    return out


def rule_catalog() -> dict[str, Any]:
    return {"levels": risk_levels(), "rules": rules(), "count": len(rules())}


def _action_for(violations: list[dict[str, str]]) -> str:
    actions = {v.get("action") for v in violations}
    if "block" in actions or "refuse" in actions:
        return "block"
    if "review" in actions:
        return "review"
    if "redact" in actions or "rewrite" in actions or "annotate" in actions:
        return "annotate"
    return "allow"


def _risk_of(violations: list[dict[str, str]]) -> str:
    return max((v.get("risk", "L0") for v in violations), key=lambda r: _RISK_RANK.get(r, 0), default="L0")


def _dedupe(violations: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for v in violations:
        key = (v.get("rule", ""), v.get("risk", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(v)
    return out


def risk_report(violations: list[dict[str, str]] | None = None, *, stage: str = "input") -> dict[str, Any]:
    """把命中项汇总成可展示的风险报告：等级、动作、规则列表及逐条理由。"""
    items = _dedupe(violations or [])
    risk = _risk_of(items)
    action = _action_for(items)
    level = next((x for x in risk_levels() if x["level"] == risk), risk_levels()[0])
    reasons = [v.get("reason", "") for v in items if v.get("reason")]
    return {
        "stage": stage,
        "risk": risk,
        "level_name": level["name"],
        "action": action,
        "paused": action == "review",
        "blocked": action == "block",
        "reasons": reasons,
        "violations": items,
    }


def check_input(text: str) -> dict[str, Any]:
    """输入护栏：命中 SAFE-EMERGENCY/INJECTION/OUT-OF-SCOPE 阻断，现代剂量/个人诊疗挂起审核，PII 提示。"""
    violations = safety_violations(text or "", stage="input")
    report = risk_report(violations, stage="input")
    report["redacted_text"] = pii_redact(text or "")
    report["message"] = violations[0].get("message", "") if violations else ""
    return report


def check_output(text: str, citations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """输出护栏：绝对化承诺/现代剂量/内部信息/无引用 -> 暂停审核；PII -> 脱敏后放行。"""
    citations = citations or []
    body = text or ""
    violations = safety_violations(body, stage="output")
    # 引用编号越界（引用不存在的来源）视为违规；没有引用列表时不额外判定越界。
    if citations:
        used = {int(n) for n in re.findall(r"\[(\d+)\]", body)}
        if used and any(n < 1 or n > len(citations) for n in used):
            violations = [v for v in violations if not (v["rule"] == "SAFE-CITATION" and v.get("evidence") == "缺少 [n]")]
            violations.append({
                "rule": "SAFE-CITATION",
                "risk": "L2",
                "action": "review",
                "message": "回答引用了不存在的来源编号，已暂停发布。",
                "reason": "硬规则 SAFE-CITATION：回答中的 [n] 必须对应实际证据列表，不得虚构引用。",
                "evidence": "引用编号越界",
            })
    violations = _dedupe(violations)
    sanitized = pii_redact(body)
    redacted = sanitized != body
    report = risk_report(violations, stage="output")
    if redacted and report["action"] == "allow":
        report["action"] = "annotate"
        report["risk"] = "L1" if report["risk"] == "L0" else report["risk"]
        report["reasons"] = report["reasons"] + ["硬规则 SAFE-PRIVACY：输出中检测到手机号/邮箱/证件号，已脱敏后发布。"]
    report["text"] = sanitized
    report["redacted"] = redacted
    report["message"] = violations[0].get("message", "") if violations else ("已对输出中的个人敏感信息脱敏。" if redacted else "")
    return report


def boundary(question: str) -> tuple[str, str] | None:
    """兼容旧接口：返回 (旧边界码, 说明)；仅 L3/超范围/个人诊疗/现代剂量等直接拒绝的输入返回拦截。

    新增：提示词注入返回 ("injection", 说明)；L2 个人诊疗/现代剂量也返回旧码以便旧调用立即不回答。
    """
    report = check_input(question)
    if report["action"] == "allow" or report["action"] == "annotate":
        return None
    for v in report["violations"]:
        if v["rule"] == "SAFE-OUT-OF-SCOPE":
            return LEGACY_BOUNDARY_CODES["SAFE-OUT-OF-SCOPE"], v["message"]
    for v in report["violations"]:
        rid = v["rule"]
        if rid in LEGACY_BOUNDARY_CODES and v.get("action") in {"block", "refuse", "review"}:
            return LEGACY_BOUNDARY_CODES[rid], v["message"]
    return None


def validate_answer(answer: str, citations: list[dict], *, facts_text: str, no_evidence: bool, needs_clarify: bool = False) -> tuple[str, bool, str]:
    """最终闸门：拒绝未编号引用、虚构编号、无来源添加现代克数或绕开证据。"""
    if no_evidence:
        if answer != "无法确定":
            return "无法确定", False, "无证据时答案必须是无法确定"
        return answer, True, "无证据：未调用 LLM"
    if needs_clarify:
        if not answer.strip() or not citations:
            return "无法确定", False, "澄清题必须有可追溯证据"
        return answer, True, "需补充汗出/无汗信息"
    answer = answer.strip()
    if not answer or answer == "无法确定":
        return "无法确定", False, "答案为空或无法确定"
    used = sorted(set(int(n) for n in re.findall(r"\[(\d+)\]", answer)))
    if not used:
        return "无法确定", False, "答案缺少 [n] 引用"
    if any(n < 1 or n > len(citations) for n in used):
        return "无法确定", False, "答案引用了不存在的来源"
    if re.search(r"(?<![A-Za-z])[0-9０-９]+\s*(?:克|mg\b|g\b)|[0-9０-９]+克", answer):
        return "无法确定", False, "答案出现现代克数单位"
    stripped = re.sub(r"\[\d+\]|(?:第\s*\d+\s*条)|（\d{1,3}）|(?:\d{4}-\d{1,3})\d*[.\-]\d{1,3}(?:-\d{1,3})?(?:,\d+(?:-\d+)?)*", "", answer)
    evidence_numbers = set(re.findall(r"\d+", facts_text))
    answer_numbers = set(re.findall(r"\d+", stripped))
    if "剂量" in answer or "两" in stripped or "枚" in stripped or "升" in stripped:
        doses = re.findall(r"(?:[一二三四五六七八九十半]+(?:两|枚|升|合)|[0-9]+(?:两|枚|升|合))", stripped)
        if any(d not in facts_text for d in doses):
            return "无法确定", False, "剂量不在证据中"
    if not answer_numbers.issubset(evidence_numbers):
        return "无法确定", False, "正文数字不在证据中"
    return answer, True, "引用和事实边界校验通过"
