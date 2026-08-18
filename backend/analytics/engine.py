"""分析引擎。

所有统计都接受和搜索页完全相同的筛选条件——这是刻意的：用户在搜索页筛出
「深圳 + 本科 + 校招 + 会 Vue」的岗位后，切到分析页看到的就是这批岗位的薪资分布，
而不是全库的平均数。「先筛后析」比「全库概览」对求职者有用得多。

两个统计上的讲究：
  * 薪资默认排除实习岗。实习按日薪折算出来的月薪只有全职的三分之一，
    混在一起算平均数会把结论带偏。
  * 一律给中位数和四分位数，不只给平均数。薪资分布是右偏的，
    几个高薪岗位就能把平均数拉高一大截，中位数才是「一般能拿多少」。
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any

from ..db import get_conn
from ..nlp.skills import category_labels, skill_category
from ..query import JobFilter, build_conditions


# --------------------------------------------------------------------------
# 统计工具
# --------------------------------------------------------------------------
def percentile(sorted_values: list[float], q: float) -> float:
    """线性插值百分位。SQLite 没有内置实现，数据量不大就在 Python 里算。"""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return float(sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac)


def describe(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "min": 0, "p25": 0, "median": 0, "p75": 0, "max": 0, "mean": 0}
    s = sorted(values)
    return {
        "count": len(s),
        "min": round(s[0]),
        "p25": round(percentile(s, 0.25)),
        "median": round(percentile(s, 0.50)),
        "p75": round(percentile(s, 0.75)),
        "max": round(s[-1]),
        "mean": round(sum(s) / len(s)),
    }


def _base_where(f: JobFilter, exclude_intern: bool = True) -> tuple[str, list[Any]]:
    where, params = build_conditions(f)
    # 用户如果明确在筛实习岗，就不要再把实习排除掉
    if exclude_intern and not f.intern_only:
        where += " AND jobs.is_intern = 0"
    return where, params


def _fetch_pairs(where: str, params: list[Any], column: str) -> list[tuple[str, float]]:
    conn = get_conn()
    rows = conn.execute(
        f"SELECT jobs.{column} AS g, jobs.salary_annual AS s FROM jobs "
        f"WHERE {where} AND jobs.salary_annual IS NOT NULL "
        f"AND jobs.{column} IS NOT NULL AND jobs.{column} != ''",
        params,
    ).fetchall()
    return [(r["g"], float(r["s"])) for r in rows]


# --------------------------------------------------------------------------
# 概览
# --------------------------------------------------------------------------
def overview(f: JobFilter | None = None) -> dict[str, Any]:
    f = f or JobFilter()
    conn = get_conn()
    where, params = build_conditions(f)

    row = conn.execute(
        f"""SELECT
              COUNT(*)                                        AS total,
              COUNT(DISTINCT jobs.dedup_key)                   AS unique_jobs,
              COUNT(DISTINCT jobs.company)                     AS companies,
              COUNT(DISTINCT jobs.city)                        AS cities,
              SUM(jobs.is_campus)                              AS campus,
              SUM(jobs.is_intern)                              AS intern,
              SUM(jobs.is_fresh_graduate)                      AS fresh,
              SUM(jobs.is_management_trainee)                  AS mt,
              SUM(CASE WHEN jobs.deadline IS NOT NULL THEN 1 ELSE 0 END) AS with_deadline,
              MAX(jobs.crawled_at)                             AS last_crawled
            FROM jobs WHERE {where}""",
        params,
    ).fetchone()

    # 薪资默认排除实习岗（日薪折算后与全职不可比）——但用户如果明确在筛实习岗，
    # 再排除一次就会把条件筛成互斥，统计结果直接变空白。
    exclude_intern = not f.intern_only
    salary_where = where + (" AND jobs.is_intern = 0" if exclude_intern else "")
    salaries = [
        float(r["s"]) for r in conn.execute(
            f"SELECT jobs.salary_annual AS s FROM jobs WHERE {salary_where} "
            f"AND jobs.salary_annual IS NOT NULL",
            params,
        ).fetchall()
    ]

    sources = conn.execute(
        f"SELECT jobs.source AS s, COUNT(*) AS c FROM jobs WHERE {where} "
        f"GROUP BY jobs.source ORDER BY c DESC",
        params,
    ).fetchall()

    return {
        "total": row["total"] or 0,
        "unique_jobs": row["unique_jobs"] or 0,
        "companies": row["companies"] or 0,
        "cities": row["cities"] or 0,
        "campus": row["campus"] or 0,
        "intern": row["intern"] or 0,
        "fresh": row["fresh"] or 0,
        "management_trainee": row["mt"] or 0,
        "with_deadline": row["with_deadline"] or 0,
        "last_crawled": row["last_crawled"],
        "salary": describe(salaries),
        "salary_excludes_intern": exclude_intern,   # 前端据此显示口径说明
        "sources": [{"source": r["s"], "count": r["c"]} for r in sources],
    }


# --------------------------------------------------------------------------
# 薪资分析
# --------------------------------------------------------------------------
_GROUP_COLUMNS = {
    "city": "city",
    "education": "education",
    "industry": "industry",
    "company_type": "company_type",
    "job_nature": "job_nature",
    "source": "source",
}


def salary_by_group(f: JobFilter | None = None, group_by: str = "city",
                    min_count: int = 5, limit: int = 15) -> dict[str, Any]:
    """按维度分组的薪资分布。样本量不足的组会被剔除——3 个样本算出来的中位数没有意义。"""
    f = f or JobFilter()
    column = _GROUP_COLUMNS.get(group_by, "city")
    where, params = _base_where(f)

    buckets: dict[str, list[float]] = defaultdict(list)
    for g, s in _fetch_pairs(where, params, column):
        buckets[g].append(s)

    items = [
        {"group": g, **describe(vals)}
        for g, vals in buckets.items()
        if len(vals) >= min_count
    ]
    items.sort(key=lambda x: x["median"], reverse=True)

    dropped = sum(1 for vals in buckets.values() if len(vals) < min_count)
    return {
        "group_by": group_by,
        "items": items[:limit],
        "min_count": min_count,
        "dropped_groups": dropped,   # 如实告诉前端「我丢掉了几组」，不做静默截断
    }


def salary_histogram(f: JobFilter | None = None, bins: int = 12) -> dict[str, Any]:
    f = f or JobFilter()
    conn = get_conn()
    where, params = _base_where(f)
    rows = conn.execute(
        f"SELECT jobs.salary_annual AS s FROM jobs WHERE {where} AND jobs.salary_annual IS NOT NULL",
        params,
    ).fetchall()
    values = sorted(float(r["s"]) for r in rows)
    if not values:
        return {"bins": [], "stats": describe([])}

    # 上界取 P95，否则个别百万年薪会把直方图压成一根柱子
    hi = percentile(values, 0.95)
    lo = values[0]
    if hi <= lo:
        hi = lo + 1
    width = (hi - lo) / bins

    counts = [0] * bins
    overflow = 0
    for v in values:
        if v > hi:
            overflow += 1
            continue
        idx = min(int((v - lo) / width), bins - 1)
        counts[idx] += 1

    return {
        "bins": [
            {
                "from": round(lo + i * width),
                "to": round(lo + (i + 1) * width),
                "count": counts[i],
            }
            for i in range(bins)
        ],
        "overflow": overflow,
        "overflow_from": round(hi),
        "stats": describe(values),
    }


def education_ladder(f: JobFilter | None = None) -> dict[str, Any]:
    """学历薪资阶梯。按学历等级排序，让「读研到底值多少钱」这个问题有个数字答案。"""
    f = f or JobFilter()
    conn = get_conn()
    where, params = _base_where(f)
    rows = conn.execute(
        f"SELECT jobs.education AS e, jobs.education_rank AS r, jobs.salary_annual AS s "
        f"FROM jobs WHERE {where} AND jobs.salary_annual IS NOT NULL",
        params,
    ).fetchall()

    buckets: dict[tuple[int, str], list[float]] = defaultdict(list)
    for r in rows:
        buckets[(r["r"], r["e"])].append(float(r["s"]))

    items = [
        {"education": name, "rank": rank, **describe(vals)}
        for (rank, name), vals in sorted(buckets.items())
        if len(vals) >= 3
    ]
    return {"items": items}


# --------------------------------------------------------------------------
# 城市分析
# --------------------------------------------------------------------------
def city_analysis(f: JobFilter | None = None, limit: int = 20) -> dict[str, Any]:
    """城市维度：岗位量 × 薪资中位数。二者一起看才有意义——
    薪资最高的城市未必有岗位，岗位最多的城市未必给得起钱。"""
    f = f or JobFilter()
    conn = get_conn()
    where, params = _base_where(f)

    rows = conn.execute(
        f"SELECT jobs.city AS c, COUNT(*) AS n, SUM(jobs.is_campus) AS campus, "
        f"SUM(jobs.is_intern) AS intern "
        f"FROM jobs WHERE {where} AND jobs.city IS NOT NULL AND jobs.city != '' "
        f"GROUP BY jobs.city ORDER BY n DESC LIMIT ?",
        params + [limit],
    ).fetchall()

    salary_map: dict[str, list[float]] = defaultdict(list)
    for g, s in _fetch_pairs(where, params, "city"):
        salary_map[g].append(s)

    items = []
    for r in rows:
        vals = salary_map.get(r["c"], [])
        items.append({
            "city": r["c"],
            "count": r["n"],
            "campus": r["campus"] or 0,
            "intern": r["intern"] or 0,
            "median_salary": round(percentile(sorted(vals), 0.5)) if vals else 0,
            "sample": len(vals),
        })
    return {"items": items}


# --------------------------------------------------------------------------
# 技能分析
# --------------------------------------------------------------------------
def _iter_skill_lists(where: str, params: list[Any]) -> list[list[str]]:
    conn = get_conn()
    rows = conn.execute(
        f"SELECT jobs.skills AS s FROM jobs WHERE {where} AND jobs.skill_count > 0", params
    ).fetchall()
    out = []
    for r in rows:
        try:
            skills = json.loads(r["s"])
        except (ValueError, TypeError):
            continue
        if skills:
            out.append(skills)
    return out


# 「沟通能力」「团队协作」「责任心」几乎每份 JD 都写，按频次排永远霸榜前几名，
# 但学生看了没有任何行动价值——没人会因为「补齐了抗压能力」而拿到 offer。
# 所以默认从热度榜里剔除，单独归到 soft_skills 字段返回，信息不丢，只是不占版面。
LOW_SIGNAL_CATEGORIES = ("soft",)

# 出现率超过这个比例的技能，是「入场券」而不是「竞争力」——
# 一项 95% 的岗位都要求的能力，学会它不会让你比别人更有优势，
# 但它霸榜会把真正有信息量的技能挤出视野。同样单独归类，不占主榜。
UBIQUITOUS_RATIO = 0.85


def skill_ranking(f: JobFilter | None = None, limit: int = 30,
                  category: str | None = None,
                  include_soft: bool = False) -> dict[str, Any]:
    """技能热度排行 + 该技能对应岗位的薪资中位数。

    「出现频率」和「值多少钱」是两件事：Office 出现率很高但不值钱，
    Flink 出现率低但薪资中位数高。两个数字并排给出来才有决策价值。
    """
    f = f or JobFilter()
    conn = get_conn()
    where, params = _base_where(f)

    rows = conn.execute(
        f"SELECT jobs.skills AS s, jobs.salary_annual AS sal FROM jobs "
        f"WHERE {where} AND jobs.skill_count > 0", params
    ).fetchall()

    counter: Counter[str] = Counter()
    salary_map: dict[str, list[float]] = defaultdict(list)
    total_jobs = 0

    for r in rows:
        try:
            skills = json.loads(r["s"])
        except (ValueError, TypeError):
            continue
        if not skills:
            continue
        total_jobs += 1
        for name in skills:
            counter[name] += 1
            if r["sal"] is not None:
                salary_map[name].append(float(r["sal"]))

    def _entry(name: str, count: int) -> dict[str, Any]:
        cat = skill_category(name)
        vals = sorted(salary_map.get(name, []))
        ratio = count / total_jobs if total_jobs else 0
        return {
            "skill": name,
            "count": count,
            "ratio": round(ratio, 4),
            "category": cat,
            "category_label": category_labels().get(cat, cat),
            "median_salary": round(percentile(vals, 0.5)) if vals else 0,
            "sample": len(vals),
            # 区分度：出现在 95% 岗位里的技能是入场券，不是竞争力。
            # 越接近 1 说明这个技能越能把你和其他候选人区分开。
            "distinctiveness": round(1 - ratio, 3),
        }

    items: list[dict[str, Any]] = []
    soft_items: list[dict[str, Any]] = []
    common_items: list[dict[str, Any]] = []

    for name, count in counter.most_common():
        cat = skill_category(name)
        ratio = count / total_jobs if total_jobs else 0

        if category:                       # 用户显式按类别查看时，不做任何过滤
            if cat != category:
                continue
            items.append(_entry(name, count))
            if len(items) >= limit:
                break
            continue

        if cat in LOW_SIGNAL_CATEGORIES and not include_soft:
            if len(soft_items) < 12:
                soft_items.append(_entry(name, count))
            continue

        if ratio >= UBIQUITOUS_RATIO:
            if len(common_items) < 12:
                common_items.append(_entry(name, count))
            continue

        if len(items) < limit:
            items.append(_entry(name, count))

    return {
        "items": items,
        "soft_skills": soft_items,
        "ubiquitous_skills": common_items,   # 通用要求：人人都要，学了不加分但不会不要
        "ubiquitous_ratio": UBIQUITOUS_RATIO,
        "total_jobs": total_jobs,
        "categories": category_labels(),
        "excluded_categories": [] if (category or include_soft) else list(LOW_SIGNAL_CATEGORIES),
    }


def ubiquitous_skill_set(where: str, params: list[Any],
                         threshold: float = UBIQUITOUS_RATIO) -> set[str]:
    """算出在给定岗位集合里「人人都要」的技能，供简历建议模块复用。"""
    lists = _iter_skill_lists(where, params)
    if not lists:
        return set()
    counter: Counter[str] = Counter()
    for skills in lists:
        counter.update(set(skills))
    return {name for name, c in counter.items() if c / len(lists) >= threshold}


def skill_cooccurrence(f: JobFilter | None = None, top_n: int = 18,
                       include_soft: bool = False) -> dict[str, Any]:
    """技能共现网络：哪些技能总是被一起要求。

    对学生的实际意义是「学了 A 之后接着学什么最划算」——
    共现强度高的技能组合，等于市场在告诉你标准技术栈长什么样。

    软技能和通用要求必须排除：「沟通能力」和每一个硬技能都共现，
    放进来会让所有节点两两相连，网络糊成一团，技术栈结构反而看不见了。
    """
    f = f or JobFilter()
    where, params = _base_where(f)
    skill_lists = _iter_skill_lists(where, params)

    if not include_soft and skill_lists:
        ubiquitous = ubiquitous_skill_set(where, params)
        skill_lists = [
            [s for s in lst if skill_category(s) != "soft" and s not in ubiquitous]
            for lst in skill_lists
        ]
        skill_lists = [lst for lst in skill_lists if len(lst) >= 2]

    counter: Counter[str] = Counter()
    for skills in skill_lists:
        counter.update(skills)
    top = [name for name, _ in counter.most_common(top_n)]
    top_set = set(top)
    index = {name: i for i, name in enumerate(top)}

    pair_counter: Counter[tuple[int, int]] = Counter()
    for skills in skill_lists:
        present = sorted({index[s] for s in skills if s in top_set})
        for i in range(len(present)):
            for j in range(i + 1, len(present)):
                pair_counter[(present[i], present[j])] += 1

    nodes = [
        {
            "name": name,
            "count": counter[name],
            "category": skill_category(name),
            "category_label": category_labels().get(skill_category(name), ""),
        }
        for name in top
    ]
    links = [
        {
            "source": a, "target": b, "value": v,
            # Jaccard 相似度：消除「热门技能天然共现多」的偏差
            "strength": round(v / (counter[top[a]] + counter[top[b]] - v), 3),
        }
        for (a, b), v in pair_counter.most_common(120)
    ]
    return {"nodes": nodes, "links": links, "total_jobs": len(skill_lists)}


def skill_gap_by_track(f: JobFilter | None = None, tracks: list[str] | None = None,
                       top_n: int = 12) -> dict[str, Any]:
    """按岗位方向对比技能要求，回答「转方向要补什么」。"""
    f = f or JobFilter()
    conn = get_conn()
    tracks = tracks or ["后端", "前端", "算法", "数据", "测试", "产品", "运营"]
    where, params = build_conditions(f)

    result = []
    for track in tracks:
        rows = conn.execute(
            f"SELECT jobs.skills AS s FROM jobs WHERE {where} "
            f"AND jobs.title LIKE ? AND jobs.skill_count > 0",
            params + [f"%{track}%"],
        ).fetchall()
        counter: Counter[str] = Counter()
        for r in rows:
            try:
                counter.update(json.loads(r["s"]))
            except (ValueError, TypeError):
                continue
        if not rows:
            continue
        result.append({
            "track": track,
            "job_count": len(rows),
            "skills": [
                {"skill": n, "count": c, "ratio": round(c / len(rows), 3)}
                for n, c in counter.most_common(top_n)
            ],
        })
    return {"items": result}


# --------------------------------------------------------------------------
# 校招专项
# --------------------------------------------------------------------------
def campus_analysis(f: JobFilter | None = None) -> dict[str, Any]:
    """校招专项：届别、类型构成、截止日历、招得最多的公司。"""
    f = f or JobFilter()
    conn = get_conn()
    where, params = build_conditions(f)

    grad_years = conn.execute(
        f"SELECT jobs.grad_year AS g, COUNT(*) AS c FROM jobs WHERE {where} "
        f"AND jobs.grad_year IS NOT NULL GROUP BY jobs.grad_year ORDER BY c DESC LIMIT 8",
        params,
    ).fetchall()

    composition = conn.execute(
        f"""SELECT
              SUM(jobs.is_intern)                 AS intern,
              SUM(jobs.is_fresh_graduate)         AS fresh,
              SUM(jobs.is_management_trainee)     AS mt,
              SUM(CASE WHEN jobs.is_campus = 0 THEN 1 ELSE 0 END) AS social,
              COUNT(*)                            AS total
            FROM jobs WHERE {where}""",
        params,
    ).fetchone()

    deadlines = conn.execute(
        f"SELECT jobs.deadline AS d, COUNT(*) AS c FROM jobs WHERE {where} "
        f"AND jobs.deadline IS NOT NULL AND jobs.deadline >= date('now') "
        f"GROUP BY jobs.deadline ORDER BY d ASC LIMIT 30",
        params,
    ).fetchall()

    companies = conn.execute(
        f"SELECT jobs.company AS c, COUNT(*) AS n, jobs.company_type AS t, jobs.industry AS i "
        f"FROM jobs WHERE {where} AND jobs.is_campus = 1 AND jobs.company IS NOT NULL "
        f"GROUP BY jobs.company ORDER BY n DESC LIMIT 20",
        params,
    ).fetchall()

    company_types = conn.execute(
        f"SELECT jobs.company_type AS t, COUNT(*) AS c FROM jobs WHERE {where} "
        f"AND jobs.is_campus = 1 AND jobs.company_type IS NOT NULL "
        f"GROUP BY jobs.company_type ORDER BY c DESC",
        params,
    ).fetchall()

    # 实习岗单独统计薪资：日薪折算过来的月薪不能和全职混在一起比
    intern_salaries = [
        float(r["s"]) for r in conn.execute(
            f"SELECT jobs.salary_annual AS s FROM jobs WHERE {where} "
            f"AND jobs.is_intern = 1 AND jobs.salary_annual IS NOT NULL", params
        ).fetchall()
    ]
    fresh_salaries = [
        float(r["s"]) for r in conn.execute(
            f"SELECT jobs.salary_annual AS s FROM jobs WHERE {where} "
            f"AND jobs.is_fresh_graduate = 1 AND jobs.is_intern = 0 "
            f"AND jobs.salary_annual IS NOT NULL", params
        ).fetchall()
    ]

    return {
        "grad_years": [{"grad_year": r["g"], "count": r["c"]} for r in grad_years],
        "composition": {
            "intern": composition["intern"] or 0,
            "fresh": composition["fresh"] or 0,
            "management_trainee": composition["mt"] or 0,
            "social": composition["social"] or 0,
            "total": composition["total"] or 0,
        },
        "deadlines": [{"date": r["d"], "count": r["c"]} for r in deadlines],
        "top_companies": [
            {"company": r["c"], "count": r["n"], "company_type": r["t"], "industry": r["i"]}
            for r in companies
        ],
        "company_types": [{"type": r["t"], "count": r["c"]} for r in company_types],
        "intern_salary": describe(intern_salaries),
        "fresh_salary": describe(fresh_salaries),
    }


def publish_trend(f: JobFilter | None = None, weeks: int = 16) -> dict[str, Any]:
    """按周统计岗位发布量，用来看招聘季的节奏。"""
    f = f or JobFilter()
    conn = get_conn()
    where, params = build_conditions(f)
    rows = conn.execute(
        f"SELECT strftime('%Y-W%W', jobs.publish_date) AS w, COUNT(*) AS c, "
        f"SUM(jobs.is_campus) AS campus "
        f"FROM jobs WHERE {where} AND jobs.publish_date IS NOT NULL "
        f"GROUP BY w ORDER BY w DESC LIMIT ?",
        params + [weeks],
    ).fetchall()
    items = [{"week": r["w"], "count": r["c"], "campus": r["campus"] or 0} for r in rows]
    items.reverse()
    return {"items": items}
