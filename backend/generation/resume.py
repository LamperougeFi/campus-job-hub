"""简历生成：按目标 JD 定制，生成后强制事实校验。

流程：
    项目选材（两段式） → 组装上下文 → 生成结构化简历 → 事实校验 → 渲染 Markdown

结构化 JSON 是主存储格式，Markdown 是渲染出来的视图。这样做是因为下游要用它：
表单填充需要字段级数据，导出 Word 需要结构，diff 两个版本也需要结构。
先有结构再有排版，反过来就只能做字符串匹配了。
"""
from __future__ import annotations

import json
from typing import Any

from ..profile_db import get_me, list_rows, project_fact_index
from .client import LLMClient, LLMResult, get_client
from .context import (
    build_intel_block, build_job_block, build_match_block, build_stable_context,
)
from .fact_check import verify_resume
from .schemas import GeneratedResume
from .selector import select_projects

PROMPT_VERSION = "resume-v1"


# --------------------------------------------------------------------------
# 离线实现：无 API Key 时的规则版本
# --------------------------------------------------------------------------
def _offline_resume(user_id: int, job: dict[str, Any], picked: list[dict[str, Any]]) -> dict[str, Any]:
    """规则拼装的简历。

    它不做语言润色，只做「按相关度重排 + 套模板」——把项目库里已有的
    desc_medium 直接搬过来。结果不如 AI 贴合 JD，但每个字都是真的，
    而且立刻能看到完整形态。
    """
    me = get_me(user_id) or {}
    jd_skills = job.get("skills")
    if isinstance(jd_skills, str):
        try:
            jd_skills = json.loads(jd_skills or "[]")
        except (ValueError, TypeError):
            jd_skills = []
    jd_skills = [str(s) for s in (jd_skills or [])]

    # 技能排序：JD 里出现过的排前面，这是规则版本唯一的"定制"动作
    my_skills: list[str] = []
    for p in picked:
        my_skills.extend(str(s) for s in (p.get("skills") or []))
    for e in list_rows("experience", user_id):
        my_skills.extend(str(s) for s in (e.get("skills") or []))
    seen: set[str] = set()
    ordered = [s for s in my_skills if not (s in seen or seen.add(s))]
    # 先固化原始次序再排序——key 函数里调用 ordered.index() 会在排序过程中
    # 查一个正在被重排的列表，元素一旦移动就 ValueError。
    orig_index = {s: i for i, s in enumerate(ordered)}
    ordered.sort(key=lambda s: (s not in jd_skills, orig_index[s]))

    experiences = []
    for e in list_rows("experience", user_id):
        bullets = []
        for a in e.get("achievements") or []:
            bullets.append(a.get("text", "") if isinstance(a, dict) else str(a))
        if not bullets and e.get("summary"):
            bullets = [e["summary"]]
        experiences.append({
            "org": e.get("org") or "", "role": e.get("role") or "",
            "period": f"{e.get('start_date') or ''} ~ {e.get('end_date') or '至今'}",
            "bullets": [b for b in bullets if b][:3],
        })

    projects = []
    for p in picked:
        bullets = [x for x in (p.get("approach"), p.get("outcome")) if x]
        if not bullets:
            bullets = [p.get("desc_medium") or p.get("desc_short") or ""]
        projects.append({
            "name": p.get("name") or "", "role": p.get("role") or "",
            "period": p.get("period") or "",
            "bullets": [b for b in bullets if b][:4],
        })

    headline = f"{job.get('title') or '求职'}方向"
    if me.get("name_zh"):
        headline = f"{me['name_zh']} · {headline}"

    return {
        "headline": headline,
        "summary": (me.get("summary")
                    or f"面向「{job.get('title')}」岗位，具备{'、'.join(ordered[:5])}等能力。"),
        "highlights": [
            f"掌握 {s}" for s in ordered[:4]
        ] or ["（请在项目库中补充技能标签）"],
        "experiences": experiences,
        "projects": projects,
        "skills": ordered[:20],
        "tailoring_notes": [
            "本版本由规则生成，未调用 AI：技能按 JD 相关度重排，项目按技能重合度选取。",
            "配置 ANTHROPIC_API_KEY 后重新生成，可获得针对该 JD 的语言定制。",
        ],
    }


