"""检索 / 分析 / 简历匹配自测。依赖 test_crawl 先灌好自检数据。

`python -m tests.test_analysis`
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.analytics import engine                    # noqa: E402
from backend.db import get_conn, init_db                # noqa: E402
from backend.nlp.resume import match_jobs, parse_resume  # noqa: E402
from backend.query import JobFilter, filter_options, get_job, search_jobs  # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}{(' — ' + str(hint)) if not cond and hint else ''}")


init_db()
if get_conn().execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"] == 0:
    print("库里没有数据，请先运行：python -m tests.test_crawl")
    sys.exit(1)

# --------------------------------------------------------------------------
print("\n[关键词检索 — 短词是重点]")
for kw in ("后端", "前端", "算法", "实习", "运营", "测试"):
    r = search_jobs(JobFilter(keyword=kw, page_size=5))
    check(f"两字词「{kw}」命中 {r['total']} 条", r["total"] > 0)

for kw in ("数据分析", "机器学习", "产品经理"):
    r = search_jobs(JobFilter(keyword=kw, page_size=5))
    check(f"多字词「{kw}」命中 {r['total']} 条", r["total"] > 0)

r = search_jobs(JobFilter(keyword="后端 Java", page_size=5))
check(f"混合词「后端 Java」命中 {r['total']} 条（长短词各走各的路由）", r["total"] > 0)

r = search_jobs(JobFilter(keyword="这个词肯定搜不到xyz", page_size=5))
check("无结果时不报错", r["total"] == 0)

# --------------------------------------------------------------------------
print("\n[筛选条件]")
r = search_jobs(JobFilter(cities=["北京"], page_size=100))
check(f"按城市筛（北京 {r['total']} 条）", r["total"] > 0 and all(i["city"] == "北京" for i in r["items"]))

r = search_jobs(JobFilter(intern_only=True, page_size=50))
check(f"仅实习（{r['total']} 条）", r["total"] > 0 and all(i["is_intern"] == 1 for i in r["items"]))

r = search_jobs(JobFilter(campus_only=True, page_size=50))
check(f"仅校招（{r['total']} 条）", r["total"] > 0 and all(i["is_campus"] == 1 for i in r["items"]))

r = search_jobs(JobFilter(skills=["Java"], page_size=50))
check(f"按技能筛 Java（{r['total']} 条）", r["total"] > 0 and all("Java" in i["skills"] for i in r["items"]))
check("技能筛选不误命中 JavaScript",
      all(not (set(i["skills"]) == {"JavaScript"}) for i in r["items"]))

r = search_jobs(JobFilter(skills=["Vue", "React"], skills_mode="and", page_size=20))
check(f"技能 AND 模式（{r['total']} 条）",
      all("Vue" in i["skills"] and "React" in i["skills"] for i in r["items"]))

r = search_jobs(JobFilter(salary_min=200000, page_size=30))
check(f"年薪≥20万（{r['total']} 条）", all(i["salary_annual"] >= 200000 for i in r["items"]))

r = search_jobs(JobFilter(education_min_rank=3, page_size=30))
check(f"学历≥硕士（{r['total']} 条）", all(i["education_rank"] >= 3 for i in r["items"]))

r = search_jobs(JobFilter(experience_max=0, page_size=30))
check(f"零经验要求（{r['total']} 条）", r["total"] > 0 and all(i["experience_years"] == 0 for i in r["items"]))

r = search_jobs(JobFilter(sort="salary_desc", page_size=10))
sal = [i["salary_annual"] for i in r["items"] if i["salary_annual"]]
check("薪资降序排序正确", sal == sorted(sal, reverse=True))

r1 = search_jobs(JobFilter(page=1, page_size=10))
r2 = search_jobs(JobFilter(page=2, page_size=10))
check("分页不重复", not ({i["id"] for i in r1["items"]} & {i["id"] for i in r2["items"]}))

opts = filter_options()
check(f"筛选项：{len(opts['cities'])} 个城市 / {len(opts['industries'])} 个行业", len(opts["cities"]) > 5)

job = get_job(r1["items"][0]["id"])
check("岗位详情可取", job is not None and "also_on" in job)

# --------------------------------------------------------------------------
print("\n[分析引擎]")
ov = engine.overview()
check(f"概览：{ov['total']} 岗位 / {ov['companies']} 公司 / {ov['cities']} 城市", ov["total"] > 0)
check(f"薪资中位数 {ov['salary']['median']/10000:.1f}万", ov["salary"]["median"] > 0)
check("中位数不等于平均数（分布右偏，说明统计没被平均数带偏）",
      ov["salary"]["median"] != ov["salary"]["mean"])

sal = engine.salary_by_group(group_by="city", limit=10)
check(f"按城市薪资分组（{len(sal['items'])} 组）", len(sal["items"]) > 3)
check("分组内四分位递增", all(g["p25"] <= g["median"] <= g["p75"] for g in sal["items"]))

hist = engine.salary_histogram()
check(f"薪资直方图 {len(hist['bins'])} 个区间", len(hist["bins"]) > 0)
check("直方图总数与样本数一致",
      sum(b["count"] for b in hist["bins"]) + hist["overflow"] == hist["stats"]["count"])

edu = engine.education_ladder()
ranks = [e["rank"] for e in edu["items"]]
check(f"学历阶梯 {len(edu['items'])} 级", len(edu["items"]) >= 3)
check("学历按等级排序", ranks == sorted(ranks))

city = engine.city_analysis(limit=10)
check(f"城市分析 {len(city['items'])} 个", len(city["items"]) > 3)
check("城市按岗位量降序", [c["count"] for c in city["items"]] == sorted([c["count"] for c in city["items"]], reverse=True))

sk = engine.skill_ranking(limit=20)
check(f"技能排行 TOP{len(sk['items'])}：{'、'.join(s['skill'] for s in sk['items'][:5])}", len(sk["items"]) > 10)
check("技能带薪资中位数", all(s["median_salary"] > 0 for s in sk["items"][:10]))
check("技能带类别标签", all(s["category_label"] for s in sk["items"][:10]))

co = engine.skill_cooccurrence(top_n=15)
check(f"技能共现：{len(co['nodes'])} 节点 / {len(co['links'])} 连边", len(co["links"]) > 5)
check("共现强度在 0~1", all(0 < l["strength"] <= 1 for l in co["links"]))

gap = engine.skill_gap_by_track()
check(f"方向技能对比 {len(gap['items'])} 个方向", len(gap["items"]) > 2)

camp = engine.campus_analysis()
check(f"校招构成：实习 {camp['composition']['intern']} / 应届 {camp['composition']['fresh']}",
      camp["composition"]["total"] > 0)
check(f"届别分布 {len(camp['grad_years'])} 项", len(camp["grad_years"]) > 0)
check(f"招聘量 TOP 公司 {len(camp['top_companies'])} 家", len(camp["top_companies"]) > 3)
check("实习与应届薪资分开统计",
      camp["intern_salary"]["median"] != camp["fresh_salary"]["median"])

tr = engine.publish_trend()
check(f"发布趋势 {len(tr['items'])} 周", len(tr["items"]) > 0)

print("\n[筛选后再分析 — 验证「先筛后析」]")
all_med = engine.overview().get("salary", {}).get("median", 0)
bj_med = engine.overview(JobFilter(cities=["北京"])).get("salary", {}).get("median", 0)
check(f"全库中位数 {all_med/10000:.1f}万 vs 北京 {bj_med/10000:.1f}万（应不同）", all_med != bj_med)

# 回归用例：早期版本在 overview 里硬编码「排除实习岗」，
# 用户勾选「只看实习」时两个条件互斥，薪资统计直接查空变成空白。
ov_all = engine.overview()
ov_intern = engine.overview(JobFilter(intern_only=True))
check("默认口径标注为「已排除实习」", ov_all["salary_excludes_intern"] is True)
check("筛实习岗时不再排除实习", ov_intern["salary_excludes_intern"] is False)
check(f"筛实习岗时薪资统计有值（中位 {ov_intern['salary']['median']}）",
      ov_intern["salary"]["count"] > 0 and ov_intern["salary"]["median"] > 0)
check("实习岗薪资明显低于全职（口径不同，本就不该混比）",
      ov_intern["salary"]["median"] < ov_all["salary"]["median"])

hist_intern = engine.salary_histogram(JobFilter(intern_only=True))
check(f"筛实习岗时直方图也有数据（{hist_intern['stats']['count']} 个样本）",
      hist_intern["stats"]["count"] > 0)

# --------------------------------------------------------------------------
print("\n[简历解析与匹配]")
RESUME = """
张某某    男    2026届本科毕业生    计算机科学与技术专业
求职意向：后端开发工程师

