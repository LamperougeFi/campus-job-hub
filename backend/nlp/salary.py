"""薪资归一化。

招聘站上的薪资是自由文本，同一个意思有十几种写法：
    15-25K·13薪 / 1.5-2.5万 / 8千-1.2万 / 15-30万/年 / 200元/天 / 面议 / 5千以下

不把它们统一成可比数字，后面的「按城市比薪资」「学历薪资阶梯」全是废话。
本模块统一折算到 **月薪（元）**，再按 N 薪算出年薪均值 `annual` 作为统计主字段。

几个关键的启发式判断（都写了理由，改之前先看清楚）：
  * 「万」为单位时按数值大小区分月薪/年薪：>=10 万判年薪，<10 万判月薪。
    依据是「月薪 10 万以上」的岗位在校招语境里基本不存在，而「15-30万」几乎必然是年薪。
  * 纯数字无单位时：>=1000 判「元/月」，<100 判「K/月」。
  * 日薪按 21.75 个工作日折月薪——实习岗大量按天计薪，不折算就没法和全职比。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any

WORKDAYS_PER_MONTH = 21.75
HOURS_PER_DAY = 8

_NUM = r"\d+(?:\.\d+)?"

# 「面议」类：给不出数字，但要和「没抓到薪资字段」区分开
_NEGOTIABLE_RE = re.compile(r"面议|面谈|详谈|按公司规定|competitive|薪资面议|待遇面议", re.I)

# N 薪：13薪 / ·14薪 / 15个月 / 发13个月
_MONTHS_RE = re.compile(r"(\d{2})\s*(?:薪|个月)")

# 周期后缀
_PERIOD_PATTERNS = [
    (re.compile(r"(?:/|每|per\s*)?\s*(?:小时|hour|h)\b", re.I), "hourly"),
    (re.compile(r"(?:/|每)?\s*(?:天|日|day)\b", re.I), "daily"),
    (re.compile(r"(?:/|每)?\s*(?:周|week)\b", re.I), "weekly"),
    (re.compile(r"(?:/|每)?\s*(?:年|year|yr|annual)\b", re.I), "annual"),
    (re.compile(r"(?:/|每)?\s*(?:月|month|mon)\b", re.I), "monthly"),
]

_UNIT_MULT = {
    "k": 1000, "K": 1000, "千": 1000,
    "w": 10000, "W": 10000, "万": 10000, "萬": 10000,
    "元": 1, "块": 1, "rmb": 1, "¥": 1,
}

# 区间：15-25K / 1.5万-2.5万 / 8千-1.2万 / 10000~15000
_RANGE_RE = re.compile(
    rf"({_NUM})\s*([kK千wW万萬元]?)\s*[-~—－到至]\s*({_NUM})\s*([kK千wW万萬元]?)"
)
# 单值 + 以上/以下/起
_SINGLE_RE = re.compile(rf"({_NUM})\s*([kK千wW万萬元]?)\s*(以上|起|\+|以下|以内)?")


@dataclass
class SalaryInfo:
    raw: str | None = None
    kind: str = "unknown"        # monthly / daily / hourly / annual / negotiable / unknown
    min_monthly: int | None = None
    max_monthly: int | None = None
    months: float = 12.0
    annual: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _detect_period(text: str) -> str | None:
    for pattern, period in _PERIOD_PATTERNS:
        if pattern.search(text):
            return period
    return None


def _apply_unit(value: float, unit: str) -> tuple[float, bool]:
    """套用单位倍率。返回 (数值, 是否有显式单位)。"""
    if unit and unit in _UNIT_MULT:
        return value * _UNIT_MULT[unit], True
    return value, False


def _infer_scale(value: float, has_unit: bool, unit: str, period: str | None) -> tuple[float, str]:
    """在没有明确周期时，靠数值量级推断这是月薪还是年薪。

    返回 (折算后的月薪, 推断出的周期)。
    """
    if period:
        return value, period

    # 有「万」单位且数值大：几乎必然是年薪，比如「15-30万」
    if unit in ("万", "萬", "w", "W") and value >= 100000:
        return value, "annual"
    if unit in ("万", "萬", "w", "W"):
        return value, "monthly"

    if has_unit:  # K / 千 / 元，默认按月
        return value, "monthly"

    # 纯数字：靠量级猜
    if value >= 100000:
        return value, "annual"
    if value >= 1000:
        return value, "monthly"
    if value >= 100:          # 「200-400」多半是日薪（实习）
        return value, "daily"
    return value * 1000, "monthly"   # 「15-25」= 15K-25K


def _to_monthly(value: float, period: str) -> float:
    if period == "annual":
        return value / 12.0
    if period == "daily":
        return value * WORKDAYS_PER_MONTH
    if period == "hourly":
        return value * HOURS_PER_DAY * WORKDAYS_PER_MONTH
    if period == "weekly":
        return value * 4.345
    return value


def parse_salary(text: str | None) -> SalaryInfo:
    """把任意薪资文本解析成结构化结果。解析不出来时返回 kind='unknown'，绝不猜。"""
    if not text or not str(text).strip():
        return SalaryInfo(raw=text)

    raw = str(text).strip()
    info = SalaryInfo(raw=raw)

    if _NEGOTIABLE_RE.search(raw) and not re.search(_NUM, raw):
        info.kind = "negotiable"
        return info

    # N 薪要先摘出来，否则「13」会被当成薪资数字参与区间匹配
    months = 12.0
    body = raw
    m_months = _MONTHS_RE.search(raw)
    if m_months:
        candidate = float(m_months.group(1))
        if 12 <= candidate <= 24:      # 超出这个范围的多半是误匹配（如「13薪」vs「20个月经验」）
            months = candidate
            body = raw[: m_months.start()] + " " + raw[m_months.end():]
    info.months = months

    period = _detect_period(body)

    m = _RANGE_RE.search(body)
    if m:
        lo_val, lo_unit, hi_val, hi_unit = float(m.group(1)), m.group(2), float(m.group(3)), m.group(4)
        # 「15-25K」左边没单位，继承右边的；「8千-1万」两边各有各的
        if not lo_unit and hi_unit:
            lo_unit = hi_unit
        if not hi_unit and lo_unit:
            hi_unit = lo_unit

        lo, lo_has = _apply_unit(lo_val, lo_unit)
        hi, hi_has = _apply_unit(hi_val, hi_unit)

        lo, period_lo = _infer_scale(lo, lo_has, lo_unit, period)
        hi, period_hi = _infer_scale(hi, hi_has, hi_unit, period)
        resolved = period or period_hi or period_lo

        lo_monthly = _to_monthly(lo, resolved)
        hi_monthly = _to_monthly(hi, resolved)
        if lo_monthly > hi_monthly:
            lo_monthly, hi_monthly = hi_monthly, lo_monthly

        info.kind = resolved
        info.min_monthly = int(round(lo_monthly))
        info.max_monthly = int(round(hi_monthly))
        info.annual = int(round((lo_monthly + hi_monthly) / 2 * months))
        return info

    m = _SINGLE_RE.search(body)
    if m:
        val, unit, bound = float(m.group(1)), m.group(2), m.group(3)
        val, has_unit = _apply_unit(val, unit)
        val, resolved = _infer_scale(val, has_unit, unit, period)
        monthly = _to_monthly(val, resolved)

        info.kind = resolved
        if bound in ("以下", "以内"):
            info.min_monthly = None
            info.max_monthly = int(round(monthly))
            info.annual = int(round(monthly * months))
        else:
            info.min_monthly = int(round(monthly))
            info.max_monthly = int(round(monthly)) if not bound else None
            info.annual = int(round(monthly * months))
        return info

    if _NEGOTIABLE_RE.search(raw):
        info.kind = "negotiable"
    return info


def format_salary(info: SalaryInfo) -> str:
    """给前端用的可读回显。"""
    if info.kind == "negotiable":
        return "面议"
    if info.min_monthly is None and info.max_monthly is None:
        return info.raw or "—"
    lo = info.min_monthly
    hi = info.max_monthly
    def _k(v: int) -> str:
        return f"{v/1000:.1f}".rstrip("0").rstrip(".") + "K"
    if lo and hi and lo != hi:
        base = f"{_k(lo)}-{_k(hi)}"
    elif lo:
        base = f"{_k(lo)}起"
    else:
        base = f"{_k(hi)}以下"
    if info.months and info.months != 12:
        base += f"·{info.months:g}薪"
    return base
