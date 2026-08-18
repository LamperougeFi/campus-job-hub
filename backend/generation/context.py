"""Prompt 上下文组装。

**这个模块的排列顺序直接决定缓存能不能命中。**

Anthropic 的 prompt caching 是前缀匹配：稳定内容必须物理上排在变动内容之前，
中间插一个时间戳，后面全部失效。所以这里严格区分两类内容：

    build_stable_context()  个人档案 + 项目库 + 硬性约束
                            → 放进 system 块并打 cache_control
    build_task()            目标 JD + 本次要求
                            → 放进 user 消息，每次都变

只要项目库没改，跨岗位生成会一直命中同一份缓存，这部分按 0.1 倍计价。
"""
from __future__ import annotations

import json
from typing import Any

from ..profile_db import get_me, list_rows, usable_projects

# 生成层的硬约束。写在 system 最前面，且每次生成都带上——
# 这是「AI 不得编造事实」这条规则的执行点（见 NEXT_PHASE_SPEC.md §3.2）。
FACT_RULES = """你是一位资深的中文简历顾问，服务对象是一位正在求职的候选人。

【不可违反的三条规则】
1. 你只能使用下方「候选人档案」中已经给出的事实。**不得新增任何未发生的经历、
   项目、任职、奖项。** 档案里没有的事，一律不写。
2. 所有量化数字必须原样引用档案中 metrics 字段里的数值。**不得估算、不得夸大、
   不得为了好看而编造百分比。** 如果某段经历没有量化数据，就用定性描述，不要造一个数字。
3. 若某段经历与目标岗位无关，可以省略不写，但**不得把它改写成相关的样子**。

违反以上任何一条都是严重错误——简历造假会在面试环节当场穿帮，代价远大于收益。
你的任务是「换一种说法」，不是「换一个人」。

【写作要求】
- 用中文，简洁、具体、以动词开头。
- 每条要点写清楚：做了什么 → 怎么做的 → 结果如何。
- 优先使用目标岗位 JD 里出现过的术语，但前提是候选人确实具备该能力。
"""


def _fmt_project(p: dict[str, Any], detail: str = "medium") -> str:
    lines = [f"### 项目 #{p['id']}：{p.get('name')}"]
    meta = " | ".join(str(x) for x in (p.get("role"), p.get("org"), p.get("period")) if x)
    if meta:
        lines.append(f"角色/归属/时间：{meta}")
    if p.get("domain"):
        lines.append(f"领域：{p['domain']}")
    for key, label in (("problem", "解决的问题"), ("approach", "做法"), ("outcome", "结果")):
        if p.get(key):
            lines.append(f"{label}：{p[key]}")
    if p.get("metrics"):
        # 数字单独列出并标注约束，让模型清楚哪些数是可用的
        lines.append(f"可引用的量化数据（**只能用这些数字**）：{json.dumps(p['metrics'], ensure_ascii=False)}")
    if p.get("tech_stack"):
        lines.append(f"技术栈：{'、'.join(map(str, p['tech_stack']))}")
    if p.get("skills"):
        lines.append(f"技能标签：{'、'.join(map(str, p['skills']))}")
    desc = p.get(f"desc_{detail}") or p.get("desc_medium") or p.get("desc_short")
    if desc:
        lines.append(f"现成描述：{desc}")
    return "\n".join(lines)


