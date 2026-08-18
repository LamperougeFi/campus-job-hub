"""三类通用适配器：JSON 接口、HTML 页面、本地自检数据。

关键设计：**站点差异全部下沉到 YAML 配置，代码零改动**。

招聘站的接口地址、参数名、字段路径随时会变（这是它们的常态，不是意外）。
如果每个站写一个 Python 类，接口一改就得改代码、改测试、重新发版。
改成配置驱动后，接口变了只要改 config/sources.yaml 里的几行路径——
这是唯一能让这套东西活过三个月的架构。
"""
from __future__ import annotations

import json
import random
from typing import Any

import httpx

from .base import (
    BaseAdapter,
    CrawlContext,
    CrawlError,
    FetchResult,
    RiskControlDetected,
    dig,
    looks_like_risk_control,
    render_template,
)


def _first_non_empty(data: Any, paths: Any) -> Any:
    """字段映射支持写成候选列表，接口改字段名时多留一手。"""
    if isinstance(paths, str):
        return dig(data, paths)
    if isinstance(paths, (list, tuple)):
        for p in paths:
            val = dig(data, str(p))
            if val not in (None, "", [], {}):
                return val
    return None


class JsonApiAdapter(BaseAdapter):
    """对接返回 JSON 的搜索接口。"""

    async def fetch_page(self, client: httpx.AsyncClient, ctx: CrawlContext, page: int) -> FetchResult:
        req = self.config.get("request") or {}
        url = req.get("url")
        if not url:
            raise CrawlError(f"数据源 {self.name} 缺少 request.url 配置")
        url = render_template(url, ctx, page)

        await self.verify_robots(url)

        params = {k: render_template(v, ctx, page) for k, v in (req.get("params") or {}).items()}
        params = {k: v for k, v in params.items() if v not in (None, "")}
        method = str(req.get("method", "GET")).upper()

        json_body = req.get("json")
        if json_body is not None:
            json_body = json.loads(render_template(json.dumps(json_body, ensure_ascii=False), ctx, page))

        try:
            resp = await client.request(method, url, params=params, json=json_body)
        except httpx.HTTPError as exc:
            raise CrawlError(f"请求失败：{exc}") from exc

        signal = looks_like_risk_control(resp.status_code, resp.text)
        if signal:
            raise RiskControlDetected(
                f"「{self.display_name}」返回了风控/验证响应（命中：{signal}）。\n"
                f"本工具不会尝试绕过。可行的做法：\n"
                f"  1) 在浏览器里正常登录并完成一次验证，重新复制 Cookie 到 "
                f"config/cookies/{self.name}.txt；\n"
                f"  2) 把该源的 rate_limit.min_interval 调大（比如 10 秒）后隔一段时间再试；\n"
                f"  3) 减少单次采集页数。"
            )

        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise CrawlError(
                f"接口没有返回 JSON（可能已改版或需要登录）。响应开头：{resp.text[:200]!r}"
            ) from exc

        cfg = self.config.get("response") or {}
        items = dig(data, cfg.get("items_path", ""), []) or []
        if not isinstance(items, list):
            raise CrawlError(f"items_path 指向的不是列表：{cfg.get('items_path')!r}")

        total = dig(data, cfg.get("total_path", "")) if cfg.get("total_path") else None
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None

        fields: dict[str, Any] = cfg.get("fields") or {}
        base_url = cfg.get("url_prefix", "")

        mapped = []
        for it in items:
            row = {key: _first_non_empty(it, path) for key, path in fields.items()}
            if base_url and row.get("url") and not str(row["url"]).startswith("http"):
                row["url"] = base_url.rstrip("/") + "/" + str(row["url"]).lstrip("/")
            row["_raw"] = it
            mapped.append(row)

        page_size = int(ctx.extra.get("page_size", 20))
        has_more = len(items) >= page_size if total is None else page * page_size < total
        return FetchResult(items=mapped, total=total, has_more=has_more)


