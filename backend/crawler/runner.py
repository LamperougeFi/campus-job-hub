"""数据源注册表 + 采集任务执行器。

职责：读配置 → 造适配器 → 逐页采集 → 清洗 → 入库 → 记录运行状态。
采集是长任务，所以边采边存：中途被风控打断时，已经采到的数据不会丢。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import yaml

from ..config import DEFAULT_MAX_PAGES, MAX_PAGES_HARD_LIMIT, SOURCES_FILE
from ..db import get_conn, transaction
from ..nlp.normalize import normalize_job
from .adapters import build_adapter
from .base import ConfigError, CrawlContext, CrawlError, RiskControlDetected

_INSERT_COLUMNS = [
    "source", "source_job_id", "dedup_key", "url", "title", "company", "company_size",
    "company_type", "industry", "city", "district", "salary_raw", "salary_kind",
    "salary_min", "salary_max", "salary_months", "salary_annual", "education",
    "education_rank", "experience", "experience_years", "job_nature", "is_campus",
    "is_intern", "is_fresh_graduate", "is_management_trainee", "grad_year", "deadline",
    "description", "benefits", "skills", "skill_count", "publish_date", "crawled_at", "raw",
]


# --------------------------------------------------------------------------
# 注册表
# --------------------------------------------------------------------------
def load_source_configs() -> list[dict[str, Any]]:
    if not SOURCES_FILE.exists():
        raise ConfigError(f"找不到数据源配置：{SOURCES_FILE}")
    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    sources = data.get("sources") or []
    if not isinstance(sources, list):
        raise ConfigError("sources.yaml 的 sources 必须是列表")
    return sources


def get_source_config(name: str) -> dict[str, Any]:
    for cfg in load_source_configs():
        if cfg.get("name") == name:
            return cfg
    raise ConfigError(f"没有名为 {name!r} 的数据源，请检查 config/sources.yaml")


def list_sources() -> list[dict[str, Any]]:
    """给前端用的数据源清单，附带 Cookie 是否就绪的状态。"""
    from ..config import CONFIG_DIR

    out = []
    for cfg in load_source_configs():
        name = cfg.get("name", "")
        cookie_path = CONFIG_DIR / "cookies" / f"{name}.txt"
        has_cookie = cookie_path.exists() and bool(cookie_path.read_text(encoding="utf-8").strip())
        out.append({
            "name": name,
            "display_name": cfg.get("display_name", name),
            "type": cfg.get("type", "json_api"),
            "enabled": bool(cfg.get("enabled", False)),
            "requires_cookie": bool(cfg.get("requires_cookie", False)),
            "has_cookie": has_cookie,
            "robots_mode": str(cfg.get("robots_mode", "warn")),
            "notes": (cfg.get("notes") or "").strip(),
            "cities": sorted((cfg.get("city_codes") or {}).keys()),
            "min_interval": (cfg.get("rate_limit") or {}).get("min_interval", 4.0),
        })
    return out


# --------------------------------------------------------------------------
# 入库
# --------------------------------------------------------------------------
def save_jobs(records: list[dict[str, Any]]) -> tuple[int, int]:
    """写库。同源同 ID 视为同一岗位，用 UPSERT 覆盖更新。

    返回 (新增数, 更新数)。
    """
    if not records:
        return 0, 0

    placeholders = ", ".join("?" for _ in _INSERT_COLUMNS)
    columns = ", ".join(_INSERT_COLUMNS)
    updates = ", ".join(
        f"{c}=excluded.{c}" for c in _INSERT_COLUMNS
        if c not in ("source", "source_job_id", "crawled_at")
    )
    sql = (
        f"INSERT INTO jobs ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT(source, source_job_id) DO UPDATE SET {updates}, crawled_at=excluded.crawled_at"
    )

    inserted = updated = 0
    with transaction() as conn:
        for rec in records:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE source=? AND source_job_id=?",
                (rec["source"], rec["source_job_id"]),
            ).fetchone()
            conn.execute(sql, [rec.get(c) for c in _INSERT_COLUMNS])
            if row:
                updated += 1
            else:
                inserted += 1
    return inserted, updated


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def start_run(source: str, keyword: str, city: str, pages: int) -> int:
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO crawl_runs (source, keyword, city, pages, status, started_at) "
            "VALUES (?, ?, ?, ?, 'running', ?)",
            (source, keyword, city, pages, _now()),
        )
        return int(cur.lastrowid)


def finish_run(run_id: int, status: str, fetched: int, inserted: int,
               updated: int, message: str | None = None) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE crawl_runs SET status=?, fetched=?, inserted=?, updated=?, "
            "message=?, finished_at=? WHERE id=?",
            (status, fetched, inserted, updated, message, _now(), run_id),
        )


def update_run_progress(run_id: int, fetched: int, inserted: int, updated: int) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE crawl_runs SET fetched=?, inserted=?, updated=? WHERE id=?",
            (fetched, inserted, updated, run_id),
        )


def list_runs(limit: int = 20) -> list[dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM crawl_runs ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
async def run_crawl(
    source: str,
    keyword: str = "",
    city: str = "",
    pages: int = DEFAULT_MAX_PAGES,
    run_id: int | None = None,
) -> dict[str, Any]:
    """执行一次采集。全程不抛异常给调用方，失败信息写进返回结果与运行记录。"""
    pages = max(1, min(int(pages), MAX_PAGES_HARD_LIMIT))
    cfg = get_source_config(source)

    if not cfg.get("enabled", False):
        raise ConfigError(
            f"数据源「{cfg.get('display_name', source)}」当前是关闭状态。\n"
            f"如需启用，请在 config/sources.yaml 中把它的 enabled 改为 true —— "
            f"改这一行代表你已阅读并接受该文件开头的合规说明。"
        )

    adapter = build_adapter(cfg)
    own_run = run_id is None
    if own_run:
        run_id = start_run(source, keyword, city, pages)

    ctx = CrawlContext(
        keyword=keyword or "",
        city=city or "",
        pages=pages,
        extra={
            "city_code": (cfg.get("city_codes") or {}).get(city, cfg.get("default_city_code", "")),
            "page_size": int((cfg.get("request") or {}).get("page_size", 20)),
        },
    )

    fetched = inserted = updated = 0
    status = "success"
    messages: list[str] = []

    try:
        async for result in adapter.crawl(ctx):
            fetched += len(result.items)
            if result.note:
                messages.append(result.note)

            records = []
            for raw in result.items:
                rec = normalize_job(raw, source)
                if rec:
                    records.append(rec)

            # sqlite3 是同步的，扔到线程里以免阻塞事件循环
            ins, upd = await asyncio.to_thread(save_jobs, records)
            inserted += ins
            updated += upd
            update_run_progress(run_id, fetched, inserted, updated)

        if adapter.warnings:
            messages.extend(adapter.warnings)
            status = "success"

    except RiskControlDetected as exc:
        status = "blocked"
        messages.append(str(exc))
    except (CrawlError, ConfigError) as exc:
        status = "partial" if inserted or updated else "failed"
        messages.append(str(exc))
    except Exception as exc:  # noqa: BLE001 - 兜底，避免后台任务静默死掉
        status = "partial" if inserted or updated else "failed"
        messages.append(f"未预期的错误：{type(exc).__name__}: {exc}")

    if fetched == 0 and status == "success":
        status = "success"
        messages.append("接口返回 0 条结果。可能是关键词太窄，或该源的响应结构已变（见 README「接口对不上怎么办」）。")

    message = "\n".join(m for m in messages if m) or None
    finish_run(run_id, status, fetched, inserted, updated, message)

    return {
        "run_id": run_id,
        "source": source,
        "status": status,
        "fetched": fetched,
        "inserted": inserted,
        "updated": updated,
        "message": message,
    }