专业技能：
- 熟练掌握 Java，熟悉 Spring Boot、MyBatis 框架
- 熟悉 MySQL 数据库，了解 Redis 缓存
- 掌握 Linux 常用命令，会用 Git 进行版本控制
- 了解 Docker 容器化部署

项目经历：
校园二手交易平台（2025.03-2025.09）
使用 Spring Boot + MySQL 开发后端接口，用 Redis 做热点数据缓存，
基于 RESTful API 规范设计接口，项目部署在阿里云服务器上。

英语六级，具备良好的沟通能力和团队协作精神。
"""

p = parse_resume(RESUME)
check(f"识别技能 {p['skill_count']} 个：{'、'.join(p['skills'][:8])}", p["skill_count"] >= 6)
check("识别学历为本科", p["education"] == "本科")
check("识别为应届生", p["is_fresh_graduate"] is True)
check("命中 Java", "Java" in p["skills"])
check("命中 Spring", "Spring" in p["skills"])
check("命中 MySQL", "MySQL" in p["skills"])
check("按类别分组", len(p["by_category"]) > 2)

m = match_jobs(RESUME, JobFilter(campus_only=True), limit=10)
check(f"扫描 {m['candidates_scanned']} 个候选岗位", m["candidates_scanned"] > 20)
check(f"返回 {len(m['items'])} 个推荐", len(m["items"]) > 0)

scores = [i["score"] for i in m["items"]]
check(f"分数降序（{scores[0]:.0f} → {scores[-1]:.0f}）", scores == sorted(scores, reverse=True))
check("分数在 0~100", all(0 <= s <= 100 for s in scores))

top = m["items"][0]
check(f"最佳匹配：{top['title']}（{top['score']:.0f}分）", top["score"] > 50)
check(f"给出命中技能 {top['matched_skills']}", len(top["matched_skills"]) > 0)
check("给出评分拆解", set(top["breakdown"]) == {"skill", "education", "experience", "city", "campus"})
check("拆解各项之和≈总分",
      abs(sum([top["breakdown"]["skill"] * 0.55, top["breakdown"]["education"] * 0.15,
               top["breakdown"]["experience"] * 0.15, top["breakdown"]["city"] * 0.10,
               top["breakdown"]["campus"] * 0.05]) - top["score"]) < 0.5)

check(f"给出技能缺口建议 {len(m['skill_gaps'])} 项：{'、'.join(g['skill'] for g in m['skill_gaps'][:5])}",
      len(m["skill_gaps"]) > 0)
check("缺口建议按优先级排序",
      [g["missing_in"] * g["weight"] for g in m["skill_gaps"]]
      == sorted([g["missing_in"] * g["weight"] for g in m["skill_gaps"]], reverse=True))
check(f"给出文字建议 {len(m['advice'])} 条", len(m["advice"]) > 0)
for a in m["advice"]:
    print(f"      · {a}")

print("\n[城市偏好影响打分]")
m_bj = match_jobs(RESUME, JobFilter(campus_only=True), preferred_cities=["北京"], limit=5)
non_bj = [i for i in m_bj["items"] if i["city"] != "北京"]
check("非期望城市的城市分为 0", all(i["breakdown"]["city"] == 0 for i in non_bj) if non_bj else True)

print("\n[空简历不崩溃]")
m_empty = match_jobs("", JobFilter(), limit=5)
check("空简历有兜底提示", len(m_empty["advice"]) > 0)

print("\n" + "=" * 62)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  ✗ " + f)
    sys.exit(1)
print("全部通过")
