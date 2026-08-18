"""求职信、面试题、JD 分析。

三者共用 resume.py 的上下文组装与降级机制，差别只在 schema 与任务描述。
"""
from __future__ import annotations

import json
from typing import Any

from ..profile_db import get_me, list_rows, project_fact_index, usable_projects
from .client import LLMClient, get_client
from .context import (
    build_intel_block, build_job_block, build_match_block, build_stable_context,
)
from .fact_check import verify
from .schemas import CoverLetter, InterviewPrep, JDAnalysis

COVER_VERSION = "cover-v1"
INTERVIEW_VERSION = "interview-v1"
ANALYSIS_VERSION = "analysis-v1"


# ==========================================================================
# 求职信
# ==========================================================================
def _offline_cover(user_id: int, job: dict[str, Any],
                   picked: list[dict[str, Any]]) -> dict[str, Any]:
    me = get_me(user_id) or {}
    name = me.get("name_zh") or "求职者"
    company = job.get("company") or "贵司"
    title = job.get("title") or "该岗位"

    body = []
    if picked:
        p = picked[0]
        body.append(
            f"我在{p.get('org') or '过往工作'}中负责{p.get('name')}，"
            f"{p.get('approach') or p.get('desc_short') or '承担了核心模块的设计与落地'}。"
            f"{('结果是' + p['outcome']) if p.get('outcome') else ''}"
        )
    exps = list_rows("experience", user_id)
    if exps:
        e = exps[0]
        body.append(
            f"目前我在{e.get('org')}担任{e.get('role')}，"
            f"{e.get('summary') or '负责相关方向的产品设计与推进'}。"
        )
    if not body:
        body = ["（请先在项目库中补充项目信息，规则生成需要素材。）"]

    return {
        "salutation": "尊敬的招聘负责人：",
        "opening": f"您好。我是{name}，看到{company}发布的{title}岗位，"
                   f"与我的背景与职业方向高度契合，特此申请。",
        "body": body,
        "closing": "随信附上简历，期待有机会进一步沟通。感谢您的时间。",
        "signature": f"{name}",
    }


def cover_letter_markdown(letter: dict[str, Any]) -> str:
    parts = [letter.get("salutation", ""), "", letter.get("opening", ""), ""]
    parts.extend(p + "\n" for p in letter.get("body") or [])
    parts.extend(["", letter.get("closing", ""), "", letter.get("signature", "")])
    return "\n".join(p for p in parts if p is not None).strip() + "\n"


def generate_cover_letter(user_id: int, job: dict[str, Any],
                          score: dict[str, Any] | None = None,
                          intel: list[dict[str, Any]] | None = None,
                          client: LLMClient | None = None,
                          use_cache: bool = True) -> dict[str, Any]:
    from .selector import select_projects

    client = client or get_client()
    picked, _ = select_projects(user_id, job, want=3, client=client)

    stable = build_stable_context(user_id, project_ids=[p["id"] for p in picked] or None)
    task = "\n".join(x for x in [
        build_job_block(job), build_match_block(score), build_intel_block(intel),
        "\n---\n\n请写一封中文求职信。要求："
        "开头说明为什么投这个岗位（结合公司/业务线的具体情况，不要空泛）；"
        "正文 2-3 段，每段一个论点并用档案里的真实经历支撑；"
        "结尾表达明确的下一步意愿。"
        "全文控制在 400 字以内，避免套话和形容词堆砌。"
        "只使用档案中已有的事实，数字只能引用 metrics 中的数值。",
    ] if x)

    result = client.generate(
        user_id=user_id,
        purpose="cover_letter", schema=CoverLetter,
        stable_context=stable, task=task,
        offline_fn=lambda: _offline_cover(user_id, job, picked),
        job_id=job.get("id"), max_tokens=6000,
        prompt_version=COVER_VERSION, use_cache=use_cache,
    )
    letter = result.data or _offline_cover(user_id, job, picked)
    md = cover_letter_markdown(letter)
    check = verify(md, project_fact_index(user_id), allowed_extra=str(job.get("description") or ""))

    return {"letter": letter, "markdown": md, "fact_check": check,
            "generation": result.as_dict()}


