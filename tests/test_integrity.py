"""岗位可信度与硬门槛自测。

这类规则最大的失败模式不是「漏判」而是「误伤」：把正常岗位标成骗局，
用户就会开始无视所有红牌，等于把功能关掉了。所以负样本比正样本更重要，
下面负样本的数量是正样本的两倍。

    python -m tests.test_integrity
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.matching.integrity import assess, summarize   # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}"
          f"{(' — ' + str(hint)) if not cond and hint else ''}")


def job(title="产品经理", desc="", company="某公司", **kw):
    return {"title": title, "description": desc, "company": company, **kw}


# ==========================================================================
print("\n=== 正样本：应当被标出来 ===")

r = assess(job(desc="入职需缴纳服装费 800 元，离职后退还。工作轻松，五险一金。"))
check("收费类 → 高度可疑", r.trust == "suspect", r.trust)
check("给出证据原文", r.risks and r.risks[0]["evidence"][0], r.risks)
check("证据里能看到上下文而不只是关键词",
      len(r.risks[0]["evidence"][0]) > len("服装费"), r.risks[0]["evidence"])

r = assess(job(desc="有意者请先加微信详聊，微信号 abc123，待遇面议。"))
check("绕开平台私聊 → 至少留意", r.trust in ("caution", "suspect"), r.trust)

r = assess(job(desc="无需经验月入过万，日结高薪，包吃包住高薪，欢迎应届生。"))
check("高薪低门槛话术 → 高度可疑（多条累计）", r.trust == "suspect", r.trust)

r = assess(job(desc="需自备车辆用于客户拜访，差旅费自行垫付后报销。"))
check("需自己垫钱 → 留意", r.trust == "caution", r.trust)

r = assess(job(desc="岗位职责：负责产品设计。", salary_min=3000, salary_max=30000,
               salary_raw="3-30K"))
check("空洞 JD + 超宽薪资区间 → 被标出", r.risks, r.trust)

# ---------- 硬门槛 ----------
r = assess(job(desc="要求：限本市户籍，全日制本科以上学历。"))
check("户籍门槛被识别", any(b["key"] == "hukou" for b in r.blockers), r.blockers)
check("硬门槛不影响可信度（两个维度正交）", r.trust == "ok", r.trust)

r = assess(job(desc="仅限应届毕业生，须签订三方协议。"))
keys = {b["key"] for b in r.blockers}
check("三方协议门槛被识别", "tripartite" in keys, keys)
check("严格应届限制被识别", "fresh_only_strict" in keys, keys)

r = assess(job(desc="限男性，年龄不超过 30 岁。"))
keys = {b["key"] for b in r.blockers}
check("性别限制被识别", "gender" in keys, keys)
check("年龄限制被识别", "age" in keys, keys)

# ---------- 择业期的关键分支 ----------
r = assess(job(desc="仅限应届毕业生（含择业期内、毕业两年内的留学回国人员）。"))
check("同时写了应届限制与择业期 → 不当作门槛",
      not any(b["key"] == "fresh_only_strict" for b in r.blockers), r.blockers)
check("但会提示去确认一句", any("择业期" in n for n in r.notes), r.notes)


# ==========================================================================
print("\n=== 负样本：绝不能误伤 ===")

NORMAL = [
    ("标准校招 JD",
     "2026 届校园招聘。岗位职责：负责数据中心 DCIM 产品的需求分析与方案设计，"
     "参与产品规划。任职要求：本科及以上学历，计算机相关专业，"
     "有产品实习经历者优先。我们提供五险一金、补充商业保险、免费班车。"),
    ("提到押金但说的是业务",
     "负责租赁业务系统的设计，涉及押金退还流程、账期管理等模块的产品设计。"),
    ("提到培训但是公司给员工的",
     "公司提供完善的新人培训体系，入职后有为期三个月的带教培训，费用全免。"),
    ("提到年龄但不是限制",
     "我们的团队平均年龄 28 岁，氛围年轻，鼓励创新。"),
    ("提到微信但是产品业务",
     "负责微信小程序端的产品设计与迭代，需熟悉微信生态。"),
    ("高薪但写清了职级",
     "P7 级别，薪资 40-60K·16薪，要求 8 年以上大型工业软件产品经验。"),
    ("薪资区间宽但 JD 详实",
     "岗位职责：\n1. 负责智能制造 MES 产品线的规划与落地；\n"
     "2. 对接生产、质量、设备等业务部门梳理需求；\n"
     "3. 输出 PRD 并推动研发交付；\n4. 跟踪线上数据持续优化。\n"
     "任职要求：\n1. 本科及以上，工业工程/自动化/计算机相关专业；\n"
     "2. 熟悉精益生产理念；\n3. 有 MES/WMS 项目经验优先。"),
    ("要求驾照的销售岗但不需垫资",
     "负责区域客户拜访与关系维护。公司统一配车并承担全部差旅费用。"),
    ("正常提到保证金相关业务",
     "负责供应链金融产品设计，熟悉保证金账户、授信额度等业务概念。"),
    ("外企 JD 带英文",
     "Responsibilities: Own the product roadmap for DCIM solutions. "
     "Requirements: Bachelor degree or above, fluent English."),
]

for name, text in NORMAL:
    r = assess(job(desc=text))
    check(f"不误判：{name}", r.trust == "ok",
          f"{r.trust} / {[x['label'] for x in r.risks]}")

# 硬门槛的负样本要单独看：正常 JD 里不该冒出门槛
for name, text in NORMAL[:6]:
    r = assess(job(desc=text))
    check(f"不误报门槛：{name}", not r.blockers,
          [b["label"] for b in r.blockers])


# ==========================================================================
print("\n=== 汇总与序列化 ===")
items = [
    {"integrity": assess(job(desc="入职需缴纳培训费。")).as_dict()},
    {"integrity": assess(job(desc="限本市户籍。")).as_dict()},
    {"integrity": assess(job(desc="正常的岗位描述，负责产品设计与需求分析。")).as_dict()},
]
s = summarize(items)
check("汇总统计三档", s["counts"]["suspect"] == 1 and s["counts"]["ok"] == 2, s["counts"])
check("汇总列出高频门槛", s["top_blockers"] and s["top_blockers"][0][1] == 1, s["top_blockers"])

d = assess(job(desc="入职需缴纳培训费，限本市户籍。")).as_dict()
check("序列化字段齐全",
      {"trust", "trust_label", "blockers", "risks", "notes"} <= set(d), list(d))
check("trust_label 是中文", d["trust_label"] == "高度可疑", d["trust_label"])

# 空 JD 不该崩
for bad in ({}, {"title": None, "description": None}, job(desc="")):
    try:
        assess(bad)
        ok = True
    except Exception as e:  # noqa: BLE001
        ok = False
        print("   异常:", e)
    check("空/残缺岗位不崩溃", ok)


print("\n" + "=" * 60)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  -", f)
    sys.exit(1)
print("岗位可信度：全部通过")
