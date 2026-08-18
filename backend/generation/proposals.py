"""补齐项目提案：把技能缺口变成能立刻开工的项目。

**这个模块要解决的是「技能补齐优先级」那份清单的最后一公里。**

分析引擎能算出「你缺 Kubernetes、缺 Flink」，但那不构成行动——
知道该学什么和知道明天上午干什么，中间还差一步。这里补的就是那一步：
给出具体到能开工的项目（技术栈、里程碑、验收标准），以及一段可以直接
粘进编码 Agent 的启动指令。

## 三条设计约束

1. **提案不是事实。** 它存在独立的 `project_proposals` 表，不进项目库、
   不进简历、不进事实索引。只有你真的把它做完、回填了真实数据，才能
   `promote_to_project()` 转成正式素材——而且转过去的 metrics 是空的，
   数字必须你自己填。这条不能松：一个"计划要做"的项目混进简历，面试时
   就是当场翻车。

2. **缺口必须来自真实比对**，不是让模型凭空想。缺口 = JD 要求的技能
   减去（项目库 + 经历里已有的技能），用现成的技能词典算，可解释、可复核。

3. **提案要够小。** 一周做不完的项目在求职期不会被做完。所以 effort 只有
   「半天 / 2-3 天 / 1 周」三档，且提示里明确要求从轻到重排列——先给一个
   今天下午就能出成果的。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..db import get_conn, transaction
from ..nlp.skills import extract_skills, skill_weight
from ..profile_db import list_rows, usable_projects
from .client import LLMClient, get_client
from .context import build_job_block, build_stable_context
from .schemas import ProposalSet

PROMPT_VERSION = "proposal-v1"

PROPOSAL_SCHEMA = """
-- 补齐项目提案。**独立于 projects 表**：提案是待做事项，
-- 混进项目库就会被当成既有经历写进简历。
CREATE TABLE IF NOT EXISTS project_proposals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL DEFAULT 0,
    job_id       INTEGER,
    name         TEXT NOT NULL,
    pitch        TEXT,
    gap_skills   TEXT,          -- JSON 数组
    why_this_jd  TEXT,
    effort       TEXT,
    tech_stack   TEXT,          -- JSON 数组
    milestones   TEXT,          -- JSON 数组
    acceptance   TEXT,          -- JSON 数组
    agent_prompt TEXT,          -- 可直接粘给编码 Agent 的启动指令
    resume_bullet TEXT,
    risks        TEXT,          -- JSON 数组
    status       TEXT DEFAULT 'proposed',   -- proposed/building/done/dropped
    repo_url     TEXT,
    promoted_project_id INTEGER,
    created_at   TEXT,
    updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_prop_user ON project_proposals(user_id, status);