def build_stable_context(user_id: int, project_ids: list[int] | None = None,
                        detail: str = "medium") -> str:
    """组装跨请求不变的部分：规则 + 个人档案 + 项目库。

    **不要往这里塞任何每次都变的东西**（时间戳、JD、随机 ID），
    否则 prompt 缓存一次也命中不了。
    """
    parts = [FACT_RULES, "\n---\n\n# 候选人档案\n"]

    me = get_me(user_id) or {}
    basic = []
    if me.get("name_zh"):
        basic.append(f"姓名：{me['name_zh']}")
    if me.get("graduation_date"):
        basic.append(f"毕业时间：{me['graduation_date']}")
    if me.get("diploma_year"):
        basic.append(f"毕业证落款年度：{me['diploma_year']}（择业期身份判定依据）")
    if me.get("overseas_graduate"):
        basic.append("境外院校毕业生"
                     + ("，教育部留学服务中心认证已办妥" if me.get("credential_ready")
                        else "，学历认证尚未办妥"))
    if me.get("city_current") or me.get("city_target"):
        basic.append(f"现居 {me.get('city_current') or '—'}，目标城市 {me.get('city_target') or '—'}")
    if basic:
        parts.append("## 基本信息\n" + "\n".join(f"- {b}" for b in basic))

    edu = list_rows("education", user_id)
    if edu:
        parts.append("\n## 教育背景")
        for e in edu:
            line = f"- {e.get('school')} | {e.get('degree')} {e.get('major')}"
            if e.get("start_date") or e.get("end_date"):
                line += f" | {e.get('start_date') or ''} ~ {e.get('end_date') or ''}"
            if e.get("gpa"):
                line += f" | GPA {e['gpa']}"
            parts.append(line)
            if e.get("courses"):
                parts.append(f"  相关课程：{'、'.join(map(str, e['courses']))}")

    exp = list_rows("experience", user_id)
    if exp:
        parts.append("\n## 工作与实习经历")
        for e in exp:
            parts.append(
                f"- {e.get('org')} | {e.get('role')} | "
                f"{e.get('start_date') or ''} ~ {e.get('end_date') or '至今'}"
                + (f" | {e['city']}" if e.get("city") else "")
            )
            if e.get("summary"):
                parts.append(f"  概述：{e['summary']}")
            for a in e.get("achievements") or []:
                if isinstance(a, dict):
                    txt = a.get("text", "")
                    if a.get("metric"):
                        txt += f"（可引用数据：{a['metric']}）"
                    parts.append(f"  · {txt}")
                else:
                    parts.append(f"  · {a}")

    projects = usable_projects(user_id)
    if project_ids:
        keep = set(project_ids)
        projects = [p for p in projects if p["id"] in keep]
    if projects:
        parts.append("\n## 项目库\n")
        parts.extend(_fmt_project(p, detail) + "\n" for p in projects)

    return "\n".join(parts)


def build_job_block(job: dict[str, Any]) -> str:
    """把岗位信息压成一段紧凑文本。放进 user 消息，不进缓存前缀。"""
    lines = [f"# 目标岗位\n",
             f"岗位名称：{job.get('title')}",
             f"公司：{job.get('company') or '—'}",
             f"城市：{job.get('city') or '—'}",
             f"薪资：{job.get('salary_raw') or '—'}",
             f"学历要求：{job.get('education') or '—'}",
             f"经验要求：{job.get('experience') or '—'}"]
    if job.get("industry"):
        lines.append(f"行业：{job['industry']}")
    skills = job.get("skills")
    if isinstance(skills, str):
        try:
            skills = json.loads(skills)
        except (ValueError, TypeError):
            skills = []
    if skills:
        lines.append(f"识别到的技能要求：{'、'.join(map(str, skills))}")
    if job.get("description"):
        lines.append(f"\n## JD 原文\n{job['description'][:6000]}")
    return "\n".join(lines)


def build_match_block(score: dict[str, Any] | None) -> str:
    """把画像打分结果注入 prompt——告诉模型哪些维度匹配、哪些是缺口，
    生成时就能扬长避短，而不是均匀用力。"""
    if not score:
        return ""
    lines = ["\n## 系统对该岗位的匹配分析（供你参考，不要直接抄进简历）"]
    lines.append(f"综合匹配度：{score.get('score')} 分（{score.get('tier')}）")
    for r in (score.get("reasons") or [])[:5]:
        lines.append(f"- 匹配点：{r}")
    for w in (score.get("warnings") or [])[:4]:
        lines.append(f"- 注意：{w}")
    return "\n".join(lines)


def build_intel_block(intel: list[dict[str, Any]] | None) -> str:
    """公司情报。每条都带出处，让模型（和用户）知道信息可靠度。"""
    if not intel:
        return ""
    lines = ["\n## 该公司这条业务线在做什么（已采集的公开情报）"]
    for it in intel[:5]:
        head = " / ".join(x for x in (it.get("business_line"), it.get("team")) if x)
        lines.append(f"- {head or '业务线未细分'}（可靠度 {it.get('confidence')}）：{it.get('what_they_do')}")
        if it.get("tech_stack"):
            lines.append(f"  技术栈：{'、'.join(map(str, it['tech_stack']))}")
        for m in (it.get("recent_moves") or [])[:3]:
            lines.append(f"  近期动向：{m}")
    lines.append("（以上为公开信息推断，写进简历或求职信前请自行核实。）")
    return "\n".join(lines)
