"""适配器自测：字段映射、风控识别、Cookie 门禁、限速。

全部用 mock 响应，**不向任何真实站点发请求**——测试不该给别人的服务器添麻烦，
也不该依赖对方接口当天是否可用。

`python -m tests.test_adapters`
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from backend.crawler.adapters import JsonApiAdapter, HtmlAdapter  # noqa: E402
from backend.crawler.base import (  # noqa: E402
    ConfigError, CrawlContext, CrawlError, RateLimiter, RiskControlDetected,
    dig, looks_like_risk_control, render_template,
)
from backend.nlp.normalize import normalize_job  # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}{(' — ' + str(hint)) if not cond and hint else ''}")


# --------------------------------------------------------------------------
print("\n[路径取值 dig]")
data = {"a": {"b": [{"c": 1}, {"c": 2}]}, "n": None, "z": 0}
check("嵌套路径", dig(data, "a.b[0].c") == 1)
check("数组索引", dig(data, "a.b[1].c") == 2)
check("越界返回默认值", dig(data, "a.b[9].c", "默认") == "默认")
check("缺失键返回默认值", dig(data, "x.y.z", None) is None)
check("None 值走默认", dig(data, "n", "兜底") == "兜底")
check("空路径返回原对象", dig(data, "") is data)

print("\n[参数模板]")
ctx = CrawlContext(keyword="Java", city="深圳", pages=1, extra={"city_code": "101280600", "page_size": 20})
check("关键词替换", render_template("{keyword}", ctx, 1) == "Java")
check("页码替换", render_template("{page}", ctx, 3) == "3")
check("页码从0起", render_template("{page0}", ctx, 3) == "2")
check("偏移量计算", render_template("{offset}", ctx, 3) == "40")
check("城市编码来自 extra", render_template("{city_code}", ctx, 1) == "101280600")
check("非字符串原样返回", render_template(123, ctx, 1) == 123)
check("含花括号的 JSON 不会炸", "{" in str(render_template('{"k":"{keyword}"}', ctx, 1)))

print("\n[风控识别]")
check("HTTP 403 判定拦截", looks_like_risk_control(403, "ok") is not None)
check("HTTP 429 判定拦截", looks_like_risk_control(429, "ok") is not None)
check("正文含「安全验证」", looks_like_risk_control(200, "请完成安全验证后继续") == "安全验证")
check("正文含「访问过于频繁」", looks_like_risk_control(200, "访问过于频繁，请稍后再试") is not None)
check("正文含 captcha", looks_like_risk_control(200, "Please solve the CAPTCHA") is not None)
check("正常响应不误判", looks_like_risk_control(200, '{"data":{"list":[]}}') is None)

print("\n[限速器]")


async def test_rate_limit():
    limiter = RateLimiter(min_interval=0.3, jitter=0)
    t0 = time.monotonic()
    await limiter.wait()
    await limiter.wait()
    await limiter.wait()
    return time.monotonic() - t0


elapsed = asyncio.run(test_rate_limit())
check(f"三次请求耗时 {elapsed:.2f}s（间隔生效）", elapsed >= 0.55)
check("间隔下限被强制拉回 0.5s", RateLimiter(min_interval=0.01).min_interval == 0.5)

# --------------------------------------------------------------------------
print("\n[JSON 适配器 —— 字段映射]")

FAKE_RESPONSE = {
    "status": "1",
    "resultbody": {
        "job": {
            "totalcount": 128,
            "items": [
                {
                    "jobId": "J20260001",
                    "jobName": "Java后端开发工程师（2026届校园招聘）",
                    "fullCompanyName": "示例科技有限公司",
                    "provideSalaryString": "15-25K·13薪",
                    "jobAreaString": "深圳·南山区",
                    "degreeString": "本科",
                    "workYearString": "应届毕业生",
                    "industryType1Str": "计算机软件",
                    "companySizeString": "500-999人",
                    "companyTypeString": "民营公司",
                    "jobDescribe": "负责后端服务开发，熟悉 Spring Boot、MySQL、Redis。投递截止时间：2026-04-30。",
                    "jobTags": ["五险一金", "年终奖"],
                    "issueDateString": "3天前",
                    "jobHref": "/job/J20260001.html",
                },
                {
                    "jobId": "J20260002",
                    "jobName": "前端开发实习生",
                    "fullCompanyName": "另一家公司",
                    "provideSalaryString": "200-300元/天",
                    "jobAreaString": "上海",
                    "degreeString": "本科",
                    "workYearString": "在校生",
                    "jobDescribe": "参与 Vue3 项目开发，实习期3个月，可转正。",
                    "jobHref": "https://example.com/job/2",
                },
            ],
        }
    },
}

CONFIG = {
    "name": "mocktest",
    "display_name": "模拟数据源",
    "type": "json_api",
    "enabled": True,
    "requires_cookie": False,
    "robots_mode": "off",
    "request": {"url": "https://mock.example.com/api/search",
                "params": {"keyword": "{keyword}", "pageNum": "{page}"}},
    "response": {
        "items_path": "resultbody.job.items",
        "total_path": "resultbody.job.totalcount",
        "url_prefix": "https://mock.example.com",
        "fields": {
            "source_job_id": "jobId",
            "title": "jobName",
            "company": ["fullCompanyName", "companyName"],
            "salary": "provideSalaryString",
            "city": "jobAreaString",
            "education": "degreeString",
            "experience": "workYearString",
            "industry": "industryType1Str",
            "company_size": "companySizeString",
            "company_type": "companyTypeString",
            "description": "jobDescribe",
            "benefits": "jobTags",
            "publish_date": "issueDateString",
            "url": "jobHref",
        },
    },
}


async def run_json_adapter(handler, config=None):
    adapter = JsonApiAdapter(config or CONFIG)
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await adapter.fetch_page(client, ctx, 1)


captured = {}


def ok_handler(request: httpx.Request) -> httpx.Response:
    captured["url"] = str(request.url)
    return httpx.Response(200, json=FAKE_RESPONSE)


result = asyncio.run(run_json_adapter(ok_handler))
check(f"取到 {len(result.items)} 条", len(result.items) == 2)
check("总数解析正确", result.total == 128)
check("模板参数进了 URL", "keyword=Java" in captured["url"] and "pageNum=1" in captured["url"])

r0 = result.items[0]
check("标题映射", r0["title"] == "Java后端开发工程师（2026届校园招聘）")
check("候选字段列表取到第一个非空", r0["company"] == "示例科技有限公司")
check("相对 URL 自动补全前缀", r0["url"] == "https://mock.example.com/job/J20260001.html")
check("绝对 URL 不重复补前缀", result.items[1]["url"] == "https://example.com/job/2")

print("\n[映射结果 → 清洗入库]")
rec = normalize_job(r0, "mocktest")
check("薪资归一为月薪区间", (rec["salary_min"], rec["salary_max"]) == (15000, 25000))
check("N薪识别", rec["salary_months"] == 13.0)
check(f"年薪 {rec['salary_annual']}", rec["salary_annual"] == 260000)
check("城市拆出", rec["city"] == "深圳")
check("区县拆出", rec["district"] == "南山区")
check("学历等级", rec["education_rank"] == 2)
check("应届经验归零", rec["experience_years"] == 0.0)
check("校招标签", rec["is_fresh_graduate"] == 1 and rec["is_campus"] == 1)
check("届别", rec["grad_year"] == "2026届")
check("投递截止日", rec["deadline"] == "2026-04-30")
check(f"技能抽取 {rec['skill_count']} 个", rec["skill_count"] >= 3)
check("福利数组拼成文本", "五险一金" in (rec["benefits"] or ""))
check("发布日期归一为 ISO", rec["publish_date"] and rec["publish_date"].count("-") == 2)

rec2 = normalize_job(result.items[1], "mocktest")
check("日薪识别", rec2["salary_kind"] == "daily")
check("实习标签", rec2["is_intern"] == 1)
check("工作性质=实习", rec2["job_nature"] == "实习")

# --------------------------------------------------------------------------
print("\n[风控与错误处理 —— 不做任何绕过]")


def risk_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>请完成安全验证后继续访问</html>")


try:
    asyncio.run(run_json_adapter(risk_handler))
    check("风控响应应抛异常", False, "居然没抛")
except RiskControlDetected as exc:
    msg = str(exc)
    check("抛出 RiskControlDetected", True)
    check("提示里说明不会绕过", "不会尝试绕过" in msg)
    check("提示里给了可执行的下一步", "Cookie" in msg and "min_interval" in msg)


def forbidden_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(403, text="Forbidden")


try:
    asyncio.run(run_json_adapter(forbidden_handler))
    check("403 应判为风控", False, "居然没抛")
except RiskControlDetected:
    check("403 判为风控并停止", True)


def html_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html><body>登录页</body></html>")


try:
    asyncio.run(run_json_adapter(html_handler))
    check("非 JSON 响应应报错", False)
except (CrawlError, RiskControlDetected) as exc:
    check(f"非 JSON 响应给出人话提示", "登录" in str(exc) or "JSON" in str(exc))

print("\n[Cookie 门禁]")


async def need_cookie():
    cfg = dict(CONFIG, name="needcookie", requires_cookie=True)
    adapter = JsonApiAdapter(cfg)
    async for _ in adapter.crawl(ctx):
        pass


try:
    asyncio.run(need_cookie())
    check("缺 Cookie 时应拒绝启动", False, "居然放行了")
except ConfigError as exc:
    check("缺 Cookie 时拒绝启动", True)
    check("提示里写明 Cookie 存放路径", "config/cookies/needcookie.txt" in str(exc))
    check("提示里写明获取方式", "DevTools" in str(exc))

print("\n[配置错误处理]")
try:
    asyncio.run(run_json_adapter(ok_handler, dict(CONFIG, request={})))
    check("缺 url 应报错", False)
except CrawlError as exc:
    check("缺 url 报错并指明字段", "request.url" in str(exc))


def bad_path_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"foo": "bar"})


bad_cfg = dict(CONFIG)
bad_cfg["response"] = dict(CONFIG["response"], items_path="not.a.list")
res = asyncio.run(run_json_adapter(bad_path_handler, bad_cfg))
check("路径取不到时返回空而非崩溃", res.items == [])

# --------------------------------------------------------------------------
print("\n[HTML 适配器]")

FAKE_HTML = """
<html><body>
  <div class="job-item">
    <h3 class="job-title">数据分析实习生</h3>
    <span class="company">测试公司</span>
    <span class="salary">180-260元/天</span>
    <span class="location">杭州</span>
    <a href="/jobs/1001">详情</a>
  </div>
  <div class="job-item">
    <h3 class="job-title">运营管培生</h3>
    <span class="company">另一公司</span>
    <span class="salary">8-12K</span>
    <span class="location">成都</span>
    <a href="/jobs/1002">详情</a>
  </div>
