"""SQLite 数据层：建表、FTS5 中文全文索引、连接管理。

为什么用 trigram 分词器：FTS5 默认的 unicode61 会把一整句中文当成单个 token，
搜「后端开发」根本命不中「Java后端开发工程师」。trigram 按 3 字符滑窗切分，
中文子串匹配立刻可用，代价是索引体积略大——几万条岗位的量级完全无所谓。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

from .config import DB_PATH

_local = threading.local()

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS jobs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source              TEXT    NOT NULL,
    source_job_id       TEXT    NOT NULL,
    dedup_key           TEXT    NOT NULL,
    url                 TEXT,

    title               TEXT    NOT NULL,
    company             TEXT,
    company_size        TEXT,
    company_type        TEXT,
    industry            TEXT,

    city                TEXT,
    district            TEXT,

    salary_raw          TEXT,
    salary_kind         TEXT,      -- monthly / daily / annual / hourly / negotiable
    salary_min          INTEGER,   -- 归一化为「月薪下限（元）」
    salary_max          INTEGER,
    salary_months       REAL,      -- 一年发几薪，默认 12
    salary_annual       INTEGER,   -- 年薪均值（元），排序与统计的主字段

    education           TEXT,
    education_rank      INTEGER,   -- 0 不限 / 1 大专 / 2 本科 / 3 硕士 / 4 博士
    experience          TEXT,
    experience_years    REAL,      -- 要求的最低年限，应届/不限记 0

    job_nature          TEXT,      -- 全职 / 实习 / 兼职
    is_campus           INTEGER DEFAULT 0,
    is_intern           INTEGER DEFAULT 0,
    is_fresh_graduate   INTEGER DEFAULT 0,
    is_management_trainee INTEGER DEFAULT 0,
    grad_year           TEXT,      -- 如 "26届"
    deadline            TEXT,      -- 投递截止日（能解析到才有）

    description         TEXT,
    benefits            TEXT,
    skills              TEXT,      -- JSON 数组，NLP 抽取结果
    skill_count         INTEGER DEFAULT 0,

    publish_date        TEXT,
    crawled_at          TEXT    NOT NULL,
    raw                 TEXT,

    UNIQUE (source, source_job_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_city        ON jobs(city);
CREATE INDEX IF NOT EXISTS idx_jobs_annual      ON jobs(salary_annual);
CREATE INDEX IF NOT EXISTS idx_jobs_edu         ON jobs(education_rank);
CREATE INDEX IF NOT EXISTS idx_jobs_campus      ON jobs(is_campus);
CREATE INDEX IF NOT EXISTS idx_jobs_intern      ON jobs(is_intern);
CREATE INDEX IF NOT EXISTS idx_jobs_source      ON jobs(source);
CREATE INDEX IF NOT EXISTS idx_jobs_dedup       ON jobs(dedup_key);
CREATE INDEX IF NOT EXISTS idx_jobs_publish     ON jobs(publish_date);
CREATE INDEX IF NOT EXISTS idx_jobs_industry    ON jobs(industry);

CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
    title, company, description, skills, city,
    content='jobs',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS jobs_ai AFTER INSERT ON jobs BEGIN
    INSERT INTO jobs_fts(rowid, title, company, description, skills, city)
    VALUES (new.id, new.title, new.company, new.description, new.skills, new.city);
END;

CREATE TRIGGER IF NOT EXISTS jobs_ad AFTER DELETE ON jobs BEGIN
    INSERT INTO jobs_fts(jobs_fts, rowid, title, company, description, skills, city)
    VALUES ('delete', old.id, old.title, old.company, old.description, old.skills, old.city);
END;

CREATE TRIGGER IF NOT EXISTS jobs_au AFTER UPDATE ON jobs BEGIN
    INSERT INTO jobs_fts(jobs_fts, rowid, title, company, description, skills, city)
    VALUES ('delete', old.id, old.title, old.company, old.description, old.skills, old.city);
    INSERT INTO jobs_fts(rowid, title, company, description, skills, city)
    VALUES (new.id, new.title, new.company, new.description, new.skills, new.city);
END;

-- 采集任务运行记录，用于前端控制台展示历史与失败原因
CREATE TABLE IF NOT EXISTS crawl_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    keyword       TEXT,
    city          TEXT,
    pages         INTEGER,
    status        TEXT NOT NULL,     -- running / success / partial / failed / blocked
    fetched       INTEGER DEFAULT 0,
    inserted      INTEGER DEFAULT 0,
    updated       INTEGER DEFAULT 0,
    message       TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT
);

-- 简历匹配用的原文存档。raw_text 里有姓名、电话、邮箱，
-- 所以它和其它个人数据一样按 user_id 隔离。
CREATE TABLE IF NOT EXISTS resumes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 0,
    name        TEXT,
    raw_text    TEXT NOT NULL,
    profile     TEXT,                -- JSON：抽取出的技能画像
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resumes_user ON resumes(user_id);
"""