"""

_JSON_COLS = ("gap_skills", "tech_stack", "milestones", "acceptance", "risks")
STATUSES = ("proposed", "building", "done", "dropped")


def init_proposals() -> None:
    from ..db import sync_columns

    conn = get_conn()
    sync_columns(PROPOSAL_SCHEMA)
    conn.executescript(PROPOSAL_SCHEMA)
    conn.commit()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# 缺口分析
# --------------------------------------------------------------------------
def my_skills(user_id: int) -> set[str]:
    """我已经具备的技能：项目库 + 经历 + 教育课程的并集。"""
    out: set[str] = set()
    for p in usable_projects(user_id):
        for key in ("skills", "keywords", "tech_stack"):
            out |= {str(s) for s in (p.get(key) or [])}
    for e in list_rows("experience", user_id):
        out |= {str(s) for s in (e.get("skills") or [])}
    for e in list_rows("education", user_id):
        out |= {str(s) for s in (e.get("courses") or [])}
    return {s for s in out if s}


def analyze_gaps(user_id: int, jobs: list[dict[str, Any]],
                 limit: int = 12) -> list[dict[str, Any]]:
    """比对一批 JD 与我的技能，返回按「出现频次 × 稀缺度」排序的缺口。

    用多个 JD 而不是单个：单份 JD 的要求可能是那家公司的特殊偏好，
    在多份同类岗位里反复出现的才是这个方向真正的入场券。
    """
    have = {s.lower() for s in my_skills(user_id)}
    counts: dict[str, int] = {}
    for job in jobs:
        text = " ".join(str(job.get(k) or "")
                        for k in ("title", "description", "benefits"))
        for s in set(extract_skills(text)):
            if s.lower() in have:
                continue
            counts[s] = counts.get(s, 0) + 1

    total = max(len(jobs), 1)
    gaps = [{
        "skill": s,
        "jobs": n,
        "ratio": round(n / total, 2),
        "weight": skill_weight(s),
        "priority": round(n * skill_weight(s), 2),
    } for s, n in counts.items()]
    gaps.sort(key=lambda g: -g["priority"])
    return gaps[:limit]


# --------------------------------------------------------------------------
# 离线实现
# --------------------------------------------------------------------------
_TEMPLATES = [
    {
        "effort": "半天",
        "shape": "最小可跑通的原型",
        "milestones": ["搭起骨架并跑通一条最简链路", "补上真实输入与错误处理",
                       "写 README 说明设计取舍"],
        "acceptance": ["能一条命令跑起来", "README 里有一张说明架构的图或清单"],
    },
    {
        "effort": "2-3 天",
        "shape": "带持久化与界面的完整小工具",
        "milestones": ["定数据模型与接口", "实现核心逻辑并补测试",
                       "做一个能演示的界面", "整理成可复现的仓库"],
        "acceptance": ["有可运行的测试", "有一段演示录屏或截图",
                       "能说清每个技术选择的理由"],
    },
]


def _offline_proposals(gaps: list[dict[str, Any]],
                       job: dict[str, Any]) -> dict[str, Any]:
    """规则版提案。

    它给不出「这个项目为什么妙」，但能给出正确的骨架：缺什么、做多大、
    分几步、怎么算做完。骨架填对了，剩下的靠人补也来得及；
    骨架错了（比如提议一个三个月的项目），AI 写得再漂亮也没用。
    """
    title = str(job.get("title") or "目标岗位")
    top = [g["skill"] for g in gaps[:6]]
    proposals = []
    for i, tpl in enumerate(_TEMPLATES):
        picked = top[i * 2:i * 2 + 2] or top[:2] or ["目标技能"]
        stack = "、".join(picked)
        name = f"{picked[0]} 实战：{tpl['shape']}"
        proposals.append({
            "name": name,
            "pitch": f"围绕 {stack} 做一个{tpl['shape']}，用来补齐「{title}」岗位要求"
                     f"但当前项目库里没有的能力。",
            "gap_skills": picked,
            "why_this_jd": f"JD 中明确要求 {stack}，而档案里目前没有对应实践。",
            "effort": tpl["effort"],
            "tech_stack": picked,
            "milestones": tpl["milestones"],
            "acceptance": tpl["acceptance"],
            "agent_prompt": (
                f"请帮我从零做一个小项目：{name}。\n"
                f"目标：用 {stack} 实现{tpl['shape']}，作为求职作品集的一部分。\n"
                f"约束：单人 {tpl['effort']}内能完成；结构清晰、有 README、"
                f"关键决策写明理由；不要引入用不上的框架。\n"
                f"请先给出目录结构与第一步要写的文件，然后逐步实现。"
            ),
            "resume_bullet": f"独立完成 {name}，实践 {stack}（待补充量化结果）",
            "risks": ["规则生成的提案未经语义校准，方向可能不够贴合具体业务"],
        })
    return {
        "gaps": top,
        "proposals": proposals,
        "strategy": "按「出现频次 × 技能稀缺度」取最高的几项缺口，"
                    "各配一个可在数天内完成的项目（规则生成，未调用 AI）。",
    }


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def generate_proposals(
    user_id: int,
    job: dict[str, Any],
    related_jobs: list[dict[str, Any]] | None = None,
    want: int = 3,
    client: LLMClient | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """为一个目标岗位生成补齐项目提案。

    related_jobs 传同类岗位可以让缺口分析更可靠——见 analyze_gaps 的说明。
    """
    client = client or get_client()
    init_proposals()

    pool = [job] + list(related_jobs or [])
    gaps = analyze_gaps(user_id, pool)

    stable = build_stable_context(user_id)
    gap_lines = "\n".join(
        f"- {g['skill']}（{g['jobs']}/{len(pool)} 个同类岗位要求，稀缺度 {g['weight']}）"
        for g in gaps) or "- （未识别出明确缺口）"

    task = "\n".join([
        build_job_block(job),
        "\n## 已识别的技能缺口（JD 要求，但候选人档案里没有对应实践）\n",
        gap_lines,
        "\n---\n",
        f"请设计 {want} 个**补齐项目**，帮候选人把上面的缺口变成简历上可写的实践。",
        "",
        "要求：",
        "1. 从轻到重排列，第一个必须是半天内能出成果的——求职期没人做得完一个月的项目。",
        "2. 每个项目要具体到能立刻开工：明确的技术栈、3-5 个可独立验收的里程碑。",
        "3. `agent_prompt` 要能**直接粘进编码 Agent** 就开始干活：写清目标、技术栈、"
        "约束、第一步做什么。不要留占位符，不要写「根据需要调整」这类空话。",
        "4. 项目要像真项目，不要叫「XX 学习 Demo」。招聘方一眼就能看出哪个是练习。",
        "5. `resume_bullet` 是做完之后简历上写的那一行——但**不要编造数字**，"
        "量化结果留给候选人自己做完后填。",
        "6. 技术栈要和这个岗位的栈对齐，不要为了炫技引入岗位用不到的东西。",
    ])

    result = client.generate(
        user_id=user_id,
        purpose="analysis",       # 复用 analysis 的模型与预算档位
        schema=ProposalSet,
        stable_context=stable,
        task=task,
        offline_fn=lambda: _offline_proposals(gaps, job),
        job_id=job.get("id"),
        max_tokens=8000,
        prompt_version=PROMPT_VERSION,
        use_cache=use_cache,
    )

    data = result.data or _offline_proposals(gaps, job)
    return {
        "gaps": gaps,                       # 结构化的缺口，带证据
        "gap_names": [g["skill"] for g in gaps],
        "proposals": data.get("proposals", []),
        "strategy": data.get("strategy", ""),
        "job": {"id": job.get("id"), "title": job.get("title"),
                "company": job.get("company")},
        "generation": result.as_dict(),
    }


# --------------------------------------------------------------------------
# 存取
# --------------------------------------------------------------------------
def save_proposals(user_id: int, job_id: int | None,
                   proposals: list[dict[str, Any]]) -> list[int]:
    init_proposals()
    ids: list[int] = []
    with transaction() as conn:
        for p in proposals:
            cur = conn.execute(
                "INSERT INTO project_proposals (user_id, job_id, name, pitch, "
                "gap_skills, why_this_jd, effort, tech_stack, milestones, acceptance, "
                "agent_prompt, resume_bullet, risks, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, job_id, p.get("name") or "未命名提案", p.get("pitch"),
                 json.dumps(p.get("gap_skills") or [], ensure_ascii=False),
                 p.get("why_this_jd"), p.get("effort"),
                 json.dumps(p.get("tech_stack") or [], ensure_ascii=False),
                 json.dumps(p.get("milestones") or [], ensure_ascii=False),
                 json.dumps(p.get("acceptance") or [], ensure_ascii=False),
                 p.get("agent_prompt"), p.get("resume_bullet"),
                 json.dumps(p.get("risks") or [], ensure_ascii=False),
                 "proposed", _now(), _now()),
            )
            ids.append(int(cur.lastrowid))
    return ids


def _row(row) -> dict[str, Any]:
    d = dict(row)
    for c in _JSON_COLS:
        if d.get(c):
            try:
                d[c] = json.loads(d[c])
            except (ValueError, TypeError):
                d[c] = []
        else:
            d[c] = []
    return d


def list_proposals(user_id: int, status: str | None = None) -> list[dict[str, Any]]:
    init_proposals()
    sql = "SELECT * FROM project_proposals WHERE user_id = ?"
    params: list[Any] = [user_id]
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY CASE status WHEN 'building' THEN 0 WHEN 'proposed' THEN 1 " \
           "WHEN 'done' THEN 2 ELSE 3 END, id DESC"
    return [_row(r) for r in get_conn().execute(sql, params).fetchall()]


def get_proposal(user_id: int, pid: int) -> dict[str, Any] | None:
    init_proposals()
    row = get_conn().execute(
        "SELECT * FROM project_proposals WHERE id=? AND user_id=?",
        (pid, user_id)).fetchone()
    return _row(row) if row else None


def update_proposal(user_id: int, pid: int, status: str | None = None,
                    repo_url: str | None = None) -> dict[str, Any] | None:
    if status and status not in STATUSES:
        raise ValueError(f"未知状态 {status!r}，可选：{', '.join(STATUSES)}")
    if not get_proposal(user_id, pid):
        return None
    sets, vals = [], []
    if status:
        sets.append("status=?")
        vals.append(status)
    if repo_url is not None:
        sets.append("repo_url=?")
        vals.append(repo_url)
    if sets:
        sets.append("updated_at=?")
        vals.append(_now())
        with transaction() as conn:
            conn.execute(
                f"UPDATE project_proposals SET {', '.join(sets)} "
                f"WHERE id=? AND user_id=?", vals + [pid, user_id])
    return get_proposal(user_id, pid)


def delete_proposal(user_id: int, pid: int) -> bool:
    init_proposals()
    with transaction() as conn:
        cur = conn.execute(
            "DELETE FROM project_proposals WHERE id=? AND user_id=?", (pid, user_id))
        return cur.rowcount > 0


def promote_to_project(user_id: int, pid: int,
                       outcome: str = "", metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    """把做完的提案转成项目库里的正式素材。

    **metrics 默认留空。** 提案里的 resume_bullet 写着「待补充量化结果」，
    转过来的时候不会替你填任何数字——生成简历时数字只能来自 metrics，
    这里替你编一个，就等于给整条事实校验链开了个后门。
    """
    from ..profile_db import insert_row

    p = get_proposal(user_id, pid)
    if not p:
        raise ValueError("提案不存在")

    proj = insert_row("projects", user_id, {
        "name": p["name"],
        "role": "独立开发",
        "domain": "个人项目",
        "tech_stack": p["tech_stack"],
        "skills": p["gap_skills"],
        "keywords": p["gap_skills"],
        "problem": p.get("pitch") or "",
        "approach": "；".join(p["milestones"]),
        "outcome": outcome or "（待补全：做完后写清实际结果）",
        "metrics": metrics or {},      # 刻意留空，数字必须你自己填
        "desc_short": p.get("resume_bullet") or p["name"],
        "weight": 1.0,
    })
    with transaction() as conn:
        conn.execute(
            "UPDATE project_proposals SET status='done', promoted_project_id=?, "
            "updated_at=? WHERE id=? AND user_id=?",
            (proj.get("id"), _now(), pid, user_id))
    return {"proposal_id": pid, "project": proj,
            "note": "已转入项目库。metrics 为空——生成简历时数字只能来自 metrics，"
                    "请把真实的量化结果补进去。"}
