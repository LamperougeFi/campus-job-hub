"""择业期识别与画像打分引擎自测。

这两个模块是「岗位雷达」的核心，也是最容易在后续改动中被悄悄改坏的地方——
打分规则错了不会报错，只会给出看起来合理但实际错误的排序。

`python -m tests.test_matching`
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.nlp.graduate_window import (  # noqa: E402
    detect_graduate_window, detect_overseas_background,
)
from backend.matching.scorer import (  # noqa: E402
    _detect_company_type, load_profile, score_job,
)

_failures: list[str] = []
GRAD = date(2025, 7, 1)          # 本人毕业年月


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}{(' — ' + str(hint)) if not cond and hint else ''}")


# ==========================================================================
print("\n[择业期识别 — 四档判定]")

g = detect_graduate_window(
    "数据中心产品经理（2027届校园招聘）",
    "本次招聘面向毕业证书落款年度 2 年内的高校毕业生，不对其是否有工作经历、缴纳社保作限制。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check(f"明示择业期 → strong（命中「{g.evidence[:14] if g.evidence else ''}…」）", g.level == "strong")

g = detect_graduate_window(
    "工业软件产品经理", "本次招聘面向 2026 届及 2025 届高校毕业生，不限工作经历。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check("「不限工作经历」→ strong", g.level == "strong")
check("解析出届别", "2025届" in (g.grad_classes or []))

g = detect_graduate_window(
    "校园招聘", "国内院校毕业生为 2025 届。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check("届别点名本人落款年度 → strong", g.level == "strong")

print("\n[境外时间区间解析 — 本项目最容易出错的地方]")

g = detect_graduate_window(
    "数字化产品经理",
    "境外院校毕业生取得学历学位时间为 2024年1月 至 2026年7月，须提供国外学历学位认证。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check("区间覆盖 2025-07 → overseas_covered", g.level == "overseas_covered")
check(f"解析出区间 {g.window_start} ~ {g.window_end}",
      g.window_start == "2024-01-01" and g.window_end == "2026-07-28")
check("标记为已覆盖", g.covered is True)

g = detect_graduate_window(
    "信息化产品经理（校园招聘）",
    "国（境）外院校毕业生须于 2026年1月 至 2027年12月 期间取得学位证书。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check("区间不覆盖 → not_covered（而非 social）", g.level == "not_covered")
check("打分时按 social 计（0 分）", g.score_key == "social")
check("标记为未覆盖", g.covered is False)
check("说明里点破「看着像校招实际投不了」", "投不了" in (g.note or ""))

g = detect_graduate_window(
    "产品经理", "国（境）外院校毕业生须在 2024年1月1日 至 2026年12月31日 期间取得学位证书。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check("带日的完整区间也能解析", g.level == "overseas_covered")

g = detect_graduate_window(
    "产品经理", "欢迎留学回国人员投递，需提供教育部留学服务中心认证。",
    graduation=GRAD, diploma_year=2025, window_until_year=2027,
)
check("提到境外但无区间 → campus_generic 并提示需确认", g.level == "campus_generic")

print("\n[其余档位]")

g = detect_graduate_window("产品经理", "面向 2027 届应届毕业生的校园招聘。",
                           graduation=GRAD, diploma_year=2025, window_until_year=2027)
check("泛校招 → campus_generic", g.level == "campus_generic")

g = detect_graduate_window("B端产品经理", "负责企业级 SaaS 平台的产品规划与迭代。",
                           graduation=GRAD, diploma_year=2025, window_until_year=2027)
check("无任何校招信号 → social", g.level == "social")

g = detect_graduate_window("产品经理", "仅限当年应届毕业生，不接受往届。",
                           graduation=GRAD, diploma_year=2025, window_until_year=2027)
check("明确排除往届 → social（不被泛校招信号救回）", g.level == "social")

print("\n[简历侧：境外背景与认证状态]")
b = detect_overseas_background("曼彻斯特大学 University of Manchester 硕士，教育部留学服务中心《国外学历学位认证书》已办妥。")
check("识别境外学历", b["overseas"] is True)
check("识别认证已办妥", b["credential_ready"] is True)

b = detect_overseas_background("曼彻斯特大学硕士，正在办理学历认证。")
check("未办妥时不误判", b["credential_ready"] is False)

# ==========================================================================
print("\n[公司类型判定]")
profile = load_profile()
for name, expect in [
    ("上海宝信软件股份有限公司", "soe_local"),
    ("中国电子科技集团公司第三十二研究所", "soe_central"),
    ("上海电气集团股份有限公司", "soe_local"),
    ("上海卫宁健康科技集团股份有限公司", "listed_private"),
    ("施耐德电气（中国）有限公司", "foreign"),
    ("上海某网络科技有限公司", "other"),
]:
    got = _detect_company_type(name, "", profile)
    check(f"{name[:16]} → {got}", got == expect, f"期望 {expect}")

# ==========================================================================
print("\n[画像打分 — 正向维度]")

BASE = {
    "title": "数据中心产品经理（2027届校园招聘）",
    "company": "上海宝信软件股份有限公司",
    "city": "上海",
    "description": "负责 DCIM 动环监控产品规划，涉及 PUE 优化与液冷。"
                   "本次招聘面向毕业证书落款年度 2 年内的高校毕业生，不对其是否有工作经历作限制。",
    "experience_years": 0.0, "salary_max": 30000, "is_intern": 0, "skills": '["DCIM","数据中心"]',
}
r = score_job(dict(BASE))
check(f"满分岗位得 {r.score} 分 → A 档", r.tier == "A_must_apply")
check("职能 tier1 拿满 25", r.breakdown["role_match"] == 25)
check("行业主赛道拿满 20", r.breakdown["industry_match"] == 20)
check("择业期 strong 拿满 20", r.breakdown["graduate_window"] == 20)
check("零经验要求拿满 15", r.breakdown["experience_fit"] == 15)
check("上海拿满 10", r.breakdown["location"] == 10)
check("无扣分项", not r.penalties)
check("给出匹配理由", len(r.reasons) >= 3)

r2 = score_job(dict(BASE, title="产品经理"))
check(f"tier2 职能只拿 18（{r2.breakdown['role_match']}）", r2.breakdown["role_match"] == 18)

r3 = score_job(dict(BASE, title="数据分析师"))
check("非目标职能拿 0", r3.breakdown["role_match"] == 0)

print("\n[画像打分 — 负向扣分]")

def penalty_of(job_patch, key):
    r = score_job(dict(BASE, **job_patch))
    return next((p for p in r.penalties if p["key"] == key), None), r

p, r = penalty_of({"description": BASE["description"] + "本岗位为劳务派遣用工，派遣至甲方现场。"}, "dispatch")
check(f"劳务派遣 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -40)

p, r = penalty_of({"description": BASE["description"] + "需配合项目进行海外出差。"}, "overseas_travel")
check(f"海外出差 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -25)

p, r = penalty_of({"title": "数据中心运维工程师", "description": BASE["description"] + "需倒班驻场。"}, "wrong_role")
check(f"非目标职能 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -20)

p, r = penalty_of({"salary_max": 11000}, "below_min_salary")
check(f"薪资低于落户下限 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -20)

p, r = penalty_of({"experience_years": 6.0}, "exp_over_5y")
check(f"经验超 5 年 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -15)

p, r = penalty_of({"title": "产品实习生", "is_intern": 1}, "intern_post")
check(f"实习岗 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -30)

p, r = penalty_of({"description": BASE["description"] + "薪资构成为底薪加提成，业绩提成上不封顶。"}, "pure_sales")
check(f"纯销售 {p['points'] if p else 0:+.0f}", p is not None and p["points"] == -15)

# 关键回归：投不了的校招岗必须被压下去
p, r = penalty_of({
    "title": "信息化产品经理（校园招聘）",
    "description": "负责智慧城市产品设计。国（境）外院校毕业生须于 2026年1月 至 2027年12月 期间取得学位证书。",
}, "graduate_window_not_covered")
check(f"「像校招但投不了」被扣 {p['points'] if p else 0:+.0f} 分", p is not None and p["points"] == -25)
check(f"扣分后跌出 A/B 档（{r.score} 分 → {r.tier}）", r.tier == "C_archive")

print("\n[地点硬排除]")
r = score_job(dict(BASE, city="深圳"))
check("异地标记为 excluded", r.excluded is True)
check("档位为 X_excluded", r.tier == "X_excluded")
check("地点分为 0", r.breakdown["location"] == 0)
check("但仍算出总分（让用户知道它存在）", r.score > 0)
check("给出排除原因", "深圳" in (r.exclude_reason or ""))

print("\n[认证状态提示]")
r = score_job(dict(BASE))
has_cred_warning = any("认证" in w for w in r.warnings)
cred_ready = (load_profile().get("candidate") or {}).get("credential_report_ready")
check(f"认证已办妥（{cred_ready}）时不再提示", (not cred_ready) == has_cred_warning)

print("\n" + "=" * 62)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  ✗ " + f)
    sys.exit(1)
print("全部通过")
