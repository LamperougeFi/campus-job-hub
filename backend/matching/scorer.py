"""画像驱动的岗位打分引擎。

与通用的「简历匹配」（backend/nlp/resume.py）的区别：

    简历匹配  —— 从简历文本自动抽技能，做通用的技能重合度打分，适合任何人。
    画像打分  —— 按 config/profile.yaml 里显式声明的规则打分：职能分档、行业加权、
                择业期、硬性排除、负向扣分。规则全在配置里，代码不硬编码任何关键词。

后者精度高得多，因为它编码的是「这个人求职时真正在意什么」——
比如「劳务派遣一票否决」「薪资低于落户社保基数要重罚」「海外出差是硬冲突」
这些判断，通用模型不可能猜到。

打分是**可解释**的：每一分从哪来、每一分为什么被扣，都摊开在 breakdown 与 penalties 里。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import Any

import yaml

from ..config import CONFIG_DIR
from ..nlp.graduate_window import GraduateWindow, detect_graduate_window

PROFILE_FILE = CONFIG_DIR / "profile.yaml"
PROFILE_EXAMPLE = CONFIG_DIR / "profile.example.yaml"

# profile.yaml 的 penalties 里有 pure_sales，但没给关键词表——这里补一份默认的。
# 单纯出现「销售」不算，必须是提成驱动的纯销售岗才扣分，否则「售前解决方案」会被误伤。
_PURE_SALES_PATTERNS = [
    "底薪加提成", "底薪+提成", "高提成", "提成丰厚", "业绩提成", "销售提成",
    "拓展客户资源", "完成销售指标", "销售任务", "签单", "跑业务", "陌拜",
]


class ProfileNotConfigured(Exception):
    """没有配置个人画像。消息直接给用户看，所以要写清楚怎么办。"""


@dataclass
class ScoreResult:
    score: float = 0.0
    tier: str = "C_archive"
    breakdown: dict[str, float] = field(default_factory=dict)
    penalties: list[dict[str, Any]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    excluded: bool = False
    exclude_reason: str | None = None
    graduate_window: dict[str, Any] = field(default_factory=dict)
    matched_role_tier: str | None = None
    matched_industries: list[dict[str, Any]] = field(default_factory=list)
    company_type: str | None = None


# --------------------------------------------------------------------------
# 配置加载
# --------------------------------------------------------------------------
@lru_cache(maxsize=1)
def load_profile() -> dict[str, Any]:
    path = PROFILE_FILE if PROFILE_FILE.exists() else PROFILE_EXAMPLE
    if not path.exists():
        raise ProfileNotConfigured(
            "还没有配置个人画像。\n"
            "请复制 config/profile.example.yaml 为 config/profile.yaml，"
            "把里面的教育背景、目标城市、职能关键词改成你自己的即可。\n"
            "（profile.yaml 含个人信息，已在 .gitignore 中排除，不会被提交。）"
        )
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    data["_is_example"] = path == PROFILE_EXAMPLE
    return data


def reload_profile() -> dict[str, Any]:
    load_profile.cache_clear()
    return load_profile()


def profile_for(user_id: int | None) -> dict[str, Any]:
    """取某个用户的求职画像。

    多用户之后，画像的正本在 `user_profiles` 表里，一人一份；
    `config/profile.yaml` 只作为单机老用户的回退，以及新账号的初始模板。
    传 None（未登录的公共接口）时同样走回退，这样市场分析页不必强制登录。
    """
    if user_id is None:
        return load_profile()
    from ..auth import ensure_profile

    p = ensure_profile(int(user_id))
    return p or load_profile()


def _parse_graduation(profile: dict[str, Any]) -> date | None:
    raw = str((profile.get("candidate") or {}).get("graduation_date") or "").strip()
    if not raw:
        return None
    m = re.match(r"(\d{4})[-/.](\d{1,2})", raw)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), 1)
        except ValueError:
            return None
    m = re.match(r"(\d{4})$", raw)
    if m:
        return date(int(m.group(1)), 7, 1)   # 只给年份时按 7 月（毕业季）估
    return None


# --------------------------------------------------------------------------
# 各维度评分
# --------------------------------------------------------------------------
def _score_role(title: str, profile: dict[str, Any]) -> tuple[float, str | None, str | None]:
    """职能匹配。必须按 tier1 → tier2 → tier3 顺序匹配并短路，
    否则「AI产品经理」会先被 tier2 的「产品经理」命中，白白少拿 7 分。"""
    roles = profile.get("role_keywords") or {}
    scores = (profile.get("scoring") or {}).get("role_scores") or {}
    lowered = (title or "").lower()

    for tier in ("tier1", "tier2", "tier3"):
        for kw in roles.get(tier) or []:
            if str(kw).lower() in lowered:
                return float(scores.get(tier, 0)), tier, str(kw)
    return float(scores.get("none", 0)), None, None


def _score_industry(text: str, profile: dict[str, Any]) -> tuple[float, list[dict[str, Any]]]:
    """行业匹配。主赛道拿满分，跨赛道每多命中一个 +2，上限 20。"""
    cfg = profile.get("industry_keywords") or {}
    cap = float(((profile.get("scoring") or {}).get("weights") or {}).get("industry_match", 20))
    lowered = (text or "").lower()

    hits: list[dict[str, Any]] = []
    for name, spec in cfg.items():
        terms = (spec or {}).get("terms") or []
        matched = [str(t) for t in terms if str(t).lower() in lowered]
        if matched:
            hits.append({
                "industry": name,
                "weight": float((spec or {}).get("weight", 0.5)),
                "terms": matched[:6],
            })
    if not hits:
        return 0.0, []

    hits.sort(key=lambda h: h["weight"], reverse=True)
    base = hits[0]["weight"] * cap
    bonus = min(4.0, (len(hits) - 1) * 2.0)
    return round(min(cap, base + bonus), 1), hits


def _score_experience(job_years: float | None, profile: dict[str, Any]) -> float:
    table = (profile.get("scoring") or {}).get("experience_scores") or []
    years = float(job_years or 0)
    for row in table:
        if years <= float(row.get("max_years", 99)):
            return float(row.get("score", 0))
    return 0.0


def _detect_company_type(company: str, text: str, profile: dict[str, Any]) -> str:
    hints = profile.get("company_type_hints") or {}
    blob = f"{company or ''} {text or ''}".lower()
    # 央企/国企优先判定——「中国电科下属的股份有限公司」应判央企而非上市民企
    for key in ("soe_central", "soe_local", "foreign", "listed_private"):
        for kw in hints.get(key) or []:
            if str(kw).lower() in blob:
                return key
    return "other"


def _score_location(city: str | None, profile: dict[str, Any]) -> tuple[float, bool, str | None]:
    """返回 (得分, 是否排除, 排除原因)。"""
    hard = profile.get("hard_filters") or {}
    cap = float(((profile.get("scoring") or {}).get("weights") or {}).get("location", 10))
    allowed = [str(c) for c in (hard.get("cities_allowed") or [])]
    nearby = [str(c) for c in (hard.get("cities_nearby_tolerable") or [])]
    c = (city or "").strip()

    if not allowed:
        return cap, False, None
    if any(a in c for a in allowed):
        return cap, False, None
    if nearby and any(n in c for n in nearby):
        return cap * 0.3, False, None
    return 0.0, True, f"工作地点「{c or '未知'}」不在目标城市（{'/'.join(allowed)}）内"


def _find_keywords(text: str, keywords: list[Any]) -> list[str]:
    lowered = (text or "").lower()
    return [str(k) for k in (keywords or []) if str(k).lower() in lowered]


# --------------------------------------------------------------------------
# 主打分
# --------------------------------------------------------------------------
def score_job(job: dict[str, Any], profile: dict[str, Any] | None = None) -> ScoreResult:
    profile = profile or load_profile()
    scoring = profile.get("scoring") or {}
    hard = profile.get("hard_filters") or {}
    candidate = profile.get("candidate") or {}
    penalties_cfg = scoring.get("penalties") or {}

    title = str(job.get("title") or "")
    company = str(job.get("company") or "")
    description = str(job.get("description") or "")
    benefits = str(job.get("benefits") or "")
    blob = f"{title}\n{description}\n{benefits}"

    result = ScoreResult()

    # ---------- 正向维度 ----------
    role_score, role_tier, role_kw = _score_role(title, profile)
    result.breakdown["role_match"] = role_score
    result.matched_role_tier = role_tier

    industry_score, industry_hits = _score_industry(blob, profile)
    result.breakdown["industry_match"] = industry_score
    result.matched_industries = industry_hits

    gw = detect_graduate_window(
        title, description,
        graduation=_parse_graduation(profile),
        diploma_year=candidate.get("diploma_year"),
        window_until_year=candidate.get("graduate_window_until"),
    )
    gw_scores = scoring.get("graduate_scores") or {}
    gw_score = float(gw_scores.get(gw.score_key, 0))
    result.breakdown["graduate_window"] = gw_score
    result.graduate_window = gw.as_dict()

    exp_score = _score_experience(job.get("experience_years"), profile)
    result.breakdown["experience_fit"] = exp_score

    ctype = _detect_company_type(company, blob, profile)
    company_scores = scoring.get("company_scores") or {}
    company_score = float(company_scores.get(ctype, company_scores.get("other", 0)))
    result.breakdown["company_type"] = company_score
    result.company_type = ctype

    loc_score, excluded, exclude_reason = _score_location(job.get("city"), profile)
    result.breakdown["location"] = loc_score
    result.excluded = excluded
    result.exclude_reason = exclude_reason

    positive = sum(result.breakdown.values())

    # ---------- 负向扣分 ----------
    def add_penalty(key: str, reason: str, evidence: list[str] | None = None) -> None:
        pts = float(penalties_cfg.get(key, 0))
        if not pts:
            return
        result.penalties.append({
            "key": key, "points": pts, "reason": reason,
            "evidence": (evidence or [])[:4],
        })
        result.flags.append(key)

    # 「像校招但你投不了」——必须扣分压到能投的岗位后面，
    # 否则满屏「校园招聘」字样会让它排在真正可投的机会前面，白白浪费注意力。
    if gw.level == "not_covered":
        add_penalty(
            "graduate_window_not_covered",
            "校招岗但境外毕业时间区间不覆盖你，不符合投递条件",
            [f"{gw.window_start or '?'} ~ {gw.window_end or '?'}"],
        )

    hits = _find_keywords(blob, hard.get("exclude_keywords_dispatch"))
    if hits:
        add_penalty("dispatch", "疑似劳务派遣/外包用工", hits)

    hits = _find_keywords(blob, hard.get("exclude_keywords_overseas"))
    if hits:
        add_penalty("overseas_travel", "JD 提及海外出差/派驻", hits)

    hits = _find_keywords(f"{title} {description}", hard.get("exclude_keywords_wrong_role"))
    if hits:
        add_penalty("wrong_role", "命中非目标职能关键词（疑似误召回）", hits)

    # 实习岗：标题关键词与结构化字段任一命中即可，两个信号互为补充
    intern_hits = _find_keywords(title, hard.get("exclude_keywords_intern"))
    if intern_hits or job.get("is_intern"):
        add_penalty("intern_post", "实习/兼职岗位，与全职求职目标不符",
                    intern_hits or ["is_intern"])

    min_salary = hard.get("min_salary_monthly")
    salary_max = job.get("salary_max")
    if min_salary and salary_max and float(salary_max) < float(min_salary):
        add_penalty(
            "below_min_salary",
            f"薪资上限 {int(salary_max)} 元低于落户社保基数下限 {int(min_salary)} 元",
            [str(job.get("salary_raw") or "")],
        )

    exp_years = float(job.get("experience_years") or 0)
    if exp_years > 5:
        add_penalty("exp_over_5y", f"要求 {exp_years:g} 年以上经验，投递命中率低",
                    [str(job.get("experience") or "")])

    sales_hits = [p for p in _PURE_SALES_PATTERNS if p in blob]
    if sales_hits:
        add_penalty("pure_sales", "疑似提成驱动的纯销售岗", sales_hits)

    penalty_total = sum(p["points"] for p in result.penalties)
    result.score = max(0.0, min(100.0, positive + penalty_total))

    # ---------- 分档 ----------
    tiers = scoring.get("tiers") or {}
    a_line = float(tiers.get("A_must_apply", 70))
    b_line = float(tiers.get("B_consider", 50))
    if result.excluded:
        result.tier = "X_excluded"
    elif result.score >= a_line:
        result.tier = "A_must_apply"
    elif result.score >= b_line:
        result.tier = "B_consider"
    else:
        result.tier = "C_archive"

    # ---------- 人话理由 ----------
    result.reasons = _build_reasons(job, profile, result, gw, role_kw, industry_hits, ctype)
    result.warnings = _build_warnings(profile, result, gw)
    return result


_COMPANY_TYPE_LABEL = {
    "soe_central": "央企", "soe_local": "地方国企",
    "foreign": "外企", "listed_private": "上市/知名民企", "other": "其他",
}
_TIER_LABEL = {"tier1": "最对口", "tier2": "相关", "tier3": "可接受"}


def _build_reasons(job, profile, result, gw: GraduateWindow, role_kw, industry_hits, ctype) -> list[str]:
    reasons: list[str] = []

    if role_kw:
        reasons.append(f"职能{_TIER_LABEL.get(result.matched_role_tier, '')}：岗位名命中「{role_kw}」")
    if industry_hits:
        top = industry_hits[0]
        terms = "、".join(top["terms"][:4])
        reasons.append(f"行业对口：JD 命中 {terms}")
        if len(industry_hits) > 1:
            reasons.append(f"跨赛道加分：同时命中 {len(industry_hits)} 个目标行业")

    if gw.level in ("strong", "overseas_covered"):
        reasons.append(f"✅ 择业期可投 —— {gw.note}")
    elif gw.level == "campus_generic":
        reasons.append(f"校招岗位（{gw.note}）")
    elif gw.level == "not_covered":
        reasons.append(f"❌ {gw.note}")

    exp = job.get("experience")
    if result.breakdown.get("experience_fit", 0) >= 12:
        reasons.append(f"经验门槛友好：{exp or '不限'}")

    if ctype in ("soe_central", "soe_local", "foreign"):
        reasons.append(f"公司类型：{_COMPANY_TYPE_LABEL.get(ctype)}")

    # 亮点技能命中——让用户知道简历里哪一条能直接用上
    highlights = (profile.get("candidate") or {}).get("highlights") or []
    try:
        job_skills = job.get("skills")
        if isinstance(job_skills, str):
            job_skills = json.loads(job_skills or "[]")
    except (ValueError, TypeError):
        job_skills = []
    hit_highlights = [h for h in highlights if h in (job_skills or [])]
    if hit_highlights:
        reasons.append(f"亮点直接对口：{'、'.join(hit_highlights)}")

    return reasons


def _build_warnings(profile, result, gw: GraduateWindow) -> list[str]:
    warnings: list[str] = []
    candidate = profile.get("candidate") or {}

    if result.excluded and result.exclude_reason:
        warnings.append(result.exclude_reason)

    for p in result.penalties:
        ev = "、".join(p["evidence"]) if p["evidence"] else ""
        warnings.append(f"{p['reason']}（{p['points']:+.0f} 分{'：' + ev if ev else ''}）")

    if gw.level == "campus_generic" and gw.note:
        warnings.append("择业期状态需向 HR 确认：" + gw.note)

    if not candidate.get("credential_report_ready", False):
        warnings.append(
            "《国外学历学位认证书》尚未办妥 —— 国企/外企网申多为必填项，办理需数周，建议尽快启动。"
        )
    return warnings