</body></html>
"""

HTML_CONFIG = {
    "name": "htmltest", "display_name": "HTML测试", "type": "html",
    "enabled": True, "requires_cookie": False, "robots_mode": "off",
    "request": {"url": "https://mock.example.com/list?page={page}"},
    "response": {
        "item_xpath": "//div[@class='job-item']",
        "url_prefix": "https://mock.example.com",
        "fields": {
            "title": ".//h3[@class='job-title']/text()",
            "company": ".//span[@class='company']/text()",
            "salary": ".//span[@class='salary']/text()",
            "city": ".//span[@class='location']/text()",
            "url": ".//a/@href",
        },
    },
}


async def run_html():
    adapter = HtmlAdapter(HTML_CONFIG)
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=FAKE_HTML))
    async with httpx.AsyncClient(transport=transport) as client:
        return await adapter.fetch_page(client, ctx, 1)


hres = asyncio.run(run_html())
check(f"XPath 提取到 {len(hres.items)} 条", len(hres.items) == 2)
check("标题正确", hres.items[0]["title"] == "数据分析实习生")
check("链接补全", hres.items[0]["url"] == "https://mock.example.com/jobs/1001")
hrec = normalize_job(hres.items[1], "htmltest")
check("管培生标签", hrec["is_management_trainee"] == 1)

print("\n" + "=" * 62)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  ✗ " + f)
    sys.exit(1)
print("全部通过")
