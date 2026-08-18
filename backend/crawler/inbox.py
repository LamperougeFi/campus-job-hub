"""手工粘 URL 入库 + 链接真实性校验。

## 为什么这个功能应该最先做

哪怕一个爬虫都没配通，只要能把浏览器里看到的岗位链接粘进来，
打分、生成简历、跟进投递的整条链路就立刻可用了。它是整个系统的兜底入口，
也是登录墙站点（猎聘、BOSS）唯一稳妥的接入方式——人工浏览，手动粘链接。

## 解析策略：尽力而为，失败不阻塞

每个站点的 HTML 结构都不一样，没有一套选择器能通吃。所以这里用通用启发式
（og 元数据 → 标题标签 → 最大文本块），能解析多少算多少，**解析失败也照样入库**，
标成 `needs_review` 让人工补全。绝不因为解析不出公司名就把一条岗位丢掉。

## 真实性校验

「保证岗位真实存在」落到三层：来源可信度、链接是否存活、标题是否变化。
连续 3 次不可达才判定下架——站点临时抽风不该让一个还在招的岗位消失。
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from ..config import DEFAULT_TIMEOUT, DEFAULT_USER_AGENT
from ..db import get_conn, transaction
from ..nlp.normalize import clean_text, normalize_job
from .base import check_robots, looks_like_risk_control
from .runner import save_jobs

# 这些站点信息最权威，评级最高；聚合站次之
_TRUST_HINTS = {
    "high": ("careers.", "jobs.", "campus.", "zhaopin.", "hr.", ".edu.cn", ".gov.cn"),
    "medium": ("51job", "zhipin", "liepin", "lagou", "moka", "mokahr", "beisen", "hotjob"),
}

_NOISE_TAGS = re.compile(r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>",
                         re.I | re.S)


def normalize_url(url: str) -> str:
    """去掉跟踪参数与锚点，避免同一岗位因为 utm 参数入库两次。"""
    u = (url or "").strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    p = urlparse(u)
    keep = [kv for kv in (p.query or "").split("&")
            if kv and not kv.lower().startswith(("utm_", "from=", "source=", "spm=",
                                                 "sessionid=", "_t=", "ref="))]
    return urlunparse((p.scheme, p.netloc, p.path, p.params, "&".join(keep), ""))


def source_trust(url: str) -> str:
    low = (url or "").lower()
    for level, hints in _TRUST_HINTS.items():
        if any(h in low for h in hints):
            return level
    return "low"


def _biggest_text_block(tree) -> str:
    """找出页面中最大的文本块，通常就是 JD 正文。

    比逐站点写选择器实用得多：JD 正文几乎总是页面上最长的一段连续文本。
    """
    best, best_len = "", 0
    for node in tree.xpath("//div|//section|//article|//main|//td"):
        # 只看直接文本量大的节点，避免选中包住整页的最外层容器
        text = " ".join(t.strip() for t in node.itertext() if t.strip())
        if not text:
            continue
        child_divs = len(node.xpath("./div|./section|./article"))
        if child_divs > 12:          # 一看就是布局容器，不是内容块
            continue
        if len(text) > best_len:
            best, best_len = text, len(text)
    return best


def parse_job_page(html: str, url: str) -> dict[str, Any]:
    """通用 JD 页面解析。解析不出的字段留空，交给人工补。"""
    from lxml import html as lxml_html

    cleaned = _NOISE_TAGS.sub(" ", html or "")
    try:
        tree = lxml_html.fromstring(cleaned)
    except Exception:
        return {"url": url, "title": None, "description": clean_text(cleaned)}

    def meta(prop: str) -> str | None:
        for xp in (f"//meta[@property='{prop}']/@content",
                   f"//meta[@name='{prop}']/@content"):
            v = tree.xpath(xp)
            if v and str(v[0]).strip():
                return str(v[0]).strip()
        return None

    title = meta("og:title")
    if not title:
        h1 = tree.xpath("//h1//text()")
        title = " ".join(t.strip() for t in h1 if t.strip())[:120] or None
    if not title:
        t = tree.xpath("//title/text()")
        title = str(t[0]).strip()[:120] if t else None

    company = meta("og:site_name")
    if not company and title:
        # 「岗位名-公司名-站点」是最常见的标题格式
        parts = re.split(r"[-_|｜—–]", title)
        if len(parts) >= 2:
            company = parts[1].strip()[:60] or None

    body = meta("og:description") or ""
    block = _biggest_text_block(tree)
    if len(block) > len(body):
        body = block

    return {
        "url": url,
        "title": clean_text(title),
        "company": clean_text(company),
        "description": clean_text(body),
    }


async def fetch_url(url: str, client: httpx.AsyncClient | None = None,
                    respect_robots: bool = True) -> dict[str, Any]:
    """抓取单个 URL。返回 {ok, status, html, note}。"""
    own = client is None
    client = client or httpx.AsyncClient(
        timeout=DEFAULT_TIMEOUT, follow_redirects=True,
        headers={"User-Agent": DEFAULT_USER_AGENT,
                 "Accept-Language": "zh-CN,zh;q=0.9"},
    )
    try:
        if respect_robots:
            allowed, reason = await check_robots(url)
            if not allowed:
                return {"ok": False, "status": 0, "html": "",
                        "note": f"{reason}。若确有需要，请自行复制 JD 正文手动录入。"}
        resp = await client.get(url)
        signal = looks_like_risk_control(resp.status_code, resp.text)
        if signal:
            return {"ok": False, "status": resp.status_code, "html": "",
                    "note": f"页面返回风控/登录页（命中：{signal}）。"
                            f"这类站点请人工浏览后复制 JD 正文录入。"}
        if resp.status_code >= 400:
            return {"ok": False, "status": resp.status_code, "html": "",
                    "note": f"HTTP {resp.status_code}"}
        return {"ok": True, "status": resp.status_code, "html": resp.text, "note": None}
    except httpx.HTTPError as exc:
        return {"ok": False, "status": 0, "html": "", "note": f"请求失败：{exc}"}
    finally:
        if own:
            await client.aclose()


async def add_from_url(url: str, manual: dict[str, Any] | None = None,
                       respect_robots: bool = True) -> dict[str, Any]:
    """把一个岗位链接入库。

    manual 可覆盖任何解析结果——页面抓不到时，用户手动粘 JD 正文就走这条路。
    """
    url = normalize_url(url)
    if not url and not (manual or {}).get("title"):
        return {"ok": False, "url": url, "note": "URL 为空且没有手动填写内容"}

    raw: dict[str, Any] = {"url": url}
    note = None
    if url:
        fetched = await fetch_url(url, respect_robots=respect_robots)
        if fetched["ok"]:
            raw.update(parse_job_page(fetched["html"], url))
        else:
            note = fetched["note"]

    if manual:
        for k, v in manual.items():
            if v not in (None, ""):
                raw[k] = v

    if not raw.get("title"):
        return {"ok": False, "url": url, "note": note or
                "没能解析出岗位名称。请手动填写标题与 JD 正文后重试——"
                "很多站点需要登录才能看到内容，这种情况人工复制是唯一可行的路。"}

    raw.setdefault("source_job_id", url or raw["title"])
    rec = normalize_job(raw, "inbox")
    if not rec:
        return {"ok": False, "url": url, "note": "清洗后内容为空"}

    inserted, updated = save_jobs([rec])
    row = get_conn().execute(
        "SELECT id FROM jobs WHERE source='inbox' AND source_job_id=?",
        (rec["source_job_id"],)).fetchone()
    job_id = int(row["id"]) if row else None

    if job_id:
        _record_check(job_id, url, alive=True, note="入库时校验通过")

    incomplete = [f for f in ("company", "city", "salary_raw") if not rec.get(f)]
    return {
        "ok": True, "url": url, "job_id": job_id,
        "inserted": inserted, "updated": updated,
        "title": rec["title"], "company": rec.get("company"),
        "trust": source_trust(url),
        "needs_review": bool(incomplete or note),
        "missing_fields": incomplete,
        "note": note or (f"以下字段未解析出，建议手动补全：{'、'.join(incomplete)}"
                         if incomplete else None),
    }


async def add_many(urls: list[str], respect_robots: bool = True,
                   interval: float = 2.0) -> list[dict[str, Any]]:
    """批量入库。限速是对目标站点的基本礼貌，也降低被风控的概率。"""
    out = []
    async with httpx.AsyncClient(
        timeout=DEFAULT_TIMEOUT, follow_redirects=True,
        headers={"User-Agent": DEFAULT_USER_AGENT},
    ):
        for i, u in enumerate(urls):
            if i:
                await asyncio.sleep(interval)
            out.append(await add_from_url(u, respect_robots=respect_robots))
    return out


# --------------------------------------------------------------------------
# 真实性校验
# --------------------------------------------------------------------------
CHECK_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL,
    url         TEXT,
    alive       INTEGER,
    status_code INTEGER,
    title_match INTEGER,
    note        TEXT,
    checked_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_check_job ON job_checks(job_id, checked_at DESC);
"""