# ==========================================================================
# 面试题
# ==========================================================================
def _offline_interview(job: dict[str, Any], picked: list[dict[str, Any]]) -> dict[str, Any]:
    """规则版面试题：从 JD 技能和项目库反推常见追问。

    覆盖不如 AI 全面，但三类问题的骨架是对的，够用来做准备。
    """
    skills = job.get("skills")
    if isinstance(skills, str):
        try:
            skills = json.loads(skills or "[]")
        except (ValueError, TypeError):
            skills = []
    skills = [str(s) for s in (skills or [])][:5]

    qs: list[dict[str, Any]] = []
    for s in skills:
        qs.append({
            "question": f"请谈谈你对 {s} 的理解，以及在实际工作中是怎么用的。",
            "category": "jd",
            "why_asked": f"该岗位 JD 中明确要求 {s}，面试官会核实你是否真的用过。",
            "answer_outline": [f"先讲一个用到 {s} 的具体场景", "说明你的具体动作", "给出结果"],
        })
    for p in picked[:3]:
        qs.append({
            "question": f"介绍一下「{p.get('name')}」这个项目，你在其中具体负责什么？",
            "category": "resume",
            "why_asked": "面试官一定会挖简历上的项目细节，确认是你做的还是团队做的。",
            "answer_outline": [
                p.get("problem") or "先讲清楚要解决什么问题",
                p.get("approach") or "说明你的做法和关键决策",
                p.get("outcome") or "给出可验证的结果",
            ],
        })
    company = job.get("company") or "这家公司"
    qs.append({
        "question": f"你了解{company}目前在做什么吗？为什么选择我们？",
        "category": "company",
        "why_asked": "考察投递的诚意与信息准备程度，答不上来会显得海投。",
        "answer_outline": ["讲一个该公司业务线的具体事实", "说明它和你背景的连接点",
                           "表达具体的期待，而非泛泛的向往"],
    })

    return {
        "questions": qs,
        "questions_to_ask": [
            "这个岗位所在的团队目前最主要的挑战是什么？",
            "入职后前三个月，怎样算是做得好？",
            "这个方向未来一到两年的规划是什么？",
        ],
        "weak_spots": [
            "工作年限较短，需要准备好用项目深度弥补经验广度的说法。",
            "若有跨行业经历，要准备好解释职业主线的连贯性。",
        ],
    }


def generate_interview_prep(user_id: int, job: dict[str, Any], resume_md: str = "",
                            intel: list[dict[str, Any]] | None = None,
                            client: LLMClient | None = None,
                            use_cache: bool = True) -> dict[str, Any]:
    from .selector import select_projects

    client = client or get_client()
    picked, _ = select_projects(user_id, job, want=3, client=client)

    stable = build_stable_context(user_id, project_ids=[p["id"] for p in picked] or None)
    task = "\n".join(x for x in [
        build_job_block(job), build_intel_block(intel),
        (f"\n## 将要投递的简历\n{resume_md[:4000]}" if resume_md else ""),
        "\n---\n\n请生成面试准备材料，包含三类问题："
        "① 基于 JD 的技术/业务问题；"
        "② 基于候选人简历的追问（面试官一定会挖项目细节，"
        "尤其是「这块具体是你做的还是团队做的」这类）；"
        "③ 基于公司业务线的针对性问题。"
        "每题给出考察意图和回答要点。"
        "另外指出简历里可能被追问的薄弱处，并给出 3 个值得反问面试官的问题。",
    ] if x)

    result = client.generate(
        user_id=user_id,
        purpose="interview", schema=InterviewPrep,
        stable_context=stable, task=task,
        offline_fn=lambda: _offline_interview(job, picked),
        job_id=job.get("id"), max_tokens=12000,
        prompt_version=INTERVIEW_VERSION, use_cache=use_cache,
    )
    prep = result.data or _offline_interview(job, picked)
    return {"prep": prep, "generation": result.as_dict()}


# ==========================================================================
# JD 分析
# ==========================================================================
def _offline_analysis(job: dict[str, Any], score: dict[str, Any] | None) -> dict[str, Any]:
    reasons = (score or {}).get("reasons") or []
    warnings = (score or {}).get("warnings") or []
    s = (score or {}).get("score", 0)
    return {
        "real_requirements": [str(r) for r in reasons[:4]] or ["（信息不足，建议人工阅读 JD）"],
        "my_strengths": [str(r) for r in reasons[:3]],
        "my_gaps": [str(w) for w in warnings[:3]],
        "worth_applying": bool(s >= 50),
        "verdict": f"画像匹配度 {s} 分，{'建议投递' if s >= 50 else '优先级较低'}"
                   f"（规则判断，未调用 AI）",
    }


