"""择业期识别 —— 面向留学生 / 择业期毕业生求职的最高价值信号。

## 为什么单独做一个模块

依据《上海市人社局等五部门关于优化调整高校毕业生参加本市招考（聘）工作有关事项的通知》
（沪人社就〔2024〕309 号），上海地方国企与在沪央企校招须向**毕业证书落款年度 2 年内**的
毕业生开放，且**不对其是否有工作经历、缴纳社保作限制**。

这条政策的实际含义是：一个 2025 年毕业、已工作 1 年的人，仍能投 2027 届校招。
而校招岗位恰恰绕开了「工作经验太短」这个硬伤——同等条件下比社招岗价值高得多。

所以「这个岗位收不收择业期毕业生」是筛选时权重最高的一个判断，值得单独做透。

## 四档判定

    strong            明示接受择业期（毕业2年内 / 落款年度 / 不限工作经历 / 具体届别命中）
    overseas_covered  给了境外毕业生时间区间，且**覆盖**本人毕业时间
    campus_generic    泛校招，未明示择业期（校园招聘 / 应届毕业生 / 管培生）
    not_covered       给了时间区间但**不覆盖**本人 —— 这一档最容易被忽略：
                      它看起来像校招，实际投了也是白投，必须和 social 区分开
    social            社招，无任何校招信号

## 难点：境外毕业生的时间区间

国企公告里这类表述的写法极不统一，实测常见的有：

    境外院校毕业生取得学历时间为 2025年1月至2026年7月
    国（境）外院校毕业生须在 2024年1月1日至2026年12月31日期间取得学位证书
    留学回国人员毕业时间需在 2025.01—2026.07 之间
    海外院校 2024 年至 2026 年毕业

本模块把这些统一解析成 (起始年月, 截止年月) 区间，再判断本人毕业年月是否落在其中。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from datetime import date
from typing import Any

# --------------------------------------------------------------------------
# 信号词
# --------------------------------------------------------------------------
# 明示接受择业期。命中任一即 strong，这是最硬的信号。
STRONG_SIGNALS = [
    "择业期", "毕业两年内", "毕业2年内", "毕业两年以内", "毕业2年以内",
    "毕业证书落款年度", "落款年度", "毕业年度2年内", "毕业年度两年内",
    "不对其是否有工作经历", "不限工作经历", "不作工作经历限制", "不对工作经历作限制",
    "未落实工作单位", "沪人社就〔2024〕309号", "沪人社就(2024)309号",
    "择业期内高校毕业生", "两年择业期",
]

# 境外毕业生相关表述。命中后需要进一步解析时间区间。
OVERSEAS_SIGNALS = [
    "境外院校", "国（境）外", "国(境)外", "国外院校", "海外院校", "境外高校",
    "留学回国", "留学生", "海归", "国外学历学位认证", "留学服务中心",
    "海外留学", "境外学历", "国外高校",
]

# 泛校招信号，未明示是否收择业期
CAMPUS_GENERIC_SIGNALS = [
    "校园招聘", "校招", "应届毕业生", "应届生", "管培生", "管理培训生",
    "储备干部", "毕业生招聘", "春季招聘", "秋季招聘", "校园招募",
]

# 明确排除择业期的表述——命中直接判 social，避免误报
EXCLUDE_SIGNALS = [
    "仅限当年应届", "仅限应届毕业生当年", "不接受往届", "往届生不予考虑",
    "须为当年毕业", "限当年度毕业生", "非应届勿投", "仅限社招", "不招应届",
]

_YEAR = r"20\d{2}"
_SEP = r"[至到\-—~－_/～]|以及|和|、"

# 「2025年1月至2026年7月」「2024年1月1日至2026年12月31日」「2025.01—2026.07」
_RANGE_PATTERNS = [
    re.compile(
        rf"({_YEAR})\s*[年\.\-/]\s*(\d{{1,2}})?\s*[月\.\-/]?\s*(?:\d{{1,2}}\s*日?)?"
        rf"\s*(?:{_SEP})\s*"
        rf"({_YEAR})\s*[年\.\-/]\s*(\d{{1,2}})?\s*[月\.\-/]?\s*(?:\d{{1,2}}\s*日?)?"
    ),
]
# 「2025届及2026届」「2026届、2027届」——届别列举
_GRAD_CLASS_RE = re.compile(rf"({_YEAR}|\d{{2}})\s*届")


@dataclass
class GraduateWindow:
    level: str = "social"          # strong / overseas_covered / campus_generic / not_covered / social
    score_key: str = "social"      # 供打分表查表用
    evidence: str | None = None    # 命中的原文片段，让用户能自己复核
    window_start: str | None = None
    window_end: str | None = None
    covered: bool | None = None    # 本人毕业时间是否落在区间内
    grad_classes: list[str] | None = None   # JD 中提到的届别
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _find(text: str, signals: list[str]) -> str | None:
    for s in signals:
        if s in text:
            return s
    return None


def _snippet(text: str, keyword: str, span: int = 46) -> str:
    """截取命中词周围的原文，方便用户一眼复核，不用自己去 JD 里翻。"""
    idx = text.find(keyword)
    if idx < 0:
        return keyword
    start = max(0, idx - span // 2)
    end = min(len(text), idx + len(keyword) + span)
    frag = text[start:end].replace("\n", " ").strip()
    return ("…" if start > 0 else "") + frag + ("…" if end < len(text) else "")


def _parse_ranges(text: str) -> list[tuple[date, date]]:
    """把文本里所有「YYYY年M月 至 YYYY年M月」形态的区间解析出来。"""
    out: list[tuple[date, date]] = []
    for pattern in _RANGE_PATTERNS:
        for m in pattern.finditer(text):
            y1, m1, y2, m2 = m.group(1), m.group(2), m.group(3), m.group(4)
            try:
                start = date(int(y1), int(m1) if m1 else 1, 1)
                # 截止月缺省按 12 月处理——公告写「2024年至2026年」时指整个 2026 年
                end = date(int(y2), int(m2) if m2 else 12, 28)
            except (TypeError, ValueError):
                continue
            if start <= end:
                out.append((start, end))
    return out


def _covers(ranges: list[tuple[date, date]], target: date) -> tuple[bool, tuple[date, date] | None]:
    for start, end in ranges:
        if start <= target <= end:
            return True, (start, end)
    return False, (ranges[0] if ranges else None)


def detect_graduate_window(
    *texts: str | None,
    graduation: date | None = None,
    diploma_year: int | None = None,
    window_until_year: int | None = None,
) -> GraduateWindow:
    """判断岗位是否对「择业期 / 境外毕业生」开放。

    参数
    ----
    texts            岗位标题 + JD 正文等
    graduation       本人毕业年月，用于判断境外时间区间是否覆盖
    diploma_year     毕业证落款年度，用于匹配 JD 中的届别表述
    window_until_year 择业期截止年份（落款年度 + 2）
    """
    text = " ".join(t for t in texts if t)
    if not text.strip():
        return GraduateWindow()

    # 明确排除的先判掉，避免「仅限当年应届」被后面的泛校招信号救回来
    excluded = _find(text, EXCLUDE_SIGNALS)
    if excluded:
        return GraduateWindow(
            level="social", score_key="social",
            evidence=_snippet(text, excluded),
            note="JD 明确排除往届/择业期毕业生",
        )

    grad_classes: list[str] = []
    for m in _GRAD_CLASS_RE.finditer(text):
        y = m.group(1)
        grad_classes.append(f"20{y}届" if len(y) == 2 else f"{y}届")
    grad_classes = list(dict.fromkeys(grad_classes))

    # --- 1. 明示接受择业期 ---
    strong = _find(text, STRONG_SIGNALS)
    if strong:
        return GraduateWindow(
            level="strong", score_key="strong",
            evidence=_snippet(text, strong),
            grad_classes=grad_classes or None,
            note="明示接受择业期，工作经历不构成障碍",
        )

    # --- 2. 届别直接命中本人落款年度 ---
    if diploma_year and f"{diploma_year}届" in grad_classes:
        return GraduateWindow(
            level="strong", score_key="strong",
            evidence=_snippet(text, f"{diploma_year}届"),
            grad_classes=grad_classes,
            note=f"JD 点名 {diploma_year} 届，与毕业证落款年度一致",
        )

    # --- 3. 境外毕业生时间区间 ---
    overseas = _find(text, OVERSEAS_SIGNALS)
    if overseas:
        ranges = _parse_ranges(text)
        if ranges and graduation:
            covered, hit = _covers(ranges, graduation)
            start, end = hit if hit else (None, None)
            if covered:
                return GraduateWindow(
                    level="overseas_covered", score_key="overseas_covered",
                    evidence=_snippet(text, overseas),
                    window_start=start.isoformat() if start else None,
                    window_end=end.isoformat() if end else None,
                    covered=True, grad_classes=grad_classes or None,
                    note=f"境外毕业生时间区间覆盖你的毕业时间（{graduation.isoformat()}）",
                )
            return GraduateWindow(
                level="not_covered", score_key="social",
                evidence=_snippet(text, overseas),
                window_start=start.isoformat() if start else None,
                window_end=end.isoformat() if end else None,
                covered=False, grad_classes=grad_classes or None,
                note=(
                    f"⚠ 该岗位限定境外毕业时间为 {start.isoformat() if start else '?'} "
                    f"至 {end.isoformat() if end else '?'}，"
                    f"不覆盖你的毕业时间（{graduation.isoformat()}）——看着像校招，实际投不了"
                ),
            )
        # 提到境外但没给区间：按泛校招算，需人工复核
        return GraduateWindow(
            level="campus_generic", score_key="campus_generic",
            evidence=_snippet(text, overseas),
            grad_classes=grad_classes or None,
            note="提到境外/留学生但未写明时间区间，需向 HR 确认",
        )

    # --- 4. 届别落在择业期窗口内 ---
    if window_until_year and diploma_year and grad_classes:
        years = []
        for g in grad_classes:
            m = re.match(r"(\d{4})届", g)
            if m:
                years.append(int(m.group(1)))
        if years and any(diploma_year <= y <= window_until_year for y in years):
            return GraduateWindow(
                level="campus_generic", score_key="campus_generic",
                evidence=_snippet(text, grad_classes[0]),
                grad_classes=grad_classes,
                note=f"面向 {'/'.join(grad_classes)}，你的择业期到 {window_until_year} 年，可尝试",
            )

    # --- 5. 泛校招 ---
    generic = _find(text, CAMPUS_GENERIC_SIGNALS)
    if generic:
        return GraduateWindow(
            level="campus_generic", score_key="campus_generic",
            evidence=_snippet(text, generic),
            grad_classes=grad_classes or None,
            note="校招岗位，但未写明是否接受择业期，建议投前确认",
        )

    return GraduateWindow(level="social", score_key="social", grad_classes=grad_classes or None)


# --------------------------------------------------------------------------
# 简历侧：识别本人的境外学历与认证状态
# --------------------------------------------------------------------------
_CREDENTIAL_DONE_RE = re.compile(
    r"(?:国外学历学位认证书?|中留服认证|留服认证|学历认证|学位认证)"
    r"[^，。；\n]{0,12}"
    r"(?:已(?:经)?(?:办妥|办理|完成|取得|获得|通过)|办妥|完成|通过|在手)"
    r"|(?:已(?:经)?(?:办妥|办理|完成|取得|获得|通过))[^，。；\n]{0,12}"
    r"(?:国外学历学位认证书?|中留服认证|留服认证|学历认证|学位认证)"
)
# 境外院校识别词表。按地区分组、组内按常见度排列——
# 顺序本身不该携带任何倾向性信息，这是一份通用词典而不是某个人的目标校清单。
_OVERSEAS_EDU_RE = re.compile(
    # 通用特征
    r"University\s+of|College\s+of|Institute\s+of\s+Technology"
    r"|境外院校|海外院校|国外院校|海外高校|留学|海归|归国留学"
    # 英国
    r"|帝国理工|伦敦大学|伦敦政经|爱丁堡|曼彻斯特|布里斯托|华威|杜伦"
    r"|格拉斯哥|利兹|利物浦|谢菲尔德|南安普顿|诺丁汉|伯明翰|剑桥|牛津"
    # 美国
    r"|哥伦比亚大学|纽约大学|卡内基梅隆|加州大学|南加州大学|波士顿大学"
    r"|约翰霍普金斯|杜克大学|西北大学|康奈尔"
    # 澳新
    r"|悉尼大学|墨尔本大学|新南威尔士|昆士兰大学|莫纳什|奥克兰大学"
    # 加拿大
    r"|多伦多大学|滑铁卢大学|不列颠哥伦比亚|麦吉尔"
    # 亚洲（境外）
    r"|新加坡国立|南洋理工|香港大学|香港中文|香港科技|香港理工"
    r"|东京大学|早稻田|首尔大学",
    re.I,
)


def detect_overseas_background(text: str | None) -> dict[str, Any]:
    """从简历里识别境外学历背景与中留服认证状态。

    认证状态是网申的硬性必填项，没办妥会直接卡住投递，
    所以这里单独识别出来，在结果里显式提示。
    """
    if not text:
        return {"overseas": False, "credential_ready": False, "evidence": None}
    overseas = bool(_OVERSEAS_EDU_RE.search(text))
    m = _CREDENTIAL_DONE_RE.search(text)
    return {
        "overseas": overseas,
        "credential_ready": bool(m),
        "evidence": m.group(0) if m else None,
    }