class HtmlAdapter(BaseAdapter):
    """对接 HTML 列表页，用 XPath 提取。

    XPath 用的是 lxml 内置能力，不额外依赖 cssselect。
    """

    async def fetch_page(self, client: httpx.AsyncClient, ctx: CrawlContext, page: int) -> FetchResult:
        from lxml import html as lxml_html

        req = self.config.get("request") or {}
        url = render_template(req.get("url", ""), ctx, page)
        if not url:
            raise CrawlError(f"数据源 {self.name} 缺少 request.url 配置")

        await self.verify_robots(url)

        params = {k: render_template(v, ctx, page) for k, v in (req.get("params") or {}).items()}
        params = {k: v for k, v in params.items() if v not in (None, "")}

        resp = await client.get(url, params=params)
        signal = looks_like_risk_control(resp.status_code, resp.text)
        if signal:
            raise RiskControlDetected(
                f"「{self.display_name}」返回了风控/验证页面（命中：{signal}）。本工具不会尝试绕过。"
            )

        cfg = self.config.get("response") or {}
        item_xpath = cfg.get("item_xpath")
        if not item_xpath:
            raise CrawlError(f"数据源 {self.name} 缺少 response.item_xpath 配置")

        tree = lxml_html.fromstring(resp.text)
        nodes = tree.xpath(item_xpath)
        fields: dict[str, Any] = cfg.get("fields") or {}
        base_url = cfg.get("url_prefix", "")

        mapped = []
        for node in nodes:
            row: dict[str, Any] = {}
            for key, expr in fields.items():
                exprs = expr if isinstance(expr, (list, tuple)) else [expr]
                for e in exprs:
                    try:
                        found = node.xpath(str(e))
                    except Exception:
                        continue
                    if found:
                        if isinstance(found[0], str):
                            row[key] = " ".join(str(f).strip() for f in found if str(f).strip())
                        else:
                            row[key] = " ".join(
                                f.text_content().strip() for f in found if f.text_content().strip()
                            )
                        if row.get(key):
                            break
            if base_url and row.get("url") and not str(row["url"]).startswith("http"):
                row["url"] = base_url.rstrip("/") + "/" + str(row["url"]).lstrip("/")
            if row.get("title"):
                mapped.append(row)

        return FetchResult(items=mapped, has_more=bool(mapped))


# --------------------------------------------------------------------------
# 自检数据集
# --------------------------------------------------------------------------
_SELFTEST_TRACKS = [
    # (方向, 岗位名候选, 技能池, 薪资基准月薪(本科应届), 岗位量权重)
    ("后端开发", ["Java后端开发工程师", "Go后端开发工程师", "后端研发工程师", "Python后端工程师"],
     ["Java", "Spring Boot", "MySQL", "Redis", "消息队列", "Kafka", "微服务", "分布式", "Docker", "Kubernetes", "Linux", "MyBatis"], 14000, 20),
    ("前端开发", ["前端开发工程师", "Web前端工程师", "大前端开发工程师", "小程序开发工程师"],
     ["JavaScript", "TypeScript", "Vue3", "React", "Webpack", "HTML5", "CSS3", "Node.js", "微信小程序", "前端工程化", "响应式布局"], 13000, 14),
    ("算法工程师", ["算法工程师", "机器学习工程师", "推荐算法工程师", "大模型算法工程师", "NLP算法工程师"],
     ["机器学习", "深度学习", "PyTorch", "TensorFlow", "自然语言处理", "大模型", "LLM", "推荐系统", "Python", "Transformer", "RAG"], 22000, 10),
    ("数据分析", ["数据分析师", "商业分析师", "数据运营专员", "BI工程师"],
     ["SQL", "Python", "Pandas", "数据分析", "统计学", "Tableau", "数据可视化", "Excel函数", "AB测试", "指标体系"], 11000, 12),
    ("测试开发", ["测试开发工程师", "软件测试工程师", "自动化测试工程师", "QA工程师"],
     ["自动化测试", "Selenium", "Pytest", "性能测试", "JMeter", "测试用例", "Python", "Linux", "缺陷管理"], 11000, 8),
    ("产品经理", ["产品经理", "产品运营", "数据产品经理", "B端产品经理"],
     ["需求分析", "竞品分析", "产品设计", "原型设计", "Axure", "项目管理", "数据分析", "沟通能力", "逻辑思维"], 12000, 10),
    ("运营", ["用户运营", "内容运营", "新媒体运营", "活动运营专员"],
     ["用户运营", "内容运营", "新媒体运营", "文案策划", "活动策划", "数据运营", "短视频运营", "沟通能力"], 8500, 12),
    ("嵌入式", ["嵌入式软件工程师", "硬件工程师", "FPGA开发工程师", "单片机开发工程师"],
     ["C语言", "嵌入式Linux", "STM32", "单片机", "FPGA", "Verilog", "电路设计", "驱动开发", "信号处理"], 12000, 9),
    ("财务金融", ["财务分析师", "审计助理", "投资研究员", "风控建模工程师"],
     ["财务分析", "财务报表", "审计", "Excel建模", "CPA", "投研", "风控建模", "统计学", "SQL"], 10000, 8),
    ("设计", ["UI设计师", "视觉设计师", "交互设计师", "平面设计师"],
     ["UI设计", "Figma", "Photoshop", "Illustrator", "交互设计", "视觉设计", "Sketch", "平面设计"], 9500, 7),
]

