"""NLP 层自测。不依赖 pytest，直接 `python -m tests.test_nlp` 即可跑。

薪资解析是整个分析模块的地基，这里的用例全部取自三大招聘站的真实写法。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.nlp.salary import parse_salary, format_salary          # noqa: E402
from backend.nlp.skills import extract_skills                        # noqa: E402
from backend.nlp import tagging                                      # noqa: E402

_failures: list[str] = []


def check(label: str, actual, expected):
    ok = actual == expected
    if not ok:
        _failures.append(f"{label}\n    期望: {expected}\n    实际: {actual}")
    print(f"  {'OK  ' if ok else 'FAIL'} {label}")


def approx(label: str, actual, expected, tol=1):
    ok = actual is not None and abs(actual - expected) <= tol
    if not ok:
        _failures.append(f"{label}\n    期望: ~{expected}\n    实际: {actual}")
    print(f"  {'OK  ' if ok else 'FAIL'} {label}")


# --------------------------------------------------------------------------
print("\n[薪资解析]")

s = parse_salary("15-25K·13薪")
check("15-25K·13薪 → 月薪区间", (s.min_monthly, s.max_monthly), (15000, 25000))
check("15-25K·13薪 → 13薪", s.months, 13.0)
approx("15-25K·13薪 → 年薪", s.annual, 260000)

s = parse_salary("1.5-2.5万")
check("1.5-2.5万 → 月薪区间", (s.min_monthly, s.max_monthly), (15000, 25000))
check("1.5-2.5万 → 判为月薪", s.kind, "monthly")

s = parse_salary("15-30万/年")
check("15-30万/年 → 折月薪", (s.min_monthly, s.max_monthly), (12500, 25000))
check("15-30万/年 → 判为年薪", s.kind, "annual")
approx("15-30万/年 → 年薪", s.annual, 225000)

s = parse_salary("8千-1.2万")
check("8千-1.2万 → 月薪区间", (s.min_monthly, s.max_monthly), (8000, 12000))

s = parse_salary("200-400元/天")
check("200-400元/天 → 判为日薪", s.kind, "daily")
approx("200-400元/天 → 折月薪下限", s.min_monthly, 4350, tol=5)

s = parse_salary("面议")
check("面议 → negotiable", s.kind, "negotiable")
check("面议 → 无数字", s.annual, None)

s = parse_salary("10000-15000元/月")
check("10000-15000元/月", (s.min_monthly, s.max_monthly), (10000, 15000))

s = parse_salary("15-25K")
check("15-25K 无N薪 → 12薪", s.months, 12.0)

s = parse_salary("5千以下")
check("5千以下 → 只有上界", (s.min_monthly, s.max_monthly), (None, 5000))

s = parse_salary("2万以上")
check("2万以上 → 只有下界", (s.min_monthly, s.max_monthly), (20000, None))

s = parse_salary("6-8K·15薪")
check("6-8K·15薪 → 15薪", s.months, 15.0)
approx("6-8K·15薪 → 年薪", s.annual, 105000)

check("格式化回显", format_salary(parse_salary("15-25K·13薪")), "15K-25K·13薪")

# 「20个月经验」不该被当成 20 薪
s = parse_salary("8-10K")
check("纯区间不误判N薪", s.months, 12.0)

# --------------------------------------------------------------------------
print("\n[技能抽取]")

sk = extract_skills("Java后端开发工程师", "熟悉 Spring Boot、MySQL、Redis，了解 Kubernetes 与消息队列")
for expect in ("Java", "Spring", "MySQL", "Redis", "Kubernetes", "消息队列"):
    check(f"命中 {expect}", expect in sk, True)
check("不误命中 JavaScript", "JavaScript" in sk, False)

sk = extract_skills("前端开发", "精通 JavaScript / TypeScript，熟悉 Vue3 与 React")
check("JS 命中", "JavaScript" in sk, True)
check("TS 命中", "TypeScript" in sk, True)
check("Vue 命中", "Vue" in sk, True)
check("不误命中 Java", "Java" in sk, False)

sk = extract_skills("数据分析师", "熟悉 Python、R、SQL，掌握统计学与数据可视化")
check("列表中的单字母 R 命中", "R" in sk, True)
check("统计学命中", "统计学" in sk, True)

sk = extract_skills("产品经理", "负责需求分析与竞品分析，输出PRD文档，具备良好的沟通能力")
check("需求分析命中", "需求分析" in sk, True)
check("沟通能力命中", "沟通能力" in sk, True)

sk = extract_skills("算法工程师", "从事大模型微调与RAG应用，熟悉PyTorch")
check("大模型命中", "大模型" in sk, True)
check("PyTorch 命中", "PyTorch" in sk, True)

# --------------------------------------------------------------------------
print("\n[校招标签]")

t = tagging.detect_campus_tags("2026届校园招聘-后端开发工程师", "面向2026届应届毕业生")
check("识别校招", t["is_campus"], 1)
check("识别应届", t["is_fresh_graduate"], 1)
check("识别届别", t["grad_year"], "2026届")

t = tagging.detect_campus_tags("数据分析实习生", "每周到岗4天，可转正")
check("识别实习", t["is_intern"], 1)
check("实习也算校招池", t["is_campus"], 1)

t = tagging.detect_campus_tags("管理培训生", "轮岗培养")
check("识别管培生", t["is_management_trainee"], 1)

t = tagging.detect_campus_tags("高级Java工程师", "5年以上经验，非应届")
check("非应届不打标", t["is_fresh_graduate"], 0)

# 回归用例：几乎每份 JD 都有「有实习经历者优先」，早期版本因此把全部岗位误判成实习岗
t = tagging.detect_campus_tags(
    "Java高级开发工程师", "全职",
    "任职要求：5年以上经验；有实习经历或竞赛获奖者优先考虑。",
)
check("正文「有实习经历者优先」不误判为实习岗", t["is_intern"], 0)
check("正文「有实习经历者优先」不误判为校招", t["is_campus"], 0)

t = tagging.detect_campus_tags(
    "前端开发实习生", "实习",
    "实习期3个月起，每周可到岗4天，表现优异可转正。",
)
check("正文强表述能确认实习岗", t["is_intern"], 1)

t = tagging.detect_campus_tags(
    "后端开发工程师", "",
    "面向2026届应届毕业生，校园招聘专用通道。",
)
check("正文强表述能确认校招", t["is_fresh_graduate"], 1)
check("正文里也能取到届别", t["grad_year"], "2026届")

# --------------------------------------------------------------------------
print("\n[字段归一]")

check("学历-本科", tagging.parse_education("本科及以上"), ("本科", 2))
check("学历-硕士", tagging.parse_education("硕士研究生"), ("硕士", 3))
check("学历-不限", tagging.parse_education("学历不限"), ("不限", 0))

check("经验-应届", tagging.parse_experience("应届毕业生")[1], 0.0)
check("经验-1到3年", tagging.parse_experience("1-3年")[1], 1.0)
check("经验-5年以上", tagging.parse_experience("5年以上")[1], 5.0)
check("经验-不限", tagging.parse_experience("经验不限")[1], 0.0)

check("地点-带区", tagging.parse_location("深圳·南山区·科技园"), ("深圳", "南山区"))
check("地点-带市字", tagging.parse_location("上海市浦东新区"), ("上海", "浦东新区"))
check("地点-纯城市", tagging.parse_location("杭州"), ("杭州", None))

check("公司性质-国企", tagging.parse_company_type("国企"), "国企/央企")
check("公司性质-外企", tagging.parse_company_type("外资(欧美)"), "外企")

check("截止日", tagging.parse_deadline("投递截止时间：2026-03-15，逾期不候"), "2026-03-15")

# --------------------------------------------------------------------------
print("\n" + "=" * 60)
if _failures:
    print(f"失败 {len(_failures)} 项：\n")
    for f in _failures:
        print("  ✗ " + f)
    sys.exit(1)
print("全部通过")
