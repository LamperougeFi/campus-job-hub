"""岗位检索：条件构建 + 分页查询。

关键词检索用了 **FTS5 与 LIKE 的混合路由**，原因是个必须绕开的坑：

trigram 分词器按 3 字符滑窗建索引，因此**查询词短于 3 个字符时 FTS5 一律返回空**。
而中文求职场景里最常用的词恰恰是两个字——后端、前端、算法、实习、运营、测试、财务。
如果只用 FTS5，用户搜「后端」会得到 0 条结果，而库里明明有几百条。

所以这里按词长分流：≥3 字符的词走 FTS5 索引（快），<3 字符的词退化成 LIKE 扫描
（几万条数据在 SQLite 上是几十毫秒的量级，完全可接受），两者用 AND 组合。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .db import get_conn, rows_to_dicts

# LIKE 要扫的列。放 skills 是为了让「搜 Vue」也能命中只在技能标签里出现的岗位。
_LIKE_COLUMNS = ("title", "company", "description", "skills", "city", "industry")

SORT_OPTIONS = {
    # 默认排序面向大学生：校招岗优先、再按薪资、最后按新鲜度
    "relevance": "is_campus DESC, salary_annual DESC, publish_date DESC, id DESC",
    "salary_desc": "salary_annual DESC, id DESC",
    "salary_asc": "salary_annual ASC, id DESC",
    "recent": "publish_date DESC, id DESC",
    "deadline": "deadline ASC, id DESC",
}


@dataclass
class JobFilter:
    keyword: str = ""
    cities: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    industries: list[str] = field(default_factory=list)
    company_types: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    skills_mode: str = "and"                  # and = 全部命中，or = 命中任一
    education: list[str] = field(default_factory=list)
    education_min_rank: int | None = None
    salary_min: int | None = None             # 年薪下限（元）
    salary_max: int | None = None
    experience_max: float | None = None       # 岗位要求经验的上限；应届生传 0
    job_natures: list[str] = field(default_factory=list)
    campus_only: bool = False
    intern_only: bool = False
    fresh_only: bool = False
    mt_only: bool = False
    has_deadline: bool = False
    exclude_expired: bool = False
    fold_duplicates: bool = True              # 跨平台同岗位折叠成一条
    sort: str = "relevance"
    page: int = 1
    page_size: int = 20


def _keyword_clause(keyword: str) -> tuple[list[str], list[Any]]:
    """把关键词拆成 FTS 部分与 LIKE 部分，返回 (条件列表, 参数)。"""
    tokens = [t for t in str(keyword or "").replace('"', " ").split() if t]
    if not tokens:
        return [], []

    fts_tokens = [t for t in tokens if len(t) >= 3]
    like_tokens = [t for t in tokens if len(t) < 3]

    clauses: list[str] = []
    params: list[Any] = []

    if fts_tokens:
        match_expr = " AND ".join(f'"{t}"' for t in fts_tokens)
        clauses.append("jobs.id IN (SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH ?)")
        params.append(match_expr)

    for token in like_tokens:
        ors = " OR ".join(f"jobs.{col} LIKE ?" for col in _LIKE_COLUMNS)
        clauses.append(f"({ors})")
        params.extend([f"%{token}%"] * len(_LIKE_COLUMNS))

    return clauses, params


def _in_clause(column: str, values: list[str]) -> tuple[str, list[Any]]:
    marks = ", ".join("?" for _ in values)
    return f"jobs.{column} IN ({marks})", list(values)


def build_conditions(f: JobFilter) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    kw_clauses, kw_params = _keyword_clause(f.keyword)
    clauses.extend(kw_clauses)
    params.extend(kw_params)

    for column, values in (
        ("city", f.cities),
        ("source", f.sources),
        ("industry", f.industries),
        ("company_type", f.company_types),
        ("education", f.education),
        ("job_nature", f.job_natures),
    ):
        if values:
            clause, ps = _in_clause(column, values)
            clauses.append(clause)
            params.extend(ps)

    # 技能：skills 列存的是 JSON 数组文本，用带引号的 LIKE 保证精确边界，
    # 这样搜 "Java" 不会命中 "JavaScript"
    if f.skills:
        parts = []
        for s in f.skills:
            parts.append("jobs.skills LIKE ?")
            params.append(f'%"{s}"%')
        joiner = " AND " if f.skills_mode == "and" else " OR "
        clauses.append("(" + joiner.join(parts) + ")")

    if f.education_min_rank is not None:
        clauses.append("jobs.education_rank >= ?")
        params.append(int(f.education_min_rank))

    if f.salary_min is not None:
        clauses.append("jobs.salary_annual >= ?")
        params.append(int(f.salary_min))
    if f.salary_max is not None:
        clauses.append("jobs.salary_annual <= ?")
        params.append(int(f.salary_max))

    if f.experience_max is not None:
        clauses.append("jobs.experience_years <= ?")
        params.append(float(f.experience_max))

    for flag, column in (
        (f.campus_only, "is_campus"),
        (f.intern_only, "is_intern"),
        (f.fresh_only, "is_fresh_graduate"),
        (f.mt_only, "is_management_trainee"),
    ):
        if flag:
            clauses.append(f"jobs.{column} = 1")

    if f.has_deadline:
        clauses.append("jobs.deadline IS NOT NULL")
    if f.exclude_expired:
        clauses.append("(jobs.deadline IS NULL OR jobs.deadline >= date('now'))")

    where = " AND ".join(clauses) if clauses else "1=1"
    return where, params


def search_jobs(f: JobFilter) -> dict[str, Any]:
    conn = get_conn()
    where, params = build_conditions(f)

    order = SORT_OPTIONS.get(f.sort, SORT_OPTIONS["relevance"])
    page = max(1, int(f.page))
    size = max(1, min(int(f.page_size), 100))
    offset = (page - 1) * size

    if f.fold_duplicates:
        # 同一岗位在多个平台重复挂出会严重扭曲结果，折叠成 id 最小的那条
        base = f"""
            SELECT jobs.* FROM jobs
            WHERE {where}
              AND jobs.id IN (SELECT MIN(id) FROM jobs WHERE {where} GROUP BY dedup_key)
        """
        count_sql = f"SELECT COUNT(*) c FROM ({base})"
        count_params = params + params
        rows_sql = f"{base} ORDER BY {order} LIMIT ? OFFSET ?"
        rows_params = params + params + [size, offset]
    else:
        base = f"SELECT jobs.* FROM jobs WHERE {where}"
        count_sql = f"SELECT COUNT(*) c FROM jobs WHERE {where}"
        count_params = params
        rows_sql = f"{base} ORDER BY {order} LIMIT ? OFFSET ?"
        rows_params = params + [size, offset]

    total = conn.execute(count_sql, count_params).fetchone()["c"]
    rows = conn.execute(rows_sql, rows_params).fetchall()

    return {
        "total": total,
        "page": page,
        "page_size": size,
        "pages": (total + size - 1) // size,
        "items": rows_to_dicts(rows),
    }


def get_job(job_id: int) -> dict[str, Any] | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        return None
    item = rows_to_dicts([row])[0]

    # 顺带找出「同一岗位在其他平台的挂出」，方便交叉比对薪资写法
    others = conn.execute(
        "SELECT id, source, url, salary_raw FROM jobs WHERE dedup_key = ? AND id != ?",
        (row["dedup_key"], job_id),
    ).fetchall()
    item["also_on"] = [dict(o) for o in others]
    return item


def filter_options() -> dict[str, Any]:
    """给前端筛选器用的可选项，全部来自库里实际存在的值。"""
    conn = get_conn()

    def distinct(column: str, limit: int = 60) -> list[dict[str, Any]]:
        rows = conn.execute(
            f"SELECT {column} AS v, COUNT(*) AS c FROM jobs "
            f"WHERE {column} IS NOT NULL AND {column} != '' "
            f"GROUP BY {column} ORDER BY c DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"value": r["v"], "count": r["c"]} for r in rows]

    total = conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
    return {
        "total_jobs": total,
        "cities": distinct("city"),
        "industries": distinct("industry", 40),
        "company_types": distinct("company_type"),
        "educations": distinct("education"),
        "job_natures": distinct("job_nature"),
        "sources": distinct("source"),
        "sorts": [
            {"value": "relevance", "label": "推荐排序（校招优先）"},
            {"value": "salary_desc", "label": "薪资从高到低"},
            {"value": "salary_asc", "label": "薪资从低到高"},
            {"value": "recent", "label": "最新发布"},
            {"value": "deadline", "label": "投递截止日最近"},
        ],
    }