# --------------------------------------------------------------------------
# Markdown 渲染
# --------------------------------------------------------------------------
def render_markdown(user_id: int, resume: dict[str, Any],
                    job: dict[str, Any] | None = None) -> str:
    me = get_me(user_id) or {}
    lines: list[str] = []

    name = me.get("name_zh") or resume.get("headline") or "简历"
    lines.append(f"# {name}")
    if resume.get("headline") and resume["headline"] != name:
        lines.append(f"**{resume['headline']}**")

    contact = " · ".join(x for x in (me.get("phone"), me.get("email"),
                                     me.get("city_target")) if x)
    if contact:
        lines.append(f"\n{contact}")
    if job:
        lines.append(f"\n> 本版本针对：{job.get('company') or ''} {job.get('title') or ''}")

    if resume.get("summary"):
        lines.append(f"\n## 个人简介\n\n{resume['summary']}")

    if resume.get("highlights"):
        lines.append("\n## 核心亮点\n")
        lines.extend(f"- {h}" for h in resume["highlights"])

    edu = list_rows("education", user_id)
    if edu:
        lines.append("\n## 教育背景\n")
        for e in edu:
            head = f"**{e.get('school')}** | {e.get('degree') or ''} {e.get('major') or ''}"
            period = f"{e.get('start_date') or ''} ~ {e.get('end_date') or ''}".strip(" ~")
            lines.append(f"- {head}" + (f" | {period}" if period else "")
                         + (f" | GPA {e['gpa']}" if e.get("gpa") else ""))

    if resume.get("experiences"):
        lines.append("\n## 工作经历\n")
        for e in resume["experiences"]:
            lines.append(f"### {e.get('org')} | {e.get('role')}")
            if e.get("period"):
                lines.append(f"*{e['period']}*")
            lines.extend(f"- {b}" for b in e.get("bullets") or [])
            lines.append("")

    if resume.get("projects"):
        lines.append("\n## 项目经历\n")
        for p in resume["projects"]:
            head = f"### {p.get('name')}"
            meta = " | ".join(x for x in (p.get("role"), p.get("period")) if x)
            lines.append(head)
            if meta:
                lines.append(f"*{meta}*")
            lines.extend(f"- {b}" for b in p.get("bullets") or [])
            lines.append("")

    if resume.get("skills"):
        lines.append("\n## 专业技能\n")
        lines.append("、".join(resume["skills"]))

    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def generate_resume(
    user_id: int,
    job: dict[str, Any],
    score: dict[str, Any] | None = None,
    intel: list[dict[str, Any]] | None = None,
    want_projects: int = 4,
    client: LLMClient | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    client = client or get_client()

    picked, sel_result = select_projects(user_id, job, want=want_projects, client=client)
    picked_ids = [p["id"] for p in picked]

    stable = build_stable_context(user_id, project_ids=picked_ids or None)
    task_parts = [
        build_job_block(job),
        build_match_block(score),
        build_intel_block(intel),
    ]
    if picked:
        task_parts.append("\n## 选材说明（来自上一步）")
        for p in picked:
            pick = p.get("_pick") or {}
            task_parts.append(
                f"- #{p['id']} {p.get('name')}：{pick.get('reason', '')}"
                f"{'；应突出：' + pick['emphasize'] if pick.get('emphasize') else ''}"
            )
    task_parts.append(
        "\n---\n\n请为这个岗位定制一份中文简历。"
        "优先突出与 JD 直接相关的经历与项目，弱化无关部分。"
        "记住：只能使用档案中已有的事实，数字只能引用 metrics 中的数值。"
        "最后在 tailoring_notes 里说明你针对这份 JD 做了哪些调整。"
    )
    task = "\n".join(p for p in task_parts if p)

    result = client.generate(
        purpose="resume",
        schema=GeneratedResume,
        stable_context=stable,
        task=task,
        offline_fn=lambda: _offline_resume(user_id, job, picked),
        user_id=user_id,
        job_id=job.get("id"),
        prompt_version=PROMPT_VERSION,
        use_cache=use_cache,
    )

    resume = result.data or _offline_resume(user_id, job, picked)
    markdown = render_markdown(user_id, resume, job)

    # 生成之后强制校验——这一步不可跳过
    check = verify_resume(resume, project_fact_index(user_id),
                          jd_text=str(job.get("description") or ""))

    return {
        "resume": resume,
        "markdown": markdown,
        "fact_check": check,
        "used_projects": [
            {"id": p["id"], "name": p.get("name"), **(p.get("_pick") or {})}
            for p in picked
        ],
        "selection": {"strategy": sel_result.data.get("strategy"), **sel_result.as_dict()},
        "generation": result.as_dict(),
    }


def save_resume_version(user_id: int, job_id: int | None, payload: dict[str, Any],
                        title: str | None = None) -> int:
    from datetime import datetime, timezone

    from ..db import transaction

    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO resume_versions (user_id, job_id, title, content_md, content_json, "
            "used_project_ids, generation_meta, fact_check, status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (user_id, job_id, title or "定制简历", payload.get("markdown"),
             json.dumps(payload.get("resume"), ensure_ascii=False),
             json.dumps([p["id"] for p in payload.get("used_projects", [])]),
             json.dumps(payload.get("generation"), ensure_ascii=False),
             json.dumps(payload.get("fact_check"), ensure_ascii=False),
             "draft",
             datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
        )
        return int(cur.lastrowid)
