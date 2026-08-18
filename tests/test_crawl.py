"""采集层端到端自测：跑一次自检数据源，验证「采集 → 清洗 → 入库 → 可查」全链路。

`python -m tests.test_crawl`
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.db import get_conn, init_db      # noqa: E402
from backend.crawler.runner import list_sources, run_crawl   # noqa: E402

_failures: list[str] = []


def check(label: str, actual, expected):
    ok = actual == expected
    if not ok:
        _failures.append(f"{label}: 期望 {expected}，实际 {actual}")
    print(f"  {'OK  ' if ok else 'FAIL'} {label}")


def check_true(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}{(' — ' + str(hint)) if not cond and hint else ''}")


async def main() -> None:
    init_db()
    conn = get_conn()
    conn.execute("DELETE FROM jobs WHERE source='selftest'")
    conn.commit()

    print("\n[数据源清单]")
    sources = list_sources()
    names = {s["name"] for s in sources}
    check_true("包含 selftest", "selftest" in names)
    check_true("包含目标样本集", "selftest_target" in names)
    check_true("包含三大商业站点", {"zhipin", "zhilian", "job51"} <= names)

    # 本地生成的源默认开启（开箱即用）；**任何需要联网的源都必须默认关闭**，
    # 启用动作本身即代表用户已阅读合规说明。
    LOCAL_SOURCES = {"selftest", "selftest_target"}
    for s in sources:
        if s["name"] in LOCAL_SOURCES:
            check_true(f"{s['display_name']} 默认开启", s["enabled"] is True)
        else:
            check_true(f"{s['display_name']} 默认关闭", s["enabled"] is False)

    print("\n[采集自检数据集]")
    result = await run_crawl("selftest", keyword="", city="", pages=6)
    print(f"    状态={result['status']} 抓取={result['fetched']} "
          f"新增={result['inserted']} 更新={result['updated']}")
    check("采集成功", result["status"], "success")
    check_true("抓到数据", result["fetched"] > 300, f"实际 {result['fetched']}")
    check_true("入库成功", result["inserted"] > 300, f"实际 {result['inserted']}")

    print("\n[入库数据质量]")
    row = conn.execute("SELECT COUNT(*) c FROM jobs WHERE source='selftest'").fetchone()
    total = row["c"]
    check_true("库中有岗位", total > 300, f"实际 {total}")

    r = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE source='selftest' AND salary_annual IS NOT NULL"
    ).fetchone()
    ratio = r["c"] / total
    check_true(f"薪资解析覆盖率 {ratio:.1%}", ratio > 0.95, f"仅 {ratio:.1%}")

    r = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE source='selftest' AND skill_count > 0"
    ).fetchone()
    ratio = r["c"] / total
    check_true(f"技能抽取覆盖率 {ratio:.1%}", ratio > 0.95, f"仅 {ratio:.1%}")

    r = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE source='selftest' AND city IS NOT NULL"
    ).fetchone()
    check_true(f"城市解析覆盖率 {r['c']/total:.1%}", r["c"] / total > 0.98)

    r = conn.execute("SELECT COUNT(*) c FROM jobs WHERE source='selftest' AND is_campus=1").fetchone()
    campus_ratio = r["c"] / total
    check_true(f"校招岗占比 {campus_ratio:.1%}（应在 50%~80%）", 0.5 < campus_ratio < 0.85)

    r = conn.execute("SELECT COUNT(*) c FROM jobs WHERE source='selftest' AND is_intern=1").fetchone()
    check_true(f"识别出实习岗 {r['c']} 条", r["c"] > 50)

    r = conn.execute("SELECT COUNT(*) c FROM jobs WHERE source='selftest' AND deadline IS NOT NULL").fetchone()
    check_true(f"解析出投递截止日 {r['c']} 条", r["c"] > 10)

    print("\n[市场规律是否可信]")

    def avg(where: str) -> float | None:
        r = conn.execute(
            f"SELECT AVG(salary_annual) a FROM jobs WHERE source='selftest' AND is_intern=0 AND {where}"
        ).fetchone()["a"]
        return r

    bj, xa = avg("city='北京'"), avg("city='西安'")
    check_true(
        f"北京({bj/10000:.1f}万) 高于 西安({xa/10000:.1f}万)" if bj and xa else "一线城市薪资更高",
        bool(bj and xa and bj > xa),
        f"北京={bj} 西安={xa}",
    )

    ms, bs = avg("education='硕士'"), avg("education='本科'")
    check_true(
        f"硕士({ms/10000:.1f}万) 高于 本科({bs/10000:.1f}万)" if ms and bs else "学历薪资阶梯成立",
        bool(ms and bs and ms > bs),
        f"硕士={ms} 本科={bs}",
    )

    print("\n[FTS5 中文检索]")
    # trigram 分词器按 3 字符滑窗建索引，因此**查询词短于 3 个字符时一律返回空**。
    # 这是它的固有限制，不是 bug。下面两组断言把这件事显式记录下来：
    # 长词走 FTS5 索引，两字词必须靠 query.py 的混合路由兜住。
    from backend.query import JobFilter, search_jobs

    for kw in ("数据分析", "校园招聘", "工程师"):
        rows = conn.execute(
            "SELECT COUNT(*) c FROM jobs_fts WHERE jobs_fts MATCH ?", (f'"{kw}"',)
        ).fetchone()
        check_true(f"FTS5 索引直接命中「{kw}」{rows['c']} 条", rows["c"] > 0)

    for kw in ("后端", "算法", "实习"):
        fts_only = conn.execute(
            "SELECT COUNT(*) c FROM jobs_fts WHERE jobs_fts MATCH ?", (f'"{kw}"',)
        ).fetchone()["c"]
        routed = search_jobs(JobFilter(keyword=kw, page_size=1))["total"]
        check_true(
            f"两字词「{kw}」：FTS5 裸查 {fts_only} 条 → 混合路由救回 {routed} 条",
            routed > 0,
        )
        check_true(f"　　（确认 FTS5 对「{kw}」确实无能为力，路由不是白加的）", fts_only == 0)

    print("\n[UPSERT 去重]")
    before = conn.execute("SELECT COUNT(*) c FROM jobs WHERE source='selftest'").fetchone()["c"]
    result2 = await run_crawl("selftest", keyword="", city="", pages=6)
    after = conn.execute("SELECT COUNT(*) c FROM jobs WHERE source='selftest'").fetchone()["c"]
    check("重复采集不新增记录", after, before)
    check_true(f"重复采集走更新路径（更新 {result2['updated']} 条）", result2["updated"] > 300)

    print("\n[未启用的源应被拒绝]")
    try:
        await run_crawl("zhipin", keyword="Java", pages=1)
        check_true("拒绝未启用的源", False, "居然没报错")
    except Exception as exc:
        check_true("拒绝未启用的源并给出提示", "enabled" in str(exc), str(exc)[:80])

    print("\n[样例数据]")
    sample = conn.execute(
        "SELECT title, company, city, salary_raw, salary_annual, education, "
        "job_nature, skills FROM jobs WHERE source='selftest' AND is_campus=1 LIMIT 3"
    ).fetchall()
    for s in sample:
        skills = json.loads(s["skills"])[:6]
        print(f"    · {s['title']} | {s['company']} | {s['city']} | {s['salary_raw']} "
              f"(年薪≈{s['salary_annual']/10000:.1f}万) | {s['education']} | {s['job_nature']}")
        print(f"      技能: {', '.join(skills)}")

    print("\n" + "=" * 62)
    if _failures:
        print(f"失败 {len(_failures)} 项：")
        for f in _failures:
            print("  ✗ " + f)
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    asyncio.run(main())
