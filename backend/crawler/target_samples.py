"""目标方向岗位样本集（本地生成，**非真实招聘信息**）。

用途有两个：

  1. **验证打分引擎**。每一条样本都对应画像打分里的一条规则——择业期四档、
     六类负向扣分、地点硬排除——所以跑一遍雷达就能看出规则是否全部生效。
  2. **让雷达页在没配任何真实数据源时也有东西可看**。

公司名取自真实存在的企业（与 profile 的目标公司清单对应，便于对照），
但**岗位、薪资、JD 全部为虚构样例**，每条 JD 开头都带【样例数据】标记，
且入库来源为 selftest_target，前端会显红标。不可用于实际投递决策。
"""
from __future__ import annotations

from typing import Any

_MARK = "【样例数据·非真实招聘信息】"

# 每条样本末尾的 _expect 注释说明它用来验证哪条规则
SAMPLES: list[dict[str, Any]] = [
    # ---------- A 档：明示择业期 + 主赛道 + 国企 + 上海 ----------
    {
        "title": "数据中心产品经理（2027届校园招聘）",
        "company": "上海宝信软件股份有限公司",
        "city": "上海·宝山区",
        "salary": "20-30K·14薪",
        "education": "硕士",
        "experience": "经验不限",
        "job_nature": "校招",
        "industry": "工业软件",
        "description": _MARK + """
负责数据中心基础设施管理（DCIM）产品的规划与设计，覆盖动环监控、PUE 能效优化、
液冷与精密空调等模块，参与工业互联网平台在智算中心场景的落地。

任职要求：
1. 硕士及以上学历，计算机、自动化、电子信息相关专业；
2. 了解数据中心、IDC、机房基础设施或工业软件领域；
3. 具备需求分析、PRD撰写与原型设计能力；
4. 本次招聘面向毕业证书落款年度 2 年内的高校毕业生，不对其是否有工作经历、
   缴纳社保作限制（依据沪人社就〔2024〕309号）。
""",
    },  # _expect: strong 择业期 / tier1 职能 / datacenter 行业 / 国企 / 上海 → A

    # ---------- A 档：境外时间区间**覆盖** 2025-07 ----------
    {
        "title": "数字化产品经理（智能制造方向）",
        "company": "上海电气集团股份有限公司",
        "city": "上海·闵行区",
        "salary": "18-28K·13薪",
        "education": "硕士",
        "experience": "1-3年",
        "job_nature": "校招",
        "industry": "智能制造",
        "description": _MARK + """
负责智能制造与工业互联网方向的数字化产品规划，推动数字孪生、MES 与产线数字化落地。

招聘对象：
境外院校毕业生取得学历学位时间为 2024年1月 至 2026年7月，须提供教育部留学服务中心
《国外学历学位认证书》。国内院校毕业生为 2026 届、2027 届。

任职要求：熟悉工业软件或智能制造业务，具备 B端产品 设计经验，有需求调研与竞品分析能力。
""",
    },  # _expect: overseas_covered（2025-07 落在区间内）→ A

    # ---------- 陷阱：境外时间区间**不覆盖** 2025-07 ----------
    {
        "title": "信息化产品经理（校园招聘）",
        "company": "上海仪电集团有限公司",
        "city": "上海·徐汇区",
        "salary": "16-24K·13薪",
        "education": "硕士",
        "experience": "经验不限",
        "job_nature": "校招",
        "industry": "智慧城市",
        "description": _MARK + """
负责智慧城市与智慧园区方向的信息化产品设计，参与数字化转型项目。

招聘对象：
国（境）外院校毕业生须于 2026年1月 至 2027年12月 期间取得学位证书，
并提供国外学历学位认证。国内院校毕业生为 2027 届。
""",
    },  # _expect: not_covered —— 看着像校招，2025-07 毕业实际投不了

    # ---------- 劳务派遣：一票否决 ----------
    {
        "title": "DCIM产品专员",
        "company": "某数据科技（上海）有限公司",
        "city": "上海·浦东新区",
        "salary": "15-20K",
        "education": "本科",
        "experience": "1-3年",
        "job_nature": "全职",
        "industry": "数据中心",
        "description": _MARK + """
负责数据中心动环监控系统的产品支持与需求对接，参与机房运维平台迭代。
本岗位为劳务派遣用工，与第三方人力资源有限公司签订劳动合同，派遣至甲方现场工作。
""",
    },  # _expect: dispatch -40

    # ---------- 海外出差：硬性冲突 ----------
    {
        "title": "解决方案经理（数据中心方向）",
        "company": "施耐德电气（中国）有限公司",
        "city": "上海·静安区",
        "salary": "25-40K",
        "education": "本科",
        "experience": "1-3年",
        "job_nature": "全职",
        "industry": "电气自动化",
        "description": _MARK + """
负责数据中心 UPS 供配电与精密空调解决方案的售前支持，参与客户方案设计与技术交流。
需配合项目进度进行海外出差，年均海外派驻约 2-3 个月，接受 international travel。
要求英语可作为工作语言。
""",
    },  # _expect: overseas_travel -25，外企 +8

    # ---------- 误召回：非目标职能 ----------
    {
        "title": "数据中心运维工程师",
        "company": "万国数据服务有限公司",
        "city": "上海·青浦区",
        "salary": "12-18K",
        "education": "本科",
        "experience": "1-3年",
        "job_nature": "全职",
        "industry": "数据中心",
        "description": _MARK + """
负责 IDC 机房日常巡检、动环设备值班监控与故障处理，执行倒班制度，需驻场作业。
熟悉 UPS、精密空调、配电系统运行维护。
""",
    },  # _expect: wrong_role -20（运维工程师/值班/倒班/驻场/机房巡检）

    # ---------- 薪资低于落户社保基数下限 ----------
    {
        "title": "产品专员（数字化方向）",
        "company": "上海某信息技术有限公司",
        "city": "上海·杨浦区",
        "salary": "8-11K",
        "education": "本科",
        "experience": "经验不限",
        "job_nature": "全职",
        "industry": "企业服务",
        "description": _MARK + """
参与企业数字化转型项目的需求梳理与产品文档撰写，协助推进 SaaS 平台迭代。
""",
    },  # _expect: below_min_salary -20（上限 11K < 12K）

    # ---------- 经验要求超标 ----------
    {
        "title": "高级AI产品经理",
        "company": "上海某智能科技有限公司",
        "city": "上海·浦东新区",
        "salary": "40-60K·15薪",
        "education": "硕士",
        "experience": "5-10年",
        "job_nature": "全职",
        "industry": "人工智能",
        "description": _MARK + """
负责 AI 产品线整体规划，带领团队完成大模型应用在数据中心场景的落地，
要求具备完整的 B端产品 全生命周期管理经验与团队管理能力。
""",
    },  # _expect: exp_over_5y -15，但 tier1 职能 + 行业分高

    # ---------- 异地：硬排除 ----------
    {
        "title": "AI产品经理（DCIM方向）",
        "company": "某科技股份有限公司",
        "city": "深圳·南山区",
        "salary": "25-35K·14薪",
        "education": "硕士",
        "experience": "1-3年",
        "job_nature": "全职",
        "industry": "数据中心",
        "description": _MARK + """
负责 DCIM 动环监控产品的 AI 能力建设，推动智能运维与 PUE 优化算法落地，
熟悉数据中心基础设施业务，具备 B端产品 设计经验。
""",
    },  # _expect: X_excluded（各项都匹配但不在上海，必须让用户看见而非静默丢弃）

    # ---------- 实习岗 ----------
    {
        "title": "AI产品经理实习生",
        "company": "上海某人工智能有限公司",
        "city": "上海·徐汇区",
        "salary": "200-300元/天",
        "education": "硕士",
        "experience": "在校生",
        "job_nature": "实习",
        "industry": "人工智能",
        "description": _MARK + """
参与 AI 产品的需求调研与竞品分析，撰写产品文档，实习期 3 个月起，每周到岗 4 天，
表现优异可转正。
""",
    },  # _expect: intern_post -30

    # ---------- 纯销售 ----------
    {
        "title": "解决方案销售经理",
        "company": "某信息技术（上海）有限公司",
        "city": "上海·长宁区",
        "salary": "10-15K",
        "education": "本科",
        "experience": "1-3年",
        "job_nature": "全职",
        "industry": "IT服务",
        "description": _MARK + """
负责数据中心相关产品的市场拓展，完成销售指标，主动拓展客户资源，
薪资构成为底薪加提成，业绩提成上不封顶。
""",
    },  # _expect: pure_sales -15 + below_min_salary（上限15K不触发）

    # ---------- 普通社招：无任何校招信号 ----------
    {
        "title": "B端产品经理",
        "company": "上海某网络科技有限公司",
        "city": "上海·黄浦区",
        "salary": "20-30K",
        "education": "本科",
        "experience": "3-5年",
        "job_nature": "全职",
        "industry": "企业服务",
        "description": _MARK + """
负责企业级 SaaS 平台的产品规划与迭代，完成 PRD撰写、原型设计与数据埋点方案，
推动中台能力建设与数字化转型项目落地。
""",
    },  # _expect: social 择业期 0 分，tier1 职能

    # ---------- 央企 + 明示不限工作经历 ----------
    {
        "title": "工业软件产品经理（2026届及2025届）",
        "company": "中国电子科技集团公司第三十二研究所",
        "city": "上海·嘉定区",
        "salary": "18-26K·14薪",
        "education": "硕士",
        "experience": "经验不限",
        "job_nature": "校招",
        "industry": "电子信息",
        "description": _MARK + """
负责工业软件与数字孪生方向的产品规划，参与智能制造与仿真平台建设。

本次招聘面向 2026 届及 2025 届高校毕业生，不限工作经历，
境外院校毕业生须提供教育部留学服务中心《国外学历学位认证书》。
""",
    },  # _expect: strong（"不限工作经历" + 2025届）/ 央企 → A

    # ---------- 医疗信息化：次要赛道 ----------
    {
        "title": "医疗AI产品经理",
        "company": "上海卫宁健康科技集团股份有限公司",
        "city": "上海·浦东新区",
        "salary": "18-25K·13薪",
        "education": "硕士",
        "experience": "1-3年",
        "job_nature": "全职",
        "industry": "医疗健康",
        "description": _MARK + """
负责智慧医院与医疗AI产品设计，涉及电子病历、临床决策支持与知识图谱构建，
参与需求调研与用户访谈，输出产品需求文档。
""",
    },  # _expect: medical_it 行业（weight 0.7）/ tier1 职能 / 上市民企
]


def build_samples() -> list[dict[str, Any]]:
    """转成采集适配器的统一字段格式。"""
    out = []
    for i, s in enumerate(SAMPLES, 1):
        row = dict(s)
        row["source_job_id"] = f"target-sample-{i:03d}"
        row["publish_date"] = f"{i % 20}天前" if i % 20 else "今天"
        row["url"] = ""
        out.append(row)
    return out
