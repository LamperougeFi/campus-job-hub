"""项目选材：规则粗筛 + LLM 精选。

**两段式，不要一步交给 LLM。**

  阶段一 规则粗筛：从 JD 抽技能，与项目的 skills/keywords 求交集，
                   按重合度 × weight 排序取 Top 8。不花钱、可解释、结果稳定，
                   保证明显相关的项目不会被漏掉。
  阶段二 LLM 精选：把 Top 8 交给模型选 3–4 个并说明理由。语义层面的贴合
                   （比如「这个岗位重运营侧，选那个偏落地的项目」）规则做不到。

好处是两边的短板互相补：粗筛防漏，精选防偏，而且模型的选择理由能展示给用户复核。
"""
from __future__ import annotations

from typing import Any

from ..nlp.skills import extract_skills, skill_weight
from ..profile_db import usable_projects
from .client import LLMClient, LLMResult, get_client
from .schemas import SelectionResult

PROMPT_VERSION = "select-v1"


def coarse_filter(user_id: int, job: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    """规则粗筛。返回带 `_match` 诊断字段的候选项目。"""
    jd_text = " ".join(str(job.get(k) or "") for k in ("title", "description", "benefits"))
    jd_skills = set(extract_skills(jd_text))

    scored = []
    for p in usable_projects(user_id):
        tags = {str(t) for t in (p.get("skills") or [])}
        tags |= {str(t) for t in (p.get("keywords") or [])}
        tags |= {str(t) for t in (p.get("tech_stack") or [])}
        overlap = jd_skills & tags
        # 稀缺技能重合比通用技能重合更能说明问题，所以按权重加总而非计数
        score = sum(skill_weight(s) for s in overlap) * float(p.get("weight") or 1.0)

        # 领域文本命中也算——项目库里的 domain 常常写着 JD 的行业词
        domain = str(p.get("domain") or "")
        if domain and domain.lower() in jd_text.lower():
            score += 1.5

        p = dict(p)
        p["_match"] = {
            "overlap": sorted(overlap),
            "overlap_count": len(overlap),
            "score": round(score, 2),
        }
        scored.append(p)

    scored.sort(key=lambda x: x["_match"]["score"], reverse=True)
    # 全都不匹配时也要给候选，否则下游没素材可写
    return scored[:limit]


def _offline_pick(candidates: list[dict[str, Any]], want: int) -> dict[str, Any]:
    """离线选材：取粗筛得分为正的项目，理由用重合的技能拼出来。

    宁缺毋滥——把零重合的项目硬凑进简历，只会稀释真正相关的那几条。
    只有在一个都不相关时才退让，给出得分最高的一个作为兜底素材。
    """
    relevant = [p for p in candidates if p["_match"]["score"] > 0]
    pool = relevant[:want] if relevant else candidates[:1]
    picks = []
    for p in pool:
        m = p["_match"]
        reason = (f"与岗位重合技能 {'、'.join(m['overlap'][:4])}"
                  if m["overlap"] else f"{p.get('domain') or '相关'}方向项目")
        picks.append({
            "project_id": p["id"],
            "reason": reason,
            "emphasize": p.get("outcome") or p.get("desc_short") or "项目成果",
        })
    return {
        "picks": picks,
        "strategy": "按技能重合度与项目权重排序选取（规则选材，未调用 AI）",
    }


def select_projects(user_id: int, job: dict[str, Any], want: int = 4,
                    client: LLMClient | None = None) -> tuple[list[dict[str, Any]], LLMResult]:
    """返回 (选中的完整项目对象列表, 生成元信息)。"""
    client = client or get_client()
    candidates = coarse_filter(user_id, job)
    if not candidates:
        return [], LLMResult(model="none", offline=True, note="项目库为空，无可选素材")

    by_id = {p["id"]: p for p in candidates}

    # 只把粗筛结果交给模型，不是整个项目库——省 token，也让选择聚焦
    stable = "你要从候选项目中挑出最适合目标岗位的几个。\n\n# 候选项目\n\n"
    for p in candidates:
        stable += (
            f"### #{p['id']} {p.get('name')}\n"
            f"角色：{p.get('role') or '—'}｜领域：{p.get('domain') or '—'}\n"
            f"技能：{'、'.join(map(str, p.get('skills') or [])) or '—'}\n"
            f"描述：{p.get('desc_medium') or p.get('desc_short') or '—'}\n"
            f"结果：{p.get('outcome') or '—'}\n"
            f"（规则粗筛重合技能：{'、'.join(p['_match']['overlap']) or '无'}）\n\n"
        )

    task = (
        f"# 目标岗位\n岗位：{job.get('title')}\n公司：{job.get('company') or '—'}\n\n"
        f"## JD\n{str(job.get('description') or '')[:4000]}\n\n"
        f"请从候选项目中选出最相关的 {want} 个（不足则少选），"
        f"对每个说明为什么相关、写进简历时该突出哪一面。"
        f"只选真正相关的，宁缺毋滥。"
    )

    result = client.generate(
        purpose="select",
        schema=SelectionResult,
        stable_context=stable,
        task=task,
        offline_fn=lambda: _offline_pick(candidates, want),
        user_id=user_id,
        job_id=job.get("id"),
        max_tokens=4000,
        prompt_version=PROMPT_VERSION,
    )

    picked: list[dict[str, Any]] = []
    for pick in result.data.get("picks", []):
        p = by_id.get(pick.get("project_id"))
        if p:
            p = dict(p)
            p["_pick"] = {"reason": pick.get("reason"), "emphasize": pick.get("emphasize")}
            picked.append(p)

    # 模型可能选空或选出不存在的 id，兜底回退到粗筛结果
    if not picked:
        for p in candidates[:want]:
            p = dict(p)
            p["_pick"] = {"reason": "规则粗筛入选", "emphasize": p.get("outcome") or ""}
            picked.append(p)
        result.note = (result.note or "") + "；模型未返回有效选择，已回退到规则粗筛"

    return picked, result