_SELFTEST_CITIES = [
    # (城市, 岗位量权重, 薪资系数)
    ("北京", 18, 1.28), ("上海", 17, 1.26), ("深圳", 15, 1.24), ("杭州", 12, 1.16),
    ("广州", 10, 1.08), ("成都", 7, 0.92), ("南京", 6, 0.98), ("武汉", 5, 0.90),
    ("西安", 4, 0.85), ("苏州", 4, 0.96), ("长沙", 3, 0.84), ("合肥", 3, 0.86),
    ("青岛", 2, 0.86), ("重庆", 2, 0.85), ("天津", 2, 0.88),
]

_SELFTEST_COMPANIES = [
    ("鸿蒙智联科技有限公司", "计算机软件", "民营/创业", "500-999人"),
    ("云枢数据技术股份有限公司", "互联网", "上市公司", "1000-9999人"),
    ("星河智能制造集团", "电子/半导体", "国企/央企", "10000人以上"),
    ("擎天信息技术有限公司", "IT服务", "民营/创业", "100-499人"),
    ("远洋金融控股集团", "银行/金融", "国企/央企", "10000人以上"),
    ("蓝海医疗科技有限公司", "医疗健康", "民营/创业", "500-999人"),
    ("华瑞新能源科技股份有限公司", "新能源", "上市公司", "1000-9999人"),
    ("嘉禾传媒文化有限公司", "文化传媒", "民营/创业", "100-499人"),
    ("锐思咨询（中国）有限公司", "专业服务/咨询", "外企", "500-999人"),
    ("北辰教育科技有限公司", "教育培训", "民营/创业", "100-499人"),
    ("环宇电子商务有限公司", "电子商务", "民营/创业", "1000-9999人"),
    ("中科智算研究院", "科研院所", "事业单位", "500-999人"),
    ("启明星辰网络技术有限公司", "网络安全", "上市公司", "1000-9999人"),
    ("长风汽车电子有限公司", "汽车", "外企", "10000人以上"),
    ("溪云软件（深圳）有限公司", "计算机软件", "民营/创业", "20-99人"),
]

_EDU_CHOICES = [("不限", 0.10), ("大专", 0.12), ("本科", 0.60), ("硕士", 0.16), ("博士", 0.02)]
_EDU_SALARY_COEF = {"不限": 0.82, "大专": 0.80, "本科": 1.0, "硕士": 1.28, "博士": 1.62}