def analyze_jd(user_id: int, job: dict[str, Any], score: dict[str, Any] | None = None,
               client: LLMClient | None = None, use_cache: bool = True) -> dict[str, Any]:
    client = client or get_client()
    stable = build_stable_context(user_id)
    task = "\n".join(x for x in [
        build_job_block(job), build_match_block(score),
        "\n---\n\n请分析这份 JD："
        "① 剥掉套话，指出它真正在找什么样的人；"
        "② 候选人背景中最对口的部分；"
        "③ 明显的差距（要诚实，不要粉饰）；"
        "④ 综合判断值不值得投，一句话说清理由。",
    ] if x)

    result = client.generate(
        user_id=user_id,
        purpose="analysis", schema=JDAnalysis,
        stable_context=stable, task=task,
        offline_fn=lambda: _offline_analysis(job, score),
        job_id=job.get("id"), max_tokens=6000,
        prompt_version=ANALYSIS_VERSION, use_cache=use_cache,
    )
    return {"analysis": result.data or _offline_analysis(job, score),
            "generation": result.as_dict()}


# ==========================================================================
# 开场语
#
# BOSS 直聘这类平台上，投递的第一步不是简历而是一句话。HR 看到的是聊天
# 列表里的一行文字，决定要不要点开你。所以开场语和求职信是两个不同的东西：
# 求职信讲完整逻辑，开场语只有一次机会抓住注意力。
#
# GitHub 上那批自动打招呼工具的真正价值也在这里——不是"帮你点发送"，
# 而是"帮你想清楚这句话怎么说"。前者省的是几秒钟，后者决定回复率。
# ==========================================================================
GREETING_VERSION = "greeting-v1"


def _offline_greeting(user_id: int, job: dict[str, Any],
                      picked: list[dict[str, Any]]) -> dict[str, Any]:
    me = get_me(user_id) or {}
    name = me.get("name_zh") or "您好"
    title = job.get("title") or "这个岗位"
    company = job.get("company") or "贵司"

    hook = ""
    if picked:
        p = picked[0]
        hook = f"我做过{p.get('name')}"
        if p.get("outcome"):
            hook += f"，{p['outcome']}"

    msg = (f"您好，我是{name}。看到{company}在招{title}，"
           f"{hook + '，' if hook else ''}和这个岗位的方向比较契合。"
           f"我的简历里有详细的项目经历，方便的话想和您聊聊。")

    return {
        "message": msg[:200],
        "hook": hook or "背景与岗位方向契合",
        "why_it_works": ["点名了岗位与公司，不是群发模板",
                         "第一句就给出具体做过什么，而不是形容词"],
        "variants": [
            f"您好，{company}的{title}我看了 JD，"
            f"{hook or '我的经历'}这块和要求对得上，想请您看下我的简历。",
            f"您好，我关注{company}的{title}。"
            f"我的背景是{me.get('summary') or '相关方向'}，希望有机会沟通。",
        ],
        "avoid": ["不要问「还在招吗」——这句话不提供任何信息，回复率最低",
                  "不要一上来问薪资"],
    }


def generate_greeting(user_id: int, job: dict[str, Any],
                      score: dict[str, Any] | None = None,
                      intel: list[dict[str, Any]] | None = None,
                      client: LLMClient | None = None,
                      use_cache: bool = True) -> dict[str, Any]:
    from .schemas import Greeting
    from .selector import select_projects

    client = client or get_client()
    picked, _ = select_projects(user_id, job, want=2, client=client)

    stable = build_stable_context(user_id, project_ids=[p["id"] for p in picked] or None)
    task = "\n".join(x for x in [
        build_job_block(job), build_match_block(score), build_intel_block(intel),
        "\n---\n",
        "请写一条在招聘 App 里发给 HR 的**开场语**（不是求职信）。",
        "",
        "硬性要求：",
        "1. 80-120 字，能直接粘进聊天框，不要分段、不要称谓格式、不要署名。",
        "2. 第一句就要有信息量——写具体做过什么，而不是「我对该岗位很感兴趣」。",
        "3. 只用档案里的真实经历，数字只能引用 metrics 里的。",
        "4. 语气平实，不要「贵司」「久仰」这类过度客套，也不要过分自信。",
        "5. `avoid` 里写清这个岗位上不该提的点（比如硬性缺口，不必主动挑明）。",
    ] if x)

    result = client.generate(
        user_id=user_id,
        purpose="cover_letter",     # 与求职信同档：短但要写好
        schema=Greeting,
        stable_context=stable,
        task=task,
        offline_fn=lambda: _offline_greeting(user_id, job, picked),
        job_id=job.get("id"),
        max_tokens=3000,
        prompt_version=GREETING_VERSION,
        use_cache=use_cache,
    )

    g = result.data or _offline_greeting(user_id, job, picked)
    # 开场语也要过事实校验：这是发出去的第一句话，编个数字比简历上更难圆
    check = verify(str(g.get("message", "")), project_fact_index(user_id),
                   allowed_extra=str(job.get("description") or ""))
    return {"greeting": g, "fact_check": check,
            "used_projects": [{"id": p["id"], "name": p.get("name")} for p in picked],
            "generation": result.as_dict()}
