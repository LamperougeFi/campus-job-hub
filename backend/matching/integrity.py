"""岗位可信度与硬门槛检查。

**这是一个和匹配分正交的维度。**

匹配分回答「这个岗位适不适合我」，可信度回答「这个岗位该不该信」。
两者混在一个数里会同时毁掉两个判断：一个 95 分的完美对口岗位如果要求
入职先交 800 元服装费，它的问题不是「少 5 分」，而是根本不该出现在
投递清单上。所以这里的产出是独立的三档 trust 标记 + 证据，而不是分数增减。

三类产出：

    blockers  硬门槛。投了也白投——限本地户籍、必须签三方、年龄性别限制。
              早点看见等于省下一次投递和一周等待。
    risks     可信度风险。收费、绕开平台私聊、内容空洞、薪资离谱。
    notes     需要留意但不构成风险的（如接受择业期但明确写了"仅限应届"）。

**每一条都必须带证据原文。** 不给证据的风险提示等于让用户凭空信任一个
正则表达式——他没法复核，也就没法在系统误判时纠正它。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------
# 词表
#
# 每一条都写成足够长的短语。像「押金」这种两字词单独出现容易误伤
# （"押金退还流程"可能出现在正规物业岗的 JD 里），所以尽量带上动作。
# --------------------------------------------------------------------------

# 收费类：中国招聘场景里最硬的欺诈信号。正规单位不会向应聘者收任何费用。
_FEE_PATTERNS = [
    # 「押金」「保证金」「培训费」单独出现会误伤——租赁、供应链金融、
    # 「公司提供免费培训」的 JD 里都有这些字。必须带上「向应聘者收取」的动作。
    "入职费", "服装费", "工本费", "建档费", "购买工装", "缴纳会费",
    "缴纳押金", "交押金", "收取押金", "押金退还后", "工作服押金",
    "缴纳保证金", "交保证金", "收取保证金",
    "缴纳培训费", "交培训费", "收取培训费", "自费培训", "培训费自理",
    "体检费自理", "指定医院体检", "办理健康证费用",
    "需先缴纳", "需交纳", "需缴纳费用", "收取费用",
    "入职押证", "扣押身份证", "扣留证件", "抵押证件",
]

# 绕开平台私下联系：正规校招不会让你先加微信再谈
_OFFLINE_CONTACT = [
    "加微信详聊", "加微详聊", "加v详聊", "微信详谈", "加qq详聊",
    "私聊详谈", "先加微信", "详情加微", "面议加微",
]

# 传销 / 高薪陷阱话术
_TOO_GOOD = [
    "日结高薪", "月入过万无需经验", "无需经验月入", "轻松月入",
    "包吃包住高薪", "无学历要求高薪", "在家办公日入",
    "躺赚", "轻松赚钱", "兼职刷单", "刷单", "打字员",
    "推荐朋友入职有奖" ,
]

# 需要自己垫钱 / 自带资源
_SELF_FUNDED = [
    "自备车辆", "自带车辆", "需自购设备", "自行垫付", "垫资",
    "自带客户资源", "需自带资源", "自负盈亏",
]

# 硬门槛：投了也白投
_BLOCKER_RULES: list[tuple[str, str, list[str]]] = [
    ("hukou", "限本地户籍/生源", [
        "限本市户籍", "限本地户籍", "本市户口", "本地户口优先录用",
        "仅限本地生源", "限本省生源", "需本市户籍", "要求本地户籍",
    ]),
    ("tripartite", "必须能签三方协议", [
        "须签订三方", "必须签三方", "能签三方协议", "需提供三方协议",
        "仅限可签三方", "毕业生三方协议为必要条件",
    ]),
    ("fresh_only_strict", "严格限当年应届，不接受择业期", [
        "仅限应届毕业生", "只招应届", "非应届勿投", "往届生勿投",
        "不接受往届", "限当年毕业",
    ]),
    ("gender", "有性别限制（也涉嫌违反就业促进法）", [
        "限男性", "限女性", "仅招男生", "仅招女生", "只要男生", "只要女生",
        "男性优先", "女性优先",
    ]),
    ("age", "有年龄上限", [
        "年龄不超过", "限35岁以下", "35岁以下", "30岁以下", "28岁以下",
    ]),
    ("license", "要求特定执业资格/驾照", [
        "需持有c1驾照", "须有驾照", "需要驾驶证", "持证上岗",
    ]),
]

# 「仅限应届」这类词若与择业期友好表述同时出现，说明单位其实接受择业期
_WINDOW_FRIENDLY = [
    "择业期", "两年内", "2年内毕业", "毕业两年内", "留学回国人员",
    "应往届均可", "应届及往届", "不限应往届",
]


@dataclass
class Integrity:
    trust: str = "ok"                       # ok / caution / suspect
    blockers: list[dict[str, Any]] = field(default_factory=list)
    risks: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "trust": self.trust,
            "trust_label": TRUST_LABEL.get(self.trust, self.trust),
            "blockers": self.blockers,
            "risks": self.risks,
            "notes": self.notes,
            "blocker_count": len(self.blockers),
            "risk_count": len(self.risks),
        }


TRUST_LABEL = {
    "ok": "无异常",
    "caution": "留意",
    "suspect": "高度可疑",
}


def _hits(text: str, patterns: list[str]) -> list[str]:
    low = text.lower()
    return [p for p in patterns if p.lower() in low]


def _evidence(text: str, needle: str, span: int = 26) -> str:
    """截取命中词周围的原文，让用户能自己判断是不是误报。"""
    i = text.lower().find(needle.lower())
    if i < 0:
        return needle
    start = max(0, i - span)
    end = min(len(text), i + len(needle) + span)
    snippet = text[start:end].replace("\n", " ").strip()
    return ("…" if start else "") + snippet + ("…" if end < len(text) else "")


def assess(job: dict[str, Any], profile: dict[str, Any] | None = None) -> Integrity:
    """检查一个岗位的可信度与硬门槛。纯规则、不调用 LLM、不联网。"""
    r = Integrity()
    title = str(job.get("title") or "")
    desc = str(job.get("description") or "")
    company = str(job.get("company") or "")
    benefits = str(job.get("benefits") or "")
    blob = f"{title}\n{company}\n{desc}\n{benefits}"

    # ---------- 可信度风险 ----------
    for key, label, patterns, weight in (
        ("fee", "要求应聘者付费或扣押证件", _FEE_PATTERNS, 3),
        ("offline_contact", "要求绕开平台私下联系", _OFFLINE_CONTACT, 2),
        ("too_good", "高薪低门槛话术", _TOO_GOOD, 2),
        ("self_funded", "需要自己垫钱或自带资源", _SELF_FUNDED, 1),
    ):
        hits = _hits(blob, patterns)
        if hits:
            # 同类命中越多越可疑：一句「日结高薪」可能是措辞随意，
            # 三句话术叠在一起就不是巧合了。最多加两分，避免词表一扩就全变红。
            r.risks.append({
                "key": key, "label": label,
                "weight": weight + min(len(hits) - 1, 2),
                "evidence": [_evidence(blob, h) for h in hits[:3]],
            })

    # 内容空洞 + 薪资区间离谱地宽：典型的挂着钓简历的岗位。
    # 单独任一条都不够——短 JD 可能只是写得懒，宽区间可能是真的分档给薪。
    body_len = len(re.sub(r"\s", "", desc))
    smin, smax = job.get("salary_min"), job.get("salary_max")
    if body_len < 60 and smin and smax and float(smin) > 0:
        ratio = float(smax) / float(smin)
        if ratio >= 4:
            r.risks.append({
                "key": "hollow_jd", "label": "JD 过于简略且薪资区间异常宽", "weight": 2,
                "evidence": [f"正文仅 {body_len} 字，薪资 {job.get('salary_raw') or ''}"],
            })

    # ---------- 硬门槛 ----------
    window_ok = bool(_hits(blob, _WINDOW_FRIENDLY))
    for key, label, patterns in _BLOCKER_RULES:
        hits = _hits(blob, patterns)
        if not hits:
            continue
        if key == "fresh_only_strict" and window_ok:
            # 同时写了「仅限应届」和「择业期内可投」，说明是接受的
            r.notes.append("JD 同时提到「应届」限制与择业期表述，实际接受择业期，"
                           "投递前建议再确认一句")
            continue
        r.blockers.append({
            "key": key, "label": label,
            "evidence": [_evidence(blob, h) for h in hits[:2]],
        })

    # ---------- 定档 ----------
    # 收费是一票否决：正规单位不向应聘者收钱，没有例外。
    weight_total = sum(x["weight"] for x in r.risks)
    if any(x["key"] == "fee" for x in r.risks) or weight_total >= 4:
        r.trust = "suspect"
    elif r.risks:
        r.trust = "caution"
    return r


def summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
    """一批岗位的可信度概览，给雷达页顶部用。"""
    counts = {"ok": 0, "caution": 0, "suspect": 0}
    blockers: dict[str, int] = {}
    for it in items:
        ig = it.get("integrity") or {}
        counts[ig.get("trust", "ok")] = counts.get(ig.get("trust", "ok"), 0) + 1
        for b in ig.get("blockers") or []:
            blockers[b["label"]] = blockers.get(b["label"], 0) + 1
    return {
        "counts": counts,
        "top_blockers": sorted(blockers.items(), key=lambda x: -x[1])[:5],
    }
