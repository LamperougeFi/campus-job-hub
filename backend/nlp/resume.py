"""简历解析与岗位匹配。

打分模型是**可解释**的加权和，不是黑箱：每一分从哪来都能摊开给用户看。
理由很实际——学生看到「匹配度 72%」时，真正想知道的是「差的那 28% 是什么」。
所以每条推荐都会附上命中技能、缺口技能，以及缺口技能的补齐优先级。

刻意没做的事：不训练模型，不算语义相似度。技能词典 + 权重的可解释性，
在这个场景下比一个说不清理由的相似度分数更有用。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from ..db import get_conn
from ..query import JobFilter, build_conditions
from .skills import category_labels, skill_category, skill_index, skill_weight
from .tagging import parse_education

# 各维度权重，合计 1.0
W_SKILL = 0.55
W_EDU = 0.15
W_EXP = 0.15
W_CITY = 0.10
W_CAMPUS = 0.05

_EXP_YEAR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*年\s*(?:以上)?\s*(?:相关)?\s*(?:工作)?经[验历]")
_FRESH_SELF_RE = re.compile(r"应届|在校|大四|大三|研三|研二|即将毕业|无工作经验|20\d{2}\s*届")


def parse_resume(text: str) -> dict[str, Any]:
    """从简历文本里抽出技能画像、学历、经验年限。"""
    from .skills import extract_skills

    text = (text or "").strip()
    skills = extract_skills(text)

    # 学历取文本中出现的最高一级——简历里常同时写着本科和硕士经历
    edu_name, edu_rank = "不限", 0
    for keyword in ("博士", "硕士", "研究生", "本科", "学士", "大专", "专科"):
        if keyword in text:
            name, rank = parse_education(keyword)
            if rank > edu_rank:
                edu_name, edu_rank = name, rank

    m = _EXP_YEAR_RE.search(text)
    years = float(m.group(1)) if m else 0.0
    is_fresh = bool(_FRESH_SELF_RE.search(text)) or years == 0

    by_category: dict[str, list[str]] = {}
    for s in skills:
        by_category.setdefault(skill_category(s), []).append(s)

    labels = category_labels()
    return {
        "skills": skills,
        "skill_count": len(skills),
        "by_category": [
            {"key": k, "label": labels.get(k, k), "skills": v}
            for k, v in sorted(by_category.items(), key=lambda kv: -len(kv[1]))
        ],
        "education": edu_name,
        "education_rank": edu_rank,
        "experience_years": years,
        "is_fresh_graduate": is_fresh,
        "text_length": len(text),
    }


def _score_job(job: dict[str, Any], profile: dict[str, Any],
               preferred_cities: list[str]) -> dict[str, Any]:
    """给单个岗位打分，返回分数与完整的拆解明细。"""
    # skills 有两种到达形态：数据库原始行是 JSON 字符串，query.get_job() 则已经
    # 反序列化成 list。无脑 json.loads 对 list 会抛 TypeError 并被下面吞掉，
    # 技能维度静默归零——分数看着正常，实际少算了权重最大的一项。两种都接住。
    raw_skills = job.get("skills")
    if isinstance(raw_skills, list):
        required = [str(s) for s in raw_skills]
    elif isinstance(raw_skills, str):
        try:
            required = json.loads(raw_skills or "[]")
        except (ValueError, TypeError):
            required = []
    else:
        required = []

    mine = set(profile["skills"])
    matched = [s for s in required if s in mine]
    missing = [s for s in required if s not in mine]

    # --- 技能分：按权重算，会 Kubernetes 比会 Office 更能说明问题 ---
    total_w = sum(skill_weight(s) for s in required)
    hit_w = sum(skill_weight(s) for s in matched)
    if total_w > 0:
        skill_score = hit_w / total_w
    else:
        # 岗位没抽出技能要求（JD 太短或写得虚），不因此奖惩，给中性分
        skill_score = 0.5

    # --- 学历分 ---
    need_rank = job.get("education_rank") or 0
    my_rank = profile["education_rank"]
    if my_rank >= need_rank:
        edu_score = 1.0
    elif my_rank == need_rank - 1:
        edu_score = 0.5          # 差一级，投了还有机会
    else:
        edu_score = 0.0

    # --- 经验分 ---
    need_years = float(job.get("experience_years") or 0)
    my_years = profile["experience_years"]
    if my_years >= need_years:
        exp_score = 1.0
    elif need_years <= 1:
        exp_score = 0.8          # 要求 1 年以内，应届生基本够得着
    elif need_years <= 3:
        exp_score = 0.35
    else:
        exp_score = 0.05         # 要 3 年以上，应届生基本无缘

    # --- 城市分 ---
    if not preferred_cities:
        city_score = 1.0
    else:
        city_score = 1.0 if (job.get("city") or "") in preferred_cities else 0.0

    # --- 校招友好度 ---
    campus_score = 1.0 if job.get("is_campus") else 0.0

    total = (
        W_SKILL * skill_score + W_EDU * edu_score + W_EXP * exp_score
        + W_CITY * city_score + W_CAMPUS * campus_score
    )

    return {
        "score": round(total * 100, 1),
        "breakdown": {
            "skill": round(skill_score * 100, 1),
            "education": round(edu_score * 100, 1),
            "experience": round(exp_score * 100, 1),
            "city": round(city_score * 100, 1),
            "campus": round(campus_score * 100, 1),
        },
        "matched_skills": matched,
        # 软技能一律排到末尾：前端只展示前几个缺口，
        # 位置要留给「缺 Kubernetes」这种能落地的，而不是「缺 逻辑思维」。
        "missing_skills": sorted(
            missing, key=lambda s: (skill_category(s) == "soft", -skill_weight(s))
        ),
        "required_count": len(required),
    }


def match_jobs(
    resume_text: str,
    f: JobFilter | None = None,
    preferred_cities: list[str] | None = None,
    limit: int = 20,
    candidate_limit: int = 1500,
) -> dict[str, Any]:
    """简历 → 岗位推荐。

    先用技能做 SQL 粗筛（命中任一技能即入围），再在 Python 里精算分数。
    全库逐条打分在几万条数据上没必要，粗筛能砍掉九成以上的无关岗位。
    """
    profile = parse_resume(resume_text)
    f = f or JobFilter()
    preferred_cities = [c for c in (preferred_cities or []) if c]

    conn = get_conn()
    where, params = build_conditions(f)

    # --- 粗筛 ---
    if profile["skills"]:
        skill_clause = " OR ".join("jobs.skills LIKE ?" for _ in profile["skills"])
        where = f"({where}) AND ({skill_clause})"
        params = params + [f'%"{s}"%' for s in profile["skills"]]

    rows = conn.execute(
        f"SELECT jobs.* FROM jobs WHERE {where} "
        f"ORDER BY jobs.is_campus DESC, jobs.skill_count DESC LIMIT ?",
        params + [candidate_limit],
    ).fetchall()

    scored = []
    seen_dedup: set[str] = set()
    for row in rows:
        job = dict(row)
        # 跨平台重复岗位只保留一条，否则推荐列表会被同一个岗位刷屏
        if job["dedup_key"] in seen_dedup:
            continue
        seen_dedup.add(job["dedup_key"])

        result = _score_job(job, profile, preferred_cities)
        job.pop("raw", None)
        try:
            job["skills"] = json.loads(job.get("skills") or "[]")
        except (ValueError, TypeError):
            job["skills"] = []
        job.update(result)
        scored.append(job)

    scored.sort(key=lambda x: x["score"], reverse=True)
    top = scored[:limit]

    # --- 技能缺口建议：在高分岗位里反复出现的缺口，就是最该补的 ---
    # 两类东西被排除，因为建议它们等于没建议：
    #   * 软技能——「你需要补齐抗压能力」无法执行也无法验证；
    #   * 通用要求——在 85% 以上目标岗位里都出现的技能是入场券，
    #     补上它不会让你比别的候选人更有优势。
    ubiquitous: set[str] = set()
    if scored:
        required_counter: Counter[str] = Counter()
        for job in scored:
            required_counter.update(set(job["skills"]))
        ubiquitous = {
            n for n, c in required_counter.items() if c / len(scored) >= 0.85
        }

    gap_counter: Counter[str] = Counter()
    for job in scored[: max(limit * 3, 60)]:
        gap_counter.update(
            s for s in job["missing_skills"]
            if skill_category(s) != "soft" and s not in ubiquitous
        )

    labels = category_labels()
    index = skill_index()
    suggestions = []
    for name, count in gap_counter.most_common(15):
        sk = index.get(name)
        suggestions.append({
            "skill": name,
            "missing_in": count,
            "weight": round(sk.weight, 2) if sk else 1.0,
            "category": skill_category(name),
            "category_label": labels.get(skill_category(name), ""),
        })
    # 出现频次 × 技能权重 = 补齐优先级
    suggestions.sort(key=lambda s: s["missing_in"] * s["weight"], reverse=True)

    return {
        "profile": profile,
        "candidates_scanned": len(scored),
        "items": top,
        "skill_gaps": suggestions,
        "advice": _build_advice(profile, top, suggestions),
    }


def _build_advice(profile: dict[str, Any], top: list[dict[str, Any]],
                  gaps: list[dict[str, Any]]) -> list[str]:
    """给一段人话总结。宁可少说几句，也不要输出正确的废话。"""
    advice: list[str] = []

    if not profile["skills"]:
        advice.append(
            "简历里没有匹配到任何技能关键词。可能是内容太短，"
            "也可能是用词和招聘方的表述不一致——建议直接照抄目标岗位 JD 里的技术名词。"
        )
        return advice

    if profile["skill_count"] < 5:
        advice.append(
            f"只识别出 {profile['skill_count']} 个技能关键词，偏少。"
            f"招聘方的简历筛选普遍带关键词过滤，建议把掌握的工具、框架、语言逐个写明。"
        )

    if top:
        best = top[0]["score"]
        avg = sum(j["score"] for j in top) / len(top)
        advice.append(f"最高匹配度 {best:.0f} 分，前 {len(top)} 个岗位平均 {avg:.0f} 分。")

        weak = [j for j in top if j["breakdown"]["experience"] < 50]
        if len(weak) > len(top) * 0.5:
            advice.append(
                f"推荐结果里有 {len(weak)} 个岗位要求工作经验，对应届生不友好。"
                f"建议在筛选条件里勾选「仅校招/实习」以提高投递效率。"
            )

    if gaps:
        names = "、".join(g["skill"] for g in gaps[:5])
        advice.append(f"最值得优先补齐的技能：{names}。它们在你的目标岗位里出现频率最高。")

    if profile["education_rank"] <= 1:
        advice.append("简历中未识别到本科及以上学历信息，若有请明确写出，很多岗位会按学历硬性过滤。")

    return advice


def save_resume(user_id: int, name: str, text: str, profile: dict[str, Any]) -> int:
    """存档一份简历原文。

    raw_text 是用户粘进来的完整简历，含姓名、电话、邮箱——所以归属必须写死，
    和项目库、投递记录一个待遇。
    """
    from datetime import datetime, timezone

    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO resumes (user_id, name, raw_text, profile, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (user_id, name, text, json.dumps(profile, ensure_ascii=False),
         datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
    )
    conn.commit()
    return int(cur.lastrowid)