def get_conn() -> sqlite3.Connection:
    """每个线程一个连接。FastAPI 的同步路由跑在线程池里，共享连接会报错。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# CREATE TABLE 块里，这些开头的行是约束而不是列定义
_NOT_A_COLUMN = ("primary", "unique", "foreign", "check", "constraint", "--")


def table_columns(table: str) -> set[str]:
    try:
        return {r["name"] for r in get_conn().execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def sync_columns(schema_sql: str) -> list[str]:
    """给已存在的表补上 schema 里新增的列，返回补了哪些。

    **必须在 executescript 之前调用。** 一条 `CREATE INDEX ... ON t(new_col)`
    碰上还没有 new_col 的老表会直接抛错，把整个初始化带崩——用户那边的现象
    就是升级完程序打不开了，而且错误信息指向索引，跟真正的原因（少一列）
    隔了一层。

    只加不减、不改类型：SQLite 的 ALTER 能力就这么多，而这已经覆盖了
    「新版本加了个字段」这个唯一常见的升级场景。
    """
    added: list[str] = []
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+)\s*\((.*?)\n\);",
                         schema_sql, re.S):
        table, body = m.group(1), m.group(2)
        have = table_columns(table)
        if not have:            # 表还不存在，交给 CREATE TABLE
            continue
        for raw in body.split("\n"):
            line = raw.split("--")[0].strip().rstrip(",").strip()
            if not line or line.lower().startswith(_NOT_A_COLUMN):
                continue
            # 一行可能写了多列：`degree TEXT, major TEXT, school TEXT`
            for piece in line.split(","):
                piece = piece.strip()
                if not piece or piece.lower().startswith(_NOT_A_COLUMN):
                    continue
                name = piece.split()[0]
                if name in have:
                    continue
                # ALTER ADD COLUMN 不接受 PRIMARY KEY / UNIQUE，也不接受非常量默认值
                safe = re.sub(r"\s+(PRIMARY KEY|UNIQUE)\b.*", "", piece, flags=re.I)
                try:
                    with transaction() as conn:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {safe}")
                    added.append(f"{table}.{name}")
                except sqlite3.OperationalError:
                    pass        # 加不上就跳过，别让升级卡死在这里
    return added


def init_db() -> None:
    conn = get_conn()
    sync_columns(SCHEMA)        # 先补列，再建表与索引
    conn.executescript(SCHEMA)
    conn.commit()


# --------------------------------------------------------------------------
# 去重
# --------------------------------------------------------------------------
_NOISE_RE = re.compile(r"[\s\(\)（）【】\[\]·、,，.。/\\|:：\-—_*#!！?？'\"“”]+")
_SUFFIX_RE = re.compile(
    r"(有限责任公司|股份有限公司|有限公司|集团有限公司|科技有限公司|公司|集团)$"
)


def normalize_company(name: str | None) -> str:
    """公司名归一：去掉后缀与噪声字符，让「字节跳动有限公司」和「字节跳动」认成同一家。"""
    if not name:
        return ""
    s = _NOISE_RE.sub("", name)
    prev = None
    while prev != s:  # 「XX科技有限公司」要连剥两层
        prev = s
        s = _SUFFIX_RE.sub("", s)
    return s.lower()


def make_dedup_key(title: str, company: str | None, city: str | None) -> str:
    """跨平台去重键：同一个岗位在三个站上挂三次，分析时会严重扭曲统计。"""
    parts = [
        _NOISE_RE.sub("", (title or "")).lower(),
        normalize_company(company),
        _NOISE_RE.sub("", (city or "")).lower(),
    ]
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        d = dict(r)
        if "skills" in d and isinstance(d["skills"], str):
            try:
                d["skills"] = json.loads(d["skills"])
            except (ValueError, TypeError):
                d["skills"] = []
        d.pop("raw", None)  # 原始报文体积大，不往前端送
        out.append(d)
    return out


def escape_fts(query: str) -> str:
    """把用户输入包成 FTS5 字符串字面量，避免引号/操作符导致语法错误。"""
    cleaned = query.replace('"', " ").strip()
    tokens = [t for t in cleaned.split() if t]
    if not tokens:
        return ""
    # trigram 分词器要求每个查询词至少 3 个字符，短词退化成 LIKE（见 api/jobs.py）
    return " AND ".join(f'"{t}"' for t in tokens)
