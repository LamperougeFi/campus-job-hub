"""个人数据库：档案、教育、经历、项目库、简历、投递、面试、公司情报、生成物。

与 config/profile.yaml 的分工：
    YAML  —— 匹配**规则**（职能关键词、行业词表、打分权重）。人要手改，所以放文件里。
    SQLite —— 结构化**事实**（项目、经历、简历版本、投递记录）。要查询、要版本化、
             要被 LLM 检索，所以进库。

这一层是内容生成的地基：AI 写简历时只能引用这里已有的事实，
不能凭空新增经历或数字（见 NEXT_PHASE_SPEC.md §3.2）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .db import get_conn, sync_columns, transaction

# 所有按用户隔离的表。删号、迁移、越权检查都以这份清单为准——
# 新增个人数据表时**必须**同步加进来，否则那张表会成为跨用户数据泄露的缺口。
USER_SCOPED_TABLES = [
    "me", "education", "experience", "projects", "resume_versions",
    "applications", "interviews", "generations", "llm_calls", "company_intel",
    # resumes 是简历匹配功能存的原文（在 db.py 的 schema 里），
    # 里面有姓名电话邮箱，同样要隔离，也要在注销账号时被清掉。
    "resumes",
]

PROFILE_SCHEMA = """
-- 个人档案：每个用户一行
CREATE TABLE IF NOT EXISTS me (
    user_id           INTEGER PRIMARY KEY,
    name_zh           TEXT,
    name_en           TEXT,
    phone             TEXT,
    email             TEXT,
    city_current      TEXT,
    city_target       TEXT,
    diploma_year      INTEGER,
    graduation_date   TEXT,
    overseas_graduate INTEGER DEFAULT 0,
    credential_ready  INTEGER DEFAULT 0,
    summary           TEXT,          -- 一段自我介绍，简历抬头用
    updated_at        TEXT
);

