"""岗位雷达：按个人画像批量扫描、打分、分档。

输出按 A / B / C / X 四档组织：
    A_must_apply  立即投
    B_consider    进日报，值得看
    C_archive     仅入库
    X_excluded    地点等硬条件不符，单独列出而不是悄悄丢掉
                  —— 一个各方面都极匹配但在北京的岗位，用户有权知道它存在。
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime
from typing import Any

from ..db import get_conn
from ..query import JobFilter, build_conditions
from .integrity import assess, summarize
from .scorer import ScoreResult, load_profile, score_job

TIER_ORDER = {"A_must_apply": 0, "B_consider": 1, "C_archive": 2, "X_excluded": 3}
TIER_LABEL = {
    "A_must_apply": "A 档 · 立即投",
    "B_consider": "B 档 · 值得看",
    "C_archive": "C 档 · 仅归档",
    "X_excluded": "已排除 · 硬条件不符",
}

# 秋招时间节点。国企秋招错过就是一整年，所以内置提醒。
# 月日为历年规律，最终以当年官方公告为准——这一点在返回结果里也会写明。
DEFAULT_TIMELINE = [
    {"key": "credential", "title": "办理《国外学历学位认证书》", "month": 1, "day": 1,
     "note": "教育部留学服务中心办理，网申必填项，耗时数周，越早越好", "recurring": False},
    {"key": "soe_autumn_start", "title": "上海国资国企秋招启动", "month": 9, "day": 15,
     "note": "盯上海国资国企招聘平台与市国资委公告栏"},
    {"key": "early_batch", "title": "各企业秋招提前批", "month": 8, "day": 1,
     "note": "上海电气训练营、宝信、仪电等，提前批竞争小于正式批"},
    {"key": "autumn_peak", "title": "秋招正式批高峰", "month": 10, "day": 1,
     "note": "集中投递期，9–11 月"},
    {"key": "sgcc", "title": "国网上海电力一批公告", "month": 11, "day": 15,
     "note": "网申约 11 月下旬截止，12 月笔试"},
    {"key": "spring", "title": "春招补录", "month": 3, "day": 15,
     "note": "秋招未果的第二次机会，3–5 月"},
]


def _job_to_dict(row) -> dict[str, Any]:
    d = dict(row)
    raw_skills = d.get("skills")
    if isinstance(raw_skills, str):
        try:
            d["skills"] = json.loads(raw_skills or "[]")
        except (ValueError, TypeError):
            d["skills"] = []
    d.pop("raw", None)
    return d


# 通用自检数据集是按市场规律随机生成的**统计样本**，用来看薪资分布和技能图谱。
# 对个人雷达来说它是纯噪声——几百条全国各地的校招研发岗会把真正该看的岗位淹掉，
# 所以默认排除。selftest_target 是专为画像构造的，保留。
DEFAULT_EXCLUDED_SOURCES = ("selftest",)


def scan(
    f: JobFilter | None = None,
    limit: int = 60,
    candidate_limit: int = 3000,
    include_excluded: bool = True,
    min_score: float = 0.0,
    exclude_sources: tuple[str, ...] | None = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # 画像由调用方按登录用户传入；不传才回退到 yaml（单机老用法）
    profile = profile or load_profile()
    f = f or JobFilter()
    conn = get_conn()

    where, params = build_conditions(f)

    # 用户显式筛了某个来源时，尊重他的选择，不再叠加默认排除
    skipped = tuple(exclude_sources if exclude_sources is not None else DEFAULT_EXCLUDED_SOURCES)
    if skipped and not f.sources:
        marks = ", ".join("?" for _ in skipped)
        where = f"({where}) AND jobs.source NOT IN ({marks})"
        params = params + list(skipped)
    rows = conn.execute(
        f"SELECT jobs.* FROM jobs WHERE {where} "
        f"AND jobs.id IN (SELECT MIN(id) FROM jobs WHERE {where} GROUP BY dedup_key) "
        f"ORDER BY jobs.id DESC LIMIT ?",
        params + params + [candidate_limit],
    ).fetchall()

    scored: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()

    for row in rows:
        job = _job_to_dict(row)
        result: ScoreResult = score_job(job, profile)
        counts[result.tier] += 1
        if result.excluded and not include_excluded:
            continue
        if result.score < min_score and result.tier != "A_must_apply":
            continue
        # 可信度独立于匹配分：95 分的岗位也可能是个要交服装费的骗局
        job["integrity"] = assess(job, profile).as_dict()
        job.update({
            "score": round(result.score, 1),
            "tier": result.tier,
            "tier_label": TIER_LABEL.get(result.tier, result.tier),
            "breakdown": result.breakdown,
            "penalties": result.penalties,
            "flags": result.flags,
            "reasons": result.reasons,
            "warnings": result.warnings,
            "graduate_window": result.graduate_window,
            "matched_role_tier": result.matched_role_tier,
            "matched_industries": result.matched_industries,
            "profile_company_type": result.company_type,
            "excluded": result.excluded,
        })
        scored.append(job)

    scored.sort(key=lambda j: (TIER_ORDER.get(j["tier"], 9), -j["score"]))

    return {
        "profile": profile_summary(profile),
        "scanned": len(rows),
        "excluded_sources": list(skipped) if (skipped and not f.sources) else [],
        "counts": {
            "A_must_apply": counts.get("A_must_apply", 0),
            "B_consider": counts.get("B_consider", 0),
            "C_archive": counts.get("C_archive", 0),
            "X_excluded": counts.get("X_excluded", 0),
        },
        "items": scored[:limit],
        "timeline": upcoming_timeline(profile=profile),
        "flag_stats": _flag_stats(scored),
        "integrity": summarize(scored),
    }


def _flag_stats(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """统计各类扣分触发了多少次——用来回答「我的岗位池里最大的问题是什么」。"""
    labels = {
        "dispatch": "劳务派遣/外包", "overseas_travel": "海外出差/派驻",
        "wrong_role": "非目标职能（误召回）", "intern_post": "实习/兼职岗",
        "below_min_salary": "薪资低于落户下限", "exp_over_5y": "要求 5 年以上经验",
        "pure_sales": "纯销售岗",
        "graduate_window_not_covered": "校招岗但毕业时间不符（投不了）",
    }
    c: Counter[str] = Counter()
    for it in items:
        c.update(it.get("flags") or [])
    return [
        {"key": k, "label": labels.get(k, k), "count": n}
        for k, n in c.most_common()
    ]


def profile_summary(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    profile = profile or load_profile()
    c = profile.get("candidate") or {}
    hard = profile.get("hard_filters") or {}
    edu = (c.get("education") or [{}])[0]

    return {
        "owner": (profile.get("meta") or {}).get("owner"),
        "is_example": bool(profile.get("_is_example")),
        "degree": edu.get("degree"),
        "school": edu.get("school"),
        "major": edu.get("major"),
        "diploma_year": c.get("diploma_year"),
        "graduation_date": c.get("graduation_date"),
        "graduate_window_until": c.get("graduate_window_until"),
        "overseas_graduate": bool(c.get("overseas_graduate")),
        "credential_report_ready": bool(c.get("credential_report_ready")),
        "total_fulltime_years": (c.get("experience") or {}).get("total_fulltime_years"),
        "current_title": ((c.get("experience") or {}).get("current") or {}).get("title"),
        "highlights": c.get("highlights") or [],
        "cities_allowed": hard.get("cities_allowed") or [],
        "min_salary_monthly": hard.get("min_salary_monthly"),
        "role_tier1": (profile.get("role_keywords") or {}).get("tier1") or [],
    }


def upcoming_timeline(today: date | None = None, horizon_days: int = 400,
                      profile: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """返回接下来的招聘节点，按距今天数排序。"""
    today = today or date.today()
    out: list[dict[str, Any]] = []

    for node in DEFAULT_TIMELINE:
        if node.get("recurring") is False:
            # 一次性事项（如办认证），只在未完成时提示
            p = profile if profile is not None else load_profile()
            done = bool((p.get("candidate") or {}).get("credential_report_ready"))
            out.append({
                "key": node["key"], "title": node["title"], "note": node["note"],
                "date": None, "days_left": None,
                "status": "done" if done else "todo",
            })
            continue

        for year in (today.year, today.year + 1):
            try:
                d = date(year, node["month"], node["day"])
            except ValueError:
                continue
            if d >= today:
                delta = (d - today).days
                if delta <= horizon_days:
                    out.append({
                        "key": node["key"], "title": node["title"], "note": node["note"],
                        "date": d.isoformat(), "days_left": delta,
                        "status": "soon" if delta <= 14 else "upcoming",
                    })
                break

    out.sort(key=lambda x: (x["days_left"] is None, x["days_left"] if x["days_left"] is not None else 0))
    return out