_JD_TEMPLATE = """【岗位职责】
1. 参与{track}相关产品的设计与研发，承担核心模块的实现与优化；
2. 配合团队完成需求评审、方案设计与技术文档撰写；
3. 持续跟进业务反馈，优化{focus}，保障系统稳定运行；
4. 参与技术方案调研与内部分享，推动团队技术能力建设。

【任职要求】
1. {edu}及以上学历，计算机、软件工程、电子信息或相关专业优先；
2. 熟悉 {skills_main}，了解 {skills_extra}；
3. 具备良好的{soft}，能够独立分析并解决问题；
4. {exp_line}
5. 有开源项目、竞赛获奖或实习经历者优先考虑。

【我们提供】
{benefits}
"""

_BENEFITS_POOL = [
    "六险一金", "免费三餐", "年度体检", "带薪年假", "弹性工作", "定期团建",
    "股票期权", "租房补贴", "交通补贴", "节日福利", "培训津贴", "导师带教",
]
_SOFT_POOL = ["沟通能力与团队协作意识", "逻辑思维能力与学习能力", "责任心与抗压能力", "问题分析能力与主动性"]
_FOCUS_POOL = ["系统性能与稳定性", "用户体验与转化效率", "数据链路与计算效率", "研发效率与交付质量"]


def _weighted_choice(rng: random.Random, pairs: list[tuple[Any, float]]) -> Any:
    total = sum(w for _, w in pairs)
    r = rng.uniform(0, total)
    upto = 0.0
    for item, w in pairs:
        upto += w
        if r <= upto:
            return item
    return pairs[-1][0]


class SelfTestAdapter(BaseAdapter):
    """本地生成的自检数据集——**不联网，不代表真实岗位**。

    为什么内置它：没有它，用户拿到项目、还没配好任一站点的 Cookie 之前，
    搜索页、分析页、技能图谱、简历匹配全是空白，既没法验证系统是否装对，
    也没法判断这套东西值不值得配。数据按真实市场规律构造
    （一线城市溢价、算法岗高于测试岗、学历阶梯、校招占比），
    所以图表形态是可信的，但**每一条岗位都是编的**，前端会明确标注来源。
    """

    async def crawl(self, ctx: CrawlContext):
        rng = random.Random(ctx.extra.get("seed", 20260812))
        per_page = int(ctx.extra.get("page_size", 60))

        for page in range(1, ctx.pages + 1):
            items = [self._make_job(rng, ctx, page * 1000 + i) for i in range(per_page)]
            if ctx.keyword:
                kw = ctx.keyword.lower()
                items = [it for it in items
                         if kw in str(it["title"]).lower()
                         or kw in str(it["description"]).lower()
                         or kw in str(it["company"]).lower()]
            if ctx.city:
                items = [it for it in items if ctx.city in str(it["city"])]
            yield FetchResult(items=items, has_more=page < ctx.pages,
                              note="自检数据集：本地生成，非真实岗位")

    def _make_job(self, rng: random.Random, ctx: CrawlContext, seq: int) -> dict[str, Any]:
        track, titles, skill_pool, base_salary, _ = _weighted_choice(
            rng, [(t, t[4]) for t in _SELFTEST_TRACKS]
        )
        city, _, city_coef = _weighted_choice(rng, [(c, c[1]) for c in _SELFTEST_CITIES])
        company, industry, ctype, size = rng.choice(_SELFTEST_COMPANIES)
        edu = _weighted_choice(rng, _EDU_CHOICES)

        # 岗位形态：校招/实习/社招，按真实校招季比例
        roll = rng.random()
        if roll < 0.30:
            nature, prefix, exp = "实习", "实习生", "在校生可"
        elif roll < 0.62:
            nature, prefix, exp = "校招", "（2026届校园招聘）", "应届毕业生"
        else:
            nature, prefix, exp = "全职", "", rng.choice(["经验不限", "1-3年", "3-5年"])

        title = rng.choice(titles)
        if nature == "实习":
            title = title.replace("工程师", "实习生").replace("师", "实习生")
            if "实习" not in title:
                title += "实习生"
        elif nature == "校招":
            title = f"{title}{prefix}"

        # 薪资：基准 × 城市系数 × 学历系数 × 随机浮动
        coef = city_coef * _EDU_SALARY_COEF[edu] * rng.uniform(0.86, 1.18)
        if nature == "实习":
            day_rate = int(base_salary * coef / 21.75 / 100) * 100
            day_rate = max(120, min(day_rate, 800))
            salary = f"{day_rate}-{day_rate + rng.choice([50, 100, 150])}元/天"
        else:
            lo = int(base_salary * coef / 1000)
            hi = int(lo * rng.uniform(1.25, 1.65))
            months = rng.choice([12, 12, 12, 13, 13, 14, 15, 16])
            salary = f"{lo}-{hi}K" + (f"·{months}薪" if months != 12 else "")

        n_main = min(len(skill_pool), rng.randint(3, 5))
        picked = rng.sample(skill_pool, n_main)
        extra = rng.sample([s for s in skill_pool if s not in picked],
                           min(3, max(0, len(skill_pool) - n_main)))
        benefits = "、".join(rng.sample(_BENEFITS_POOL, rng.randint(4, 7)))

        exp_line = {
            "实习": "每周可到岗 4 天以上，实习期 3 个月起，表现优异可转正；",
            "校招": "2026 届应届毕业生，可接受毕业前实习者优先；",
            "全职": f"具备 {exp} 相关工作经验；",
        }[nature]

        description = _JD_TEMPLATE.format(
            track=track, edu=edu,
            skills_main="、".join(picked),
            skills_extra="、".join(extra) if extra else "相关技术栈",
            soft=rng.choice(_SOFT_POOL),
            focus=rng.choice(_FOCUS_POOL),
            exp_line=exp_line,
            benefits=benefits,
        )
        if nature in ("校招", "实习") and rng.random() < 0.45:
            month, day = rng.choice([(3, 15), (4, 30), (5, 20), (6, 10), (9, 30), (10, 31)])
            description += f"\n投递截止时间：2026-{month:02d}-{day:02d}，逾期不再接收简历。"

        days_ago = rng.randint(0, 45)
        return {
            "source_job_id": f"selftest-{seq}-{rng.randint(1000, 9999)}",
            "title": title,
            "company": company,
            "industry": industry,
            "company_type": ctype,
            "company_size": size,
            "city": city,
            "salary": salary,
            "education": edu,
            "experience": exp,
            "job_nature": nature,
            "description": description,
            "benefits": benefits,
            "publish_date": f"{days_ago}天前" if days_ago else "今天",
            "url": "",
        }