CREATE TABLE IF NOT EXISTS education (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 0,
    degree      TEXT, major TEXT, school TEXT, country TEXT,
    start_date  TEXT, end_date TEXT, gpa TEXT,
    courses     TEXT,              -- JSON 数组：供 LLM 按 JD 挑相关课程
    honors      TEXT,
    sort_order  INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS experience (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL DEFAULT 0,
    org             TEXT NOT NULL, role TEXT, employment_type TEXT,
    start_date      TEXT, end_date TEXT, city TEXT, domain TEXT,
    summary         TEXT,
    achievements    TEXT,          -- JSON 数组：[{text, metric, verifiable}]
    skills          TEXT,          -- JSON 数组
    sort_order      INTEGER DEFAULT 0
);

-- ★ 项目库：内容生成的核心素材源
CREATE TABLE IF NOT EXISTS projects (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL DEFAULT 0,
    name          TEXT NOT NULL,
    role          TEXT,
    org           TEXT,
    period        TEXT,
    domain        TEXT,
    tech_stack    TEXT,            -- JSON 数组
    skills        TEXT,            -- JSON 数组，与技能词典对齐
    problem       TEXT,            -- 解决了什么问题
    approach      TEXT,            -- 怎么做的
    outcome       TEXT,            -- 结果（必须是事实）
    metrics       TEXT,            -- JSON 对象：生成时只能引用这里的数字
    desc_short    TEXT,            -- 一行，简历项目列表
    desc_medium   TEXT,            -- 3-4 行，简历详述
    desc_long     TEXT,            -- 完整版，面试讲述与求职信
    keywords      TEXT,            -- JSON 数组，用于与 JD 匹配
    confidential  INTEGER DEFAULT 0,   -- 涉密：生成时排除
    weight        REAL DEFAULT 1.0,
    created_at    TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_projects_domain ON projects(domain);

CREATE TABLE IF NOT EXISTS resume_versions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL DEFAULT 0,
    job_id          INTEGER,
    title           TEXT,
    content_md      TEXT,
    content_json    TEXT,
    used_project_ids TEXT,
    generation_meta TEXT,
    fact_check      TEXT,
    status          TEXT DEFAULT 'draft',
    created_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_resume_job ON resume_versions(job_id);

CREATE TABLE IF NOT EXISTS applications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL DEFAULT 0,
    job_id           INTEGER NOT NULL,
    resume_id        INTEGER,
    cover_letter_id  INTEGER,
    channel          TEXT,
    status           TEXT DEFAULT 'planned',
    applied_at       TEXT,
    next_action      TEXT,
    next_action_at   TEXT,
    notes            TEXT,
    created_at       TEXT,
    updated_at       TEXT,
    -- 唯一性必须带 user_id：否则 A 投过的岗位，B 就再也投不进来了
    UNIQUE (user_id, job_id)
);
CREATE INDEX IF NOT EXISTS idx_app_status ON applications(status);

CREATE TABLE IF NOT EXISTS interviews (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL DEFAULT 0,
    application_id  INTEGER,
    round           TEXT,
    scheduled_at    TEXT,
    questions_asked TEXT,
    my_answers      TEXT,
    feedback        TEXT,
    outcome         TEXT,
    created_at      TEXT
);

-- 公司情报：每条结论都必须能点回原文
CREATE TABLE IF NOT EXISTS company_intel (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL DEFAULT 0,
    company       TEXT NOT NULL,
    company_norm  TEXT NOT NULL,
    business_line TEXT,
    team          TEXT,
    what_they_do  TEXT,
    tech_stack    TEXT,
    recent_moves  TEXT,
    sources       TEXT,            -- JSON 数组：[{url, title, fetched_at}]
    confidence    TEXT DEFAULT 'medium',
    collected_at  TEXT,
    UNIQUE (user_id, company_norm, business_line, team)
);

-- 生成物：求职信/面试题/JD分析 共用
CREATE TABLE IF NOT EXISTS generations (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL DEFAULT 0,
    job_id         INTEGER,
    kind           TEXT NOT NULL,
    content_md     TEXT,
    content_json   TEXT,
    model          TEXT,
    prompt_version TEXT,
    input_hash     TEXT,
    tokens_in      INTEGER DEFAULT 0,
    tokens_out     INTEGER DEFAULT 0,
    cache_read     INTEGER DEFAULT 0,
    cache_write    INTEGER DEFAULT 0,
    cost_estimate  REAL DEFAULT 0,
    offline        INTEGER DEFAULT 0,   -- 1 = 规则生成，未调用 LLM
    status         TEXT DEFAULT 'draft',
    created_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_gen_cache ON generations(user_id, kind, input_hash);
CREATE INDEX IF NOT EXISTS idx_gen_job ON generations(job_id, kind);

-- LLM 调用流水：成本核算与预算控制的依据
CREATE TABLE IF NOT EXISTS llm_calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL DEFAULT 0,
    purpose       TEXT,
    model         TEXT,
    tokens_in     INTEGER DEFAULT 0,
    tokens_out    INTEGER DEFAULT 0,
    cache_read    INTEGER DEFAULT 0,
    cache_write   INTEGER DEFAULT 0,
    cost_estimate REAL DEFAULT 0,
    latency_ms    INTEGER,
    cache_hit     INTEGER DEFAULT 0,
    error         TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_created ON llm_calls(created_at);
"""


def init_profile_db() -> None:
    conn = get_conn()
    # 先补齐老库缺的列，再执行建表脚本——顺序不能反，理由见 db.sync_columns()
    sync_columns(PROFILE_SCHEMA)
    conn.executescript(PROFILE_SCHEMA)
    conn.commit()
    migrate_to_multiuser()


# --------------------------------------------------------------------------
# 单用户 → 多用户迁移
# --------------------------------------------------------------------------
def _columns(table: str) -> set[str]:
    try:
        return {r["name"] for r in get_conn().execute(f"PRAGMA table_info({table})")}
    except Exception:  # noqa: BLE001
        return set()


def _table_sql(table: str) -> str:
    row = get_conn().execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return (row["sql"] or "") if row else ""


# 这两张表的 UNIQUE 约束原本不含 user_id，加列救不了，只能重建。
_UNIQUE_REBUILD = {
    "applications": "UNIQUE (user_id, job_id)",
    "company_intel": "UNIQUE (user_id, company_norm",
}


def _rebuild_table(table: str) -> None:
    """把老表改名、按新 schema 重建、把数据按共有列搬回来。

    SQLite 无法 ALTER 约束，重建是唯一路径。共有列取交集，
    这样即便新旧结构有出入也不会因列数不匹配而炸。
    """
    conn = get_conn()
    old_cols = _columns(table)
    with transaction() as c:
        c.execute(f"ALTER TABLE {table} RENAME TO {table}_legacy")
    conn.executescript(PROFILE_SCHEMA)
    conn.commit()
    shared = [c for c in _columns(table) if c in old_cols]
    if shared:
        cols = ", ".join(shared)
        with transaction() as c:
            c.execute(f"INSERT OR IGNORE INTO {table} ({cols}) "
                      f"SELECT {cols} FROM {table}_legacy")
    with transaction() as c:
        c.execute(f"DROP TABLE IF EXISTS {table}_legacy")


def migrate_to_multiuser(owner_id: int | None = None) -> dict[str, Any]:
    """给存量表补上 user_id，并把无主数据归到指定账号名下。

    幂等：已经迁移过就什么都不做。这个函数在每次 init 时都会跑，
    所以必须能安全地重复执行。
    """
    conn = get_conn()
    result: dict[str, Any] = {"altered": [], "rebuilt": [], "assigned": 0}

    # me 表原本是 `id INTEGER PRIMARY KEY CHECK (id = 1)` 的单行表。
    # SQLite 改不了主键和约束，只能重建——但要先把老数据接出来。
    me_cols = _columns("me")
    if me_cols and "user_id" not in me_cols:
        old = conn.execute("SELECT * FROM me LIMIT 1").fetchone()
        with transaction() as c:
            c.execute("ALTER TABLE me RENAME TO me_legacy")
        conn.executescript(PROFILE_SCHEMA)
        conn.commit()
        if old:
            keep = [k for k in dict(old) if k != "id" and k in _columns("me")]
            if keep:
                cols = ", ".join(["user_id"] + keep)
                marks = ", ".join("?" for _ in range(len(keep) + 1))
                with transaction() as c:
                    # 归属先留空（0），下面统一分配给第一个账号
                    c.execute(f"INSERT INTO me ({cols}) VALUES ({marks})",
                              [0] + [old[k] for k in keep])
        with transaction() as c:
            c.execute("DROP TABLE IF EXISTS me_legacy")
        result["rebuilt"].append("me")

    # 其余表直接加列即可
    for table in USER_SCOPED_TABLES:
        if table == "me":
            continue
        cols = _columns(table)
        if cols and "user_id" not in cols:
            with transaction() as c:
                c.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER")
                c.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_user "
                          f"ON {table}(user_id)")
            result["altered"].append(table)

    # 唯一约束里没有 user_id 的表必须重建，否则 A 占了某个 job_id，
    # B 再投同一个岗位会直接 UNIQUE 冲突。
    for table, marker in _UNIQUE_REBUILD.items():
        sql = _table_sql(table)
        if sql and marker not in sql:
            _rebuild_table(table)
            result["rebuilt"].append(table)

    # 把无主数据（user_id 为 NULL 或 0）归给指定账号。
    # owner_id 由注册流程显式传入——靠「id 最小的账号」推断太脆：
    # 自测账号或任何先建出来的号一插队，别人的简历就归错人了。
    # 不传 owner_id 就只做结构迁移、不动归属。init 每次启动都会跑这个函数，
    # 让它顺手把无主数据塞给某个账号，等于把「归属」交给启动时序去决定。
    from .auth import init_auth

    init_auth()
    if owner_id:
        uid = int(owner_id)
        for table in USER_SCOPED_TABLES:
            if not _columns(table):
                continue
            with transaction() as c:
                cur = c.execute(
                    f"UPDATE {table} SET user_id = ? "
                    f"WHERE user_id IS NULL OR user_id = 0", (uid,))
                result["assigned"] += cur.rowcount
    return result


def purge_user_data(user_id: int) -> dict[str, int]:
    """删掉某个用户的全部个人数据。

    删账号时必须一并调用。留着孤儿行既占地方，也让「我的数据删干净了吗」
    这个问题没法回答——而这正是别人愿意在你机器上建号的前提。
    """
    removed: dict[str, int] = {}
    for table in USER_SCOPED_TABLES:
        if not _columns(table):
            continue
        with transaction() as conn:
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
            if cur.rowcount:
                removed[table] = cur.rowcount
    return removed


def _scoped(where: str, user_id: int) -> tuple[str, list[Any]]:
    """把任意 where 条件包上 user_id 过滤。

    所有面向个人数据的查询都必须经过它——这是防止跨用户数据泄露的唯一闸门，
    绕过它写裸 SQL 就等于开了个后门。
    """
    return f"({where}) AND user_id = ?", [user_id]


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _dumps(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def _loads(v: Any, default: Any) -> Any:
    if not v:
        return default
    if not isinstance(v, str):
        return v
    try:
        return json.loads(v)
    except (ValueError, TypeError):
        return default


_JSON_FIELDS = {
    "projects": ("tech_stack", "skills", "metrics", "keywords"),
    "experience": ("achievements", "skills"),
    "education": ("courses",),
    "company_intel": ("tech_stack", "recent_moves", "sources"),
}


def _row_to_dict(row: sqlite3.Row, table: str) -> dict[str, Any]:
    d = dict(row)
    for f in _JSON_FIELDS.get(table, ()):
        if f in d:
            d[f] = _loads(d[f], [] if f != "metrics" else {})
    return d


# --------------------------------------------------------------------------
# 个人档案
# --------------------------------------------------------------------------
def get_me(user_id: int) -> dict[str, Any] | None:
    row = get_conn().execute("SELECT * FROM me WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def upsert_me(user_id: int, data: dict[str, Any]) -> dict[str, Any]:
    fields = ["name_zh", "name_en", "phone", "email", "city_current", "city_target",
              "diploma_year", "graduation_date", "overseas_graduate",
              "credential_ready", "summary"]
    vals = {f: data.get(f) for f in fields}
    vals["updated_at"] = _now()
    cols = ", ".join(["user_id"] + list(vals))
    marks = ", ".join("?" for _ in range(len(vals) + 1))
    updates = ", ".join(f"{k}=excluded.{k}" for k in vals)
    with transaction() as conn:
        conn.execute(
            f"INSERT INTO me ({cols}) VALUES ({marks}) "
            f"ON CONFLICT(user_id) DO UPDATE SET {updates}",
            [user_id] + list(vals.values()),
        )
    return get_me(user_id) or {}


# --------------------------------------------------------------------------
# 通用 CRUD（项目/经历/教育共用同一套）
# --------------------------------------------------------------------------
_TABLE_FIELDS = {
    "projects": ["name", "role", "org", "period", "domain", "tech_stack", "skills",
                 "problem", "approach", "outcome", "metrics", "desc_short",
                 "desc_medium", "desc_long", "keywords", "confidential", "weight"],
    "experience": ["org", "role", "employment_type", "start_date", "end_date",
                   "city", "domain", "summary", "achievements", "skills", "sort_order"],
    "education": ["degree", "major", "school", "country", "start_date", "end_date",
                  "gpa", "courses", "honors", "sort_order"],
    "applications": ["job_id", "resume_id", "cover_letter_id", "channel", "status",
                     "applied_at", "next_action", "next_action_at", "notes"],
    "interviews": ["application_id", "round", "scheduled_at", "questions_asked",
                   "my_answers", "feedback", "outcome"],
    "company_intel": ["company", "company_norm", "business_line", "team",
                      "what_they_do", "tech_stack", "recent_moves", "sources",
                      "confidence"],
}

# 带时间戳的表：写入时自动补 created_at / updated_at，不由调用方操心
_STAMP_CREATED = {"projects", "applications", "interviews"}
_STAMP_UPDATED = {"projects", "applications"}


_DEFAULT_ORDER = {
    "experience": "sort_order ASC, id ASC",
    "education": "sort_order ASC, id ASC",
    "projects": "weight DESC, id DESC",
    "company_intel": "collected_at DESC, id DESC",
    "applications": "COALESCE(next_action_at, applied_at, created_at) DESC, id DESC",
    "interviews": "COALESCE(scheduled_at, created_at) DESC, id DESC",
}


def list_rows(table: str, user_id: int, where: str = "1=1",
              params: list[Any] | None = None,
              order: str | None = None) -> list[dict[str, Any]]:
    # 按表给默认排序——统一用 "weight DESC" 会在没有该列的表上直接报错
    order = order or _DEFAULT_ORDER.get(table, "id DESC")
    scoped_where, extra = _scoped(where, user_id)
    rows = get_conn().execute(
        f"SELECT * FROM {table} WHERE {scoped_where} ORDER BY {order}",
        (params or []) + extra,
    ).fetchall()
    return [_row_to_dict(r, table) for r in rows]


def get_row(table: str, user_id: int, row_id: int) -> dict[str, Any] | None:
    """按 id 取一行，**同时校验归属**。

    只按 id 查会让任何登录用户改到别人的数据——越权漏洞里最经典的一种。
    """
    row = get_conn().execute(
        f"SELECT * FROM {table} WHERE id = ? AND user_id = ?", (row_id, user_id)
    ).fetchone()
    return _row_to_dict(row, table) if row else None


def insert_row(table: str, user_id: int, data: dict[str, Any]) -> dict[str, Any]:
    # 只插入调用方实际给了的字段。把缺失字段显式写成 NULL 会**覆盖表的 DEFAULT**，
    # 而 SQL 里 `NULL = 0` 不成立——于是 `WHERE confidential = 0` 查不到这些行，
    # 数据明明在库里却像消失了一样。
    fields = [f for f in _TABLE_FIELDS[table] if f in data]
    vals = {f: _dumps(data.get(f)) if f in _JSON_FIELDS.get(table, ()) else data.get(f)
            for f in fields}
    vals["user_id"] = user_id      # 归属由服务端写死，绝不接受请求体里的 user_id
    if table in _STAMP_CREATED:
        vals["created_at"] = _now()
    if table in _STAMP_UPDATED:
        vals["updated_at"] = _now()
    if table == "company_intel":
        vals["collected_at"] = _now()
    cols = ", ".join(vals)
    marks = ", ".join("?" for _ in vals)
    with transaction() as conn:
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})",
                           list(vals.values()))
        new_id = int(cur.lastrowid)
    return get_row(table, user_id, new_id) or {}


def update_row(table: str, user_id: int, row_id: int,
               data: dict[str, Any]) -> dict[str, Any] | None:
    if not get_row(table, user_id, row_id):   # 先确认这行确实属于该用户
        return None
    fields = [f for f in _TABLE_FIELDS[table] if f in data]
    if not fields:
        return get_row(table, user_id, row_id)
    vals = [_dumps(data[f]) if f in _JSON_FIELDS.get(table, ()) else data[f] for f in fields]
    sets = ", ".join(f"{f}=?" for f in fields)
    if table in _STAMP_UPDATED:
        sets += ", updated_at=?"
        vals.append(_now())
    with transaction() as conn:
        conn.execute(f"UPDATE {table} SET {sets} WHERE id=? AND user_id=?",
                     vals + [row_id, user_id])
    return get_row(table, user_id, row_id)


def delete_row(table: str, user_id: int, row_id: int) -> bool:
    with transaction() as conn:
        cur = conn.execute(f"DELETE FROM {table} WHERE id=? AND user_id=?",
                           (row_id, user_id))
        return cur.rowcount > 0


# --------------------------------------------------------------------------
# 项目库专用
# --------------------------------------------------------------------------
def usable_projects(user_id: int) -> list[dict[str, Any]]:
    """可用于生成的项目——涉密项目一律排除。

    用 COALESCE 兜底：历史数据里 confidential 可能是 NULL，
    直接写 `confidential = 0` 会把它们全部漏掉。
    """
    return list_rows("projects", user_id, "COALESCE(confidential, 0) = 0")


def project_fact_index(user_id: int) -> dict[str, Any]:
    """把项目库压成「事实索引」，供事实校验比对。

    返回所有允许出现在生成内容里的数字与专有名词。
    生成结果里出现索引之外的数字 = 疑似编造。
    """
    numbers: set[str] = set()
    terms: set[str] = set()
    for p in usable_projects(user_id):
        for v in (p.get("metrics") or {}).values():
            numbers.add(str(v))
        for key in ("tech_stack", "skills", "keywords"):
            terms.update(str(t) for t in (p.get(key) or []))
        for key in ("name", "org", "role", "period"):
            if p.get(key):
                terms.add(str(p[key]))
    for e in list_rows("experience", user_id):
        for a in e.get("achievements") or []:
            if isinstance(a, dict) and a.get("metric"):
                numbers.add(str(a["metric"]))
        for key in ("org", "role"):
            if e.get(key):
                terms.add(str(e[key]))
    for e in list_rows("education", user_id):
        for key in ("school", "major", "degree", "gpa"):
            if e.get(key):
                terms.add(str(e[key]))
    return {"numbers": sorted(numbers), "terms": sorted(terms)}


# --------------------------------------------------------------------------
# 从 profile.yaml 导入初始数据
# --------------------------------------------------------------------------
def import_from_profile_yaml(user_id: int) -> dict[str, Any]:
    """把 config/profile.yaml 里已有的教育与经历导入数据库，避免重复录入。

    只在对应表为空时导入，不覆盖用户后续的编辑。
    """
    from .matching.scorer import load_profile

    profile = load_profile()
    c = profile.get("candidate") or {}
    meta = profile.get("meta") or {}
    result = {"me": False, "education": 0, "experience": 0}

    if not get_me(user_id):
        name = str(meta.get("owner") or "")
        name_zh = name.split("(")[0].strip()
        name_en = name.split("(")[1].rstrip(")").strip() if "(" in name else None
        upsert_me(user_id, {
            "name_zh": name_zh or None,
            "name_en": name_en,
            "city_current": ((c.get("experience") or {}).get("current") or {}).get("city"),
            "city_target": ((profile.get("hard_filters") or {}).get("cities_allowed") or [None])[0],
            "diploma_year": c.get("diploma_year"),
            "graduation_date": c.get("graduation_date"),
            "overseas_graduate": int(bool(c.get("overseas_graduate"))),
            "credential_ready": int(bool(c.get("credential_report_ready"))),
        })
        result["me"] = True

    if not list_rows("education", user_id):
        for i, e in enumerate(c.get("education") or []):
            period = str(e.get("period") or "")
            start, _, end = period.partition("~")
            insert_row("education", user_id, {
                "degree": e.get("degree"), "major": e.get("major"),
                "school": e.get("school"), "country": e.get("country"),
                "start_date": start.strip() or None, "end_date": end.strip() or None,
                "gpa": e.get("gpa"), "sort_order": i,
            })
            result["education"] += 1

    if not list_rows("experience", user_id):
        cur = (c.get("experience") or {}).get("current") or {}
        if cur.get("title"):
            insert_row("experience", user_id, {
                "org": cur.get("org") or "（待补全：当前公司名）", "role": cur.get("title"),
                "employment_type": "全职", "start_date": cur.get("since"),
                "city": cur.get("city"), "domain": cur.get("domain"),
                "skills": [str(k) for k in (cur.get("keywords") or [])],
                "sort_order": 0,
            })
            result["experience"] += 1

        # 实习经历同样导入——它们是简历项目段的主要素材来源
        for i, it in enumerate((c.get("experience") or {}).get("internships") or [], 1):
            period = str(it.get("period") or "")
            start, _, end = period.partition("~")
            insert_row("experience", user_id, {
                "org": it.get("org"), "role": it.get("role"),
                "employment_type": "实习",
                "start_date": start.strip() or None, "end_date": end.strip() or None,
                "skills": [str(k) for k in (it.get("keywords") or [])],
                "sort_order": i,
            })
            result["experience"] += 1

    return result


def seed_project_skeletons(user_id: int) -> int:
    """按已知经历生成项目骨架，细节留空待本人补全。

    **刻意不编造内容**：项目名、归属、时间、技能标签全部来自 profile.yaml 中
    真实存在的信息；而具体做了什么、结果如何、有哪些量化数据，只有本人知道，
    所以留成「待补全」占位。

    这样做的价值是：生成链路立刻能跑通（有素材），同时用户一眼就能看出
    该往哪里填——而不是拿到一份看起来完整、实则全是编造的项目库。
    """
    if list_rows("projects", user_id):
        return 0

    created = 0
    for e in list_rows("experience", user_id):
        skills = [str(s) for s in (e.get("skills") or [])]
        period = f"{e.get('start_date') or ''} ~ {e.get('end_date') or '至今'}".strip(" ~")
        insert_row("projects", user_id, {
            "name": f"（待补全：{e.get('org')} 期间的主要项目名）",
            "role": e.get("role"),
            "org": e.get("org"),
            "period": period,
            "domain": e.get("domain") or (skills[0] if skills else None),
            "skills": skills,
            "keywords": skills,
            "problem": "（待补全：这个项目要解决什么问题）",
            "approach": "（待补全：你具体做了什么、关键决策是什么）",
            "outcome": "（待补全：结果如何，最好能量化）",
            "metrics": {},          # 留空：没有真实数字就不填，事实校验依赖它
            "desc_short": f"在 {e.get('org')} 担任{e.get('role')}期间的项目（待补全）",
            "weight": 1.0,
        })
        created += 1
    return created
