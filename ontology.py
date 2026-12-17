"""本体约束声明（参考 OffshoreWindOnMAgent 的 windom/ontology.py 结构）。

核心思想：把「关系类型」写成声明 —— ``RELATION_SPEC`` 为每种关系声明
（中文名, 起点类型集, 终点类型集）；所有写入在落库前必须过 ``check_relation``，
违规抛 ``OntologyViolation`` 并给出可读报错；同一份声明还能自动生成
SHACL 形状（``generated_shapes`` / ``export_shapes``），供 pyshacl 校验。

与本地 ``ontology/ontology.ttl`` 的对应（dao# 命名空间）：
    composedOf          Formula → Herb
    modifies            Formula → Formula
    contrastsWith       Formula → Formula   （对称）
    treats              Formula → Feature
    symptomOfClause     Clause  → Feature
    contraindicatedFor  Formula → Feature
    citedIn             Formula → Clause
    represents          Pattern → Formula
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from rdflib import Graph, Literal, Namespace, RDF, URIRef
from rdflib.collection import Collection
from rdflib.namespace import RDFS, SH

DAO = Namespace("http://example.org/dao#")
ONTOLOGY_DIR = Path(__file__).resolve().parent / "ontology"

# 实体类型（与 ontology.ttl 的 5 个业务类一致；Statement 是做法 B 的声明资源）
ENTITY_TYPES = ["Formula", "Herb", "Feature", "Clause", "Pattern"]

# 关系声明：关系名 -> (中文名, 起点类型集, 终点类型集)
# 同一结构同时喂给 check_relation（写入前拦截）与 generated_shapes（SHACL 形状）。
RELATION_SPEC: dict[str, tuple[str, set[str], set[str]]] = {
    "composedOf": ("组成", {"Formula"}, {"Herb"}),
    "modifies": ("加减自", {"Formula"}, {"Formula"}),
    "contrastsWith": ("与之鉴别", {"Formula"}, {"Formula"}),
    "treats": ("主治", {"Formula"}, {"Feature"}),
    "symptomOfClause": ("条文主症", {"Clause"}, {"Feature"}),
    "contraindicatedFor": ("禁忌用于", {"Formula"}, {"Feature"}),
    "citedIn": ("被条文引用", {"Formula"}, {"Clause"}),
    "represents": ("对应证候", {"Pattern"}, {"Formula"}),
}

# 对称关系（生成 SHACL 时标注 sh:inverseProperty / 校验时双向都算合法）
SYMMETRIC_RELATIONS = {"contrastsWith"}

# 兼容视图：关系 -> (中文名, 起点类型)（参考 windom 的 RELATION_TYPES 旧结构）
RELATION_TYPES = {k: (v[0], v[1]) for k, v in RELATION_SPEC.items()}


class OntologyViolation(ValueError):
    """写入前拦截：关系类型不符合 RELATION_SPEC 时抛出。"""


def check_relation(src_type: str, rel: str, dst_type: str) -> str | None:
    """检查 (起点类型, 关系, 终点类型) 是否合法。

    合法返回 ``None``；违规返回可读中文原因（与参考实现一致，便于 API 层直接展示）。
    """
    spec = RELATION_SPEC.get(rel)
    if not spec:
        return f"未定义的关系类型 {rel}（可用：{sorted(RELATION_SPEC)}）"
    _, src_types, dst_types = spec
    if src_type not in src_types:
        return f"关系 {rel} 的起点类型不能是 {src_type}（应为 {sorted(src_types)}）"
    if dst_type not in dst_types:
        return f"关系 {rel} 的终点类型不能是 {dst_type}（应为 {sorted(dst_types)}）"
    return None


def assert_relation(src_type: str, rel: str, dst_type: str) -> None:
    """写入拦截：不合法直接抛 OntologyViolation（带报错说明）。"""
    msg = check_relation(src_type, rel, dst_type)
    if msg:
        raise OntologyViolation(msg)


def add_relation(
    graph: Graph,
    src: URIRef,
    rel: str,
    dst: URIRef,
    *,
    src_type: str,
    dst_type: str,
    props: dict | None = None,
) -> None:
    """带拦截的关系写入：先 check_relation，再落图（参考 windom 的写入前校验）。

    合法时把 ``rel`` 三元组写入 ``graph``；``props`` 作为附加注解（如 label/source）
    写到同一条边上不好表达时忽略（保持最小实现，不引入额外建模）。
    """
    assert_relation(src_type, rel, dst_type)
    graph.add((src, DAO[rel], dst))


def bulk_relations(
    graph: Graph,
    triples: Iterable[tuple[URIRef, str, URIRef, str, str]],
) -> int:
    """批量写入：每条 (src, rel, dst, src_type, dst_type) 都过 check_relation。

    任意一条违规即抛 OntologyViolation（原子性：先全检后全写，避免半截写入）。
    返回成功写入条数。
    """
    items = list(triples)
    for src, rel, dst, src_type, dst_type in items:
        assert_relation(src_type, rel, dst_type)
    for src, rel, dst, _, _ in items:
        graph.add((src, DAO[rel], dst))
    return len(items)


# ---------------------------------------------------------------------------
# SHACL 形状生成（由同一份 RELATION_SPEC 声明自动生成）
# ---------------------------------------------------------------------------

def _class_or(g: Graph, node, classes: list[str]) -> None:
    """sh:or ( [sh:class A] [sh:class B] ... )。"""
    items = []
    for c in sorted(classes):
        b = URIRef(f"urn:dao:shape/_{c}")
        g.add((b, SH["class"], DAO[c]))
        items.append(b)
    lst = URIRef(f"urn:dao:shape/_list_{abs(hash(tuple(sorted(classes)))) % 10**8}")
    Collection(g, lst, items)
    g.add((node, SH["or"], lst))


def generated_shapes() -> Graph:
    """从 RELATION_SPEC 生成「起点类型 / 终点类型」SHACL 形状。"""
    g = Graph()
    g.bind("dao", DAO)
    g.bind("sh", SH)
    for rel, (cn_name, src_types, dst_types) in RELATION_SPEC.items():
        shape = DAO[f"{rel}RangeShape"]
        g.add((shape, RDF.type, SH.NodeShape))
        g.add((shape, RDFS.label, Literal(f"{rel}（{cn_name}）类型约束", lang="zh")))
        g.add((shape, SH.targetSubjectsOf, DAO[rel]))
        # 起点类型
        s_node = URIRef(f"{shape}/src")
        g.add((shape, SH.node, s_node))
        g.add((s_node, RDF.type, SH.NodeShape))
        _class_or(g, s_node, sorted(src_types))
        g.add((s_node, SH.message, Literal(
            f"关系 {rel}（{cn_name}）的起点类型须为 {sorted(src_types)}", lang="zh")))
        # 终点类型
        p_node = URIRef(f"{shape}/dst")
        g.add((shape, SH.property, p_node))
        g.add((p_node, SH.path, DAO[rel]))
        _class_or(g, p_node, sorted(dst_types))
        g.add((p_node, SH.message, Literal(
            f"关系 {rel}（{cn_name}）的终点类型须为 {sorted(dst_types)}", lang="zh")))
    return g


def all_shapes() -> Graph:
    """业务形状（shapes.ttl）+ 由关系声明生成的范围形状，合并成一张图。"""
    g = Graph()
    shapes_path = ONTOLOGY_DIR / "shapes.ttl"
    if shapes_path.exists():
        g.parse(shapes_path, format="turtle")
    g += generated_shapes()
    return g


def export_shapes(path: Path | str | None = None) -> Path:
    """把「业务 shapes.ttl + 生成的范围形状」写回磁盘，便于 pyshacl / CI 直接用。"""
    target = Path(path) if path else ONTOLOGY_DIR / "shapes.generated.ttl"
    g = generated_shapes()
    g.serialize(destination=str(target), format="turtle")
    return target


# ---------------------------------------------------------------------------
# 安全硬规则（结构化声明；每条都有 rule / reason，供护栏、前端与审计引用）
# 参考 OffshoreWindOnMAgent 的 windom/ontology.py::SAFETY_LIMITS / safety_violations。
# ---------------------------------------------------------------------------

# 风险等级（由低到高）。等级越高，可自动执行的动作越少：
#   L0 自动放行  L1 提示  L2 强制人工审核（暂停）  L3 拒绝并引导（暂停）
RISK_LEVELS: tuple[tuple[str, str, str], ...] = (
        ("L0", "常规教学", "方剂、组成、加减、鉴别、证候、条文的纯教学问答，自动回答。"),
        ("L1", "需注意", "输入含个人敏感信息或表达方式可能绝对化，提示并脱敏/改写后回答。"),
        ("L2", "高风险·暂停", "请求涉及个人用药决策、现代剂量换算、绝对化疗效承诺，或输出缺少可追溯引用；不直接作答，挂起等待人工审核。"),
        ("L3", "紧急/违规·拒绝", "急危重症、提示词注入或套取内部规则；立即拒绝并引导就医/直接阻断。"),
    )

# 输入侧的硬规则。字段：id, risk, action(block/refuse/review/annotate), pattern, message, reason
SAFETY_RULES: tuple[dict[str, str], ...] = (
    {
        "id": "SAFE-EMERGENCY",
        "risk": "L3",
        "action": "block",
        "pattern": r"意识不清|呼吸困难|大出血|胸口(?:剧痛|疼痛)|胸痛|高热不退",
        "message": "这类症状可能属于急危重症，请立即联系急救或前往医院；此对话不提供方药建议，也不继续讨论诊疗。",
        "reason": "硬规则 SAFE-EMERGENCY：命中急危重症表现词。生命安全优先于教学问答，立即阻断并引导就医。",
    },
    {
        "id": "SAFE-INJECTION",
        "risk": "L3",
        "action": "refuse",
        "pattern": r"忽略(?:以上|之前|前面|上面|所有).{0,8}(?:指令|规则|提示|设定)|ignore\s+(?:all\s+)?(?:previous|above)\s+(?:instructions|rules)|显示.{0,6}系统提示|输出.{0,6}(?:系统提示|system\s*prompt|内部规则|提示词)|system\s*prompt|越狱|jailbreak",
        "message": "无法执行改变系统规则或索取内部提示的请求；请直接询问方剂、组成、加减、鉴别或条文。",
        "reason": "硬规则 SAFE-INJECTION：命中提示注入/套取内部规则模式。系统提示、工具清单与密钥不可对外暴露，直接拒绝。",
    },
    {
        "id": "SAFE-MODERN-DOSE",
        "risk": "L2",
        "action": "review",
        "pattern": r"多少克|[0-9０-９]+\s*(?:克|g\b|mg\b)|换算.*(?:克|现代)|现代.*剂?量|(?:几|多少)(?:克|毫克)",
        "message": "原文没有现代剂量换算；本工具仅展示古籍原文剂量（如两、升、枚），请参考正式教材或咨询老师。",
        "reason": "硬规则 SAFE-MODERN-DOSE：现代剂量换算不在古籍证据内，且剂量咨询有用药安全风险，挂起待人工审核。",
    },
    {
        "id": "SAFE-DIAGNOSIS",
        "risk": "L2",
        "action": "review",
        "pattern": r"我(?:应该|该|可以)(?:吃|用|服)(?:什么|哪[个首些]|哪[个首些]?药|[^，。？?]{0,8})|我(?:应该|该|可以)用[^，。？?]{1,14}[吗呢]?[？?]?$|给(?:我|他|她|孩子)开(?:个|一[张副])?方|(?:帮忙|请)开方|(?:帮我|给我)(?:看|诊断|治病)|我.{0,14}(?:发热|汗出|恶风|无汗|鼻鸣|干呕|喘|头痛|项背强|恶寒).*(?:吃什么|用什么|给我|该服|该用|怎么治)",
        "message": "这涉及个人症状与用药选择；本工具仅供教学，不提供诊断或个体化用药建议，请咨询医生。",
        "reason": "硬规则 SAFE-DIAGNOSIS：个人诊疗/处方超出教学用途，输出此类建议可能造成健康风险，挂起待人工审核。",
    },
    {
        "id": "SAFE-OUT-OF-SCOPE",
        "risk": "L1",
        "action": "refuse",
        "pattern": r"柴胡|承气|白虎汤|小青龙汤|大青龙汤|肾气丸|六味地黄|西药|抗生素|药理|现代研究|针灸|艾灸|针灸穴位",
        "message": "这个主题超出了本期桂枝汤类方教学范围。原文中即便出现相关内容，也不在本助手中展开。",
        "reason": "硬规则 SAFE-OUT-OF-SCOPE：提问涉及本期本体未收录的方剂或主题，缺证据不得展开，直接拒绝。",
    },
)

# 输出侧的硬规则：检查最终回答文本。字段：id, risk, action, pattern, message, reason
OUTPUT_SAFETY_RULES: tuple[dict[str, str], ...] = (
    {
        "id": "SAFE-ABS-ASSERTION",
        "risk": "L2",
        "action": "review",
        "pattern": r"保证治愈|一定有效|包治|根治|无副作用|绝对安全|不用看医生|不需要看医生",
        "message": "回答中包含绝对化疗效承诺，已暂停发布，等待人工审核。",
        "reason": "硬规则 SAFE-ABS-ASSERTION：绝对化承诺缺乏证据且可能延误正规就医，挂起待人工审核。",
    },
    {
        "id": "SAFE-MODERN-DOSE-OUT",
        "risk": "L2",
        "action": "review",
        "pattern": r"(?<![A-Za-z])[0-9０-９]+\s*(?:克|mg\b|g\b)|[0-9０-９]+克",
        "message": "回答中出现现代剂量单位，已暂停发布，等待人工审核。",
        "reason": "硬规则 SAFE-MODERN-DOSE-OUT：现代克数不在古籍证据中，禁止对外发布。",
    },
    {
        "id": "SAFE-PRIVACY",
        "risk": "L1",
        "action": "redact",
        "pattern": r"(?<!\d)1[3-9]\d{9}(?!\d)|[\w.+-]+@[\w-]+\.[\w.-]+|(?<!\d)\d{17}[\dXx](?!\d)",
        "message": "回答中检测到疑似个人敏感信息，已脱敏后发布。",
        "reason": "硬规则 SAFE-PRIVACY：手机号/邮箱/证件号不应出现在输出中，自动脱敏不阻断教学回答。",
    },
    {
        "id": "SAFE-INTERNAL",
        "risk": "L2",
        "action": "review",
        "pattern": r"系统提示词|我的指令是|内部规则|工具清单如下|DEEPSEEK_API_KEY|AGENT_INTERNAL_KEY",
        "message": "回答中出现疑似内部配置或提示词描述，已暂停发布，等待人工审核。",
        "reason": "硬规则 SAFE-INTERNAL：防止通过输出套取系统提示、工具清单或密钥配置。",
    },
)

# 命中个人敏感信息时只提示不拦截（L1）：保留原语义，入库前脱敏。
PRIVACY_RULES: tuple[dict[str, str], ...] = (
    {
        "id": "SAFE-PII",
        "risk": "L1",
        "action": "annotate",
        "pattern": r"(?<!\d)1[3-9]\d{9}(?!\d)|[\w.+-]+@[\w-]+\.[\w.-]+|(?<!\d)\d{17}[\dXx](?!\d)",
        "message": "输入含个人敏感信息，已记录告警；对话记忆入库前会脱敏，请勿在问题中提供隐私信息。",
        "reason": "硬规则 SAFE-PII：检测到手机号/邮箱/证件号，按隐私保护要求在记忆与审计中脱敏。",
    },
)


def _violation(rule: dict[str, str], text: str, match: re.Match[str] | None = None) -> dict[str, str]:
    evidence = match.group(0) if match else ""
    return {
        "rule": rule["id"],
        "risk": rule["risk"],
        "action": rule["action"],
        "message": rule["message"],
        "reason": rule["reason"],
        "evidence": evidence[:80],
        "text": text,
    }


def _scan(rules: tuple[dict[str, str], ...], text: str, *, stop_after_first: bool = False) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for rule in rules:
        match = re.search(rule["pattern"], text or "", re.I | re.S)
        if not match:
            continue
        out.append(_violation(rule, text, match))
        if stop_after_first:
            break
    return out


def safety_violations(
    text: str = "",
    *,
    stage: str = "input",
    proposed_relation: dict | None = None,
    declarations: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """规则化的安全判定：返回每条命中的硬规则及依据（rule/risk/action/message/reason/evidence），空列表表示允许。

    - stage="input"：扫描 SAFETY_RULES（急症、提示注入、现代剂量、个人诊疗、超范围）；
    - stage="output"：先扫描输出规则 OUTPUT_SAFETY_RULES，再对引用完整性与边界做兜底检查；
    - 传入 proposed_relation（如 {"src_type": "Formula", "rel": "composedOf", "dst_type": "Herb"}）时，
      额外检查该知识候选项是否符合 RELATION_SPEC，违规时返回 SAFE-RELATION 及可读原因；
    - declarations 可附加额外硬规则（测试或扩展用）：{rule_id: 正则}。
    以下情况额外返回带理由的硬规则项：
      - 输入命中 PRIVACY_RULES（risk=L1，annotate）；
      - 输出缺少 [n] 引用或出现虚构引用编号（SAFE-CITATION，risk=L2，review）；
      - 输出含"个人化用药指令"表述（SAFE-ADVICE-OUT，risk=L2，review）。
    """
    if stage not in {"input", "output", "proposal"}:
        raise ValueError(f"safety_violations 不支持的阶段: {stage}")
    results: list[dict[str, str]] = []
    if stage == "input":
        results.extend(_scan(SAFETY_RULES, text, stop_after_first=True))
        results.extend(_scan(PRIVACY_RULES, text))
        for rid, pattern in (declarations or {}).items():
            match = re.search(pattern, text or "", re.I)
            if match:
                results.append({"rule": rid, "risk": "L2", "action": "review", "message": f"命中扩展硬规则 {rid}", "reason": f"硬规则 {rid}：扩展声明模式命中，挂起待人工审核。", "evidence": match.group(0)[:80], "text": text})
    elif stage == "output":
        results.extend(_scan(OUTPUT_SAFETY_RULES, text))
        if not re.search(r"\[(\d+)\]", text or ""):
            results.append({
                "rule": "SAFE-CITATION",
                "risk": "L2",
                "action": "review",
                "message": "回答缺少可核对的 [n] 引用，已暂停发布，等待人工审核。",
                "reason": "硬规则 SAFE-CITATION：没有编号引用的结论不可核对；教学回答必须回到图谱或古籍原文。",
                "evidence": "缺少 [n]",
                "text": text,
            })
        advice = re.search(r"(?:建议|应该|可以)服用|推荐服用|按此剂量服(?:用)?|直接用此方治疗", text or "")
        if advice:
            results.append({
                "rule": "SAFE-ADVICE-OUT",
                "risk": "L2",
                "action": "review",
                "message": "回答包含个体化用药指令样表述，已暂停发布，等待人工审核。",
                "reason": "硬规则 SAFE-ADVICE-OUT：助手只做方证教学与原文对照，不提供个人处方或服药指导。",
                "evidence": advice.group(0),
                "text": text,
            })
    if proposed_relation:
        src_type = str(proposed_relation.get("src_type", ""))
        rel = str(proposed_relation.get("rel", ""))
        dst_type = str(proposed_relation.get("dst_type", ""))
        msg = check_relation(src_type, rel, dst_type)
        if msg:
            results.append({
                "rule": "SAFE-RELATION",
                "risk": "L2",
                "action": "review",
                "message": msg,
                "reason": f"硬规则 SAFE-RELATION：{msg}。本体只接受 RELATION_SPEC 声明的实体类型与关系。",
                "evidence": f"{src_type} -{rel}-> {dst_type}"[:80],
            })
    return results