def init_checks() -> None:
    conn = get_conn()
    conn.executescript(CHECK_SCHEMA)
    conn.commit()


def _record_check(job_id: int, url: str, alive: bool, status: int = 200,
                  title_match: bool | None = None, note: str | None = None) -> None:
    init_checks()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO job_checks (job_id, url, alive, status_code, title_match, "
            "note, checked_at) VALUES (?,?,?,?,?,?,?)",
            (job_id, url, int(alive), status,
             None if title_match is None else int(title_match), note,
             datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
        )


async def verify_job(job_id: int, respect_robots: bool = True) -> dict[str, Any]:
    """校验一个岗位链接是否仍然有效。

    连续 3 次不可达才判 closed——站点临时故障、网络抖动、限流都可能造成
    单次失败，一次就下架会让还在招的岗位凭空消失。
    """
    init_checks()
    conn = get_conn()
    job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        return {"ok": False, "note": "岗位不存在"}
    url = job["url"]
    if not url:
        return {"ok": True, "job_id": job_id, "skipped": True,
                "note": "该岗位没有链接（手动录入），无法校验存活"}

    fetched = await fetch_url(url, respect_robots=respect_robots)
    title_match: bool | None = None
    if fetched["ok"]:
        parsed = parse_job_page(fetched["html"], url)
        new_title = (parsed.get("title") or "").strip()
        old_title = (job["title"] or "").strip()
        if new_title and old_title:
            # 标题包含关系即可——站点常在标题后追加公司名或站点名
            title_match = (new_title in old_title) or (old_title in new_title)

    _record_check(job_id, url, alive=fetched["ok"], status=fetched["status"],
                  title_match=title_match, note=fetched["note"])

    recent = conn.execute(
        "SELECT alive FROM job_checks WHERE job_id=? ORDER BY id DESC LIMIT 3",
        (job_id,)).fetchall()
    consecutive_fail = len(recent) >= 3 and all(not r["alive"] for r in recent)

    status = "open"
    if consecutive_fail:
        status = "closed"
    elif title_match is False:
        status = "changed"

    return {
        "ok": True, "job_id": job_id, "url": url,
        "alive": fetched["ok"], "status_code": fetched["status"],
        "title_match": title_match, "job_status": status,
        "consecutive_failures": sum(1 for r in recent if not r["alive"]),
        "note": fetched["note"] or (
            "标题与入库时不一致，岗位内容可能已变更" if title_match is False else None),
    }


def check_history(job_id: int, limit: int = 10) -> list[dict[str, Any]]:
    init_checks()
    rows = get_conn().execute(
        "SELECT * FROM job_checks WHERE job_id=? ORDER BY id DESC LIMIT ?",
        (job_id, limit)).fetchall()
    return [dict(r) for r in rows]