class TargetSampleAdapter(BaseAdapter):
    """目标方向岗位样本集——同样是本地生成的非真实数据，见 target_samples.py。

    与 SelfTestAdapter 的区别：那个是按市场规律随机生成的大批量数据，用来看统计形态；
    这个是逐条手工构造的小样本，每条对应画像打分里的一条规则，用来验证打分是否正确。
    """

    async def crawl(self, ctx: CrawlContext):
        from .target_samples import build_samples

        items = build_samples()
        if ctx.keyword:
            kw = ctx.keyword.lower()
            items = [it for it in items
                     if kw in str(it["title"]).lower() or kw in str(it["description"]).lower()]
        if ctx.city:
            items = [it for it in items if ctx.city in str(it["city"])]
        yield FetchResult(items=items, has_more=False,
                          note="目标方向样本集：本地生成，非真实招聘信息，仅用于验证打分规则")


ADAPTER_TYPES = {
    "json_api": JsonApiAdapter,
    "html": HtmlAdapter,
    "selftest": SelfTestAdapter,
    "target_sample": TargetSampleAdapter,
}


def build_adapter(config: dict[str, Any]) -> BaseAdapter:
    kind = str(config.get("type", "json_api"))
    cls = ADAPTER_TYPES.get(kind)
    if cls is None:
        raise CrawlError(f"未知的数据源类型：{kind}（可选：{', '.join(ADAPTER_TYPES)}）")
    return cls(config)
