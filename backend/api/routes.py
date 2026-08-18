"""HTTP 接口层。薄薄一层：解析参数 → 调业务模块 → 返回。业务逻辑一律不写在这里。"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..analytics import engine
from ..config import DEFAULT_MAX_PAGES, MAX_PAGES_HARD_LIMIT
from ..crawler.base import ConfigError, CrawlError
from ..crawler.runner import list_runs, list_sources, run_crawl
from ..db import get_conn
from ..nlp.resume import match_jobs, parse_resume, save_resume
from ..nlp.skills import grouped_skills
from ..query import JobFilter, filter_options, get_job, search_jobs
from .deps import current_user_id, job_filter

router = APIRouter(prefix="/api")


# ==========================================================================
# 元数据
# ==========================================================================
@router.get("/meta/filters", summary="筛选器可选项（来自库中实际数据）")
def api_filter_options() -> dict[str, Any]:
    return filter_options()


@router.get("/meta/skills", summary="技能词典（按类别分组）")
def api_skills() -> dict[str, Any]:
    return {"groups": grouped_skills()}


# ==========================================================================
# 岗位检索
# ==========================================================================
@router.get("/jobs", summary="搜索岗位")
def api_search(f: JobFilter = Depends(job_filter)) -> dict[str, Any]:
    return search_jobs(f)


@router.get("/jobs/{job_id}", summary="岗位详情")
def api_job_detail(job_id: int) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="岗位不存在")
    return job


# ==========================================================================
# 分析
# ==========================================================================
@router.get("/analytics/overview", summary="概览指标")
def api_overview(f: JobFilter = Depends(job_filter)) -> dict[str, Any]:
    return engine.overview(f)


@router.get("/analytics/salary", summary="按维度的薪资分布")
def api_salary(
    f: JobFilter = Depends(job_filter),
    group_by: str = Query("city", pattern="^(city|education|industry|company_type|job_nature|source)$"),
    min_count: int = Query(5, ge=1),
    limit: int = Query(15, ge=1, le=50),
) -> dict[str, Any]:
    return engine.salary_by_group(f, group_by=group_by, min_count=min_count, limit=limit)


@router.get("/analytics/salary/histogram", summary="薪资直方图")
def api_salary_histogram(
    f: JobFilter = Depends(job_filter), bins: int = Query(12, ge=4, le=40)
) -> dict[str, Any]:
    return engine.salary_histogram(f, bins=bins)


@router.get("/analytics/education", summary="学历薪资阶梯")
def api_education(f: JobFilter = Depends(job_filter)) -> dict[str, Any]:
    return engine.education_ladder(f)


@router.get("/analytics/cities", summary="城市岗位量与薪资")
def api_cities(
    f: JobFilter = Depends(job_filter), limit: int = Query(20, ge=1, le=60)
) -> dict[str, Any]:
    return engine.city_analysis(f, limit=limit)


@router.get("/analytics/skills", summary="技能热度排行")
def api_skill_ranking(
    f: JobFilter = Depends(job_filter),
    limit: int = Query(30, ge=1, le=100),
    category: str | None = None,
    include_soft: bool = False,
) -> dict[str, Any]:
    return engine.skill_ranking(f, limit=limit, category=category, include_soft=include_soft)


@router.get("/analytics/skills/cooccurrence", summary="技能共现网络")
def api_skill_cooccurrence(
    f: JobFilter = Depends(job_filter),
    top_n: int = Query(18, ge=5, le=40),
    include_soft: bool = False,
) -> dict[str, Any]:
    return engine.skill_cooccurrence(f, top_n=top_n, include_soft=include_soft)


@router.get("/analytics/skills/tracks", summary="不同岗位方向的技能差异")
def api_skill_tracks(
    f: JobFilter = Depends(job_filter),
    tracks: list[str] = Query(default_factory=list),
    top_n: int = Query(12, ge=3, le=30),
) -> dict[str, Any]:
    return engine.skill_gap_by_track(f, tracks=tracks or None, top_n=top_n)


@router.get("/analytics/campus", summary="校招专项分析")
def api_campus(f: JobFilter = Depends(job_filter)) -> dict[str, Any]:
    return engine.campus_analysis(f)


@router.get("/analytics/trend", summary="发布量趋势")
def api_trend(
    f: JobFilter = Depends(job_filter), weeks: int = Query(16, ge=2, le=52)
) -> dict[str, Any]:
    return engine.publish_trend(f, weeks=weeks)


# ==========================================================================
# 简历匹配
# ==========================================================================
class MatchRequest(BaseModel):
    resume_text: str = Field(..., description="简历纯文本")
    preferred_cities: list[str] = Field(default_factory=list)
    campus_only: bool = True
    intern_only: bool = False
    limit: int = Field(20, ge=1, le=50)
    cities: list[str] = Field(default_factory=list)
    salary_min: int | None = None
    save_as: str | None = Field(None, description="传了就把简历存进本地库")


@router.post("/match", summary="简历 → 岗位匹配")
def api_match(req: MatchRequest, uid: int = Depends(current_user_id)) -> dict[str, Any]:
    if not req.resume_text.strip():
        raise HTTPException(status_code=400, detail="简历内容为空")

    f = JobFilter(
        cities=req.cities,
        campus_only=req.campus_only,
        intern_only=req.intern_only,
        salary_min=req.salary_min,
    )
    result = match_jobs(
        req.resume_text, f,
        preferred_cities=req.preferred_cities,
        limit=req.limit,
    )
    if req.save_as:
        result["resume_id"] = save_resume(uid, req.save_as, req.resume_text,
                                          result["profile"])
    return result


# ==========================================================================
# 岗位雷达（按登录用户自己的画像打分）
#
# 岗位池是公共的，打分是私人的：同一个岗位对不同用户的分数不一样，
# 所以这几个接口都要求登录，画像取自 user_profiles 表而非全局 yaml。
# ==========================================================================
@router.get("/radar", summary="按个人画像扫描并分档岗位")
def api_radar(
    f: JobFilter = Depends(job_filter),
    limit: int = Query(60, ge=1, le=200),
    include_excluded: bool = True,
    min_score: float = Query(0.0, ge=0, le=100),
    uid: int = Depends(current_user_id),
) -> dict[str, Any]:
    from ..matching.radar import scan
    from ..matching.scorer import ProfileNotConfigured, profile_for

    try:
        return scan(f, limit=limit, include_excluded=include_excluded,
                    min_score=min_score, profile=profile_for(uid))
    except ProfileNotConfigured as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/radar/profile", summary="当前生效的个人画像摘要")
def api_radar_profile(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..matching.radar import profile_summary, upcoming_timeline
    from ..matching.scorer import ProfileNotConfigured, profile_for

    try:
        p = profile_for(uid)
        return {"profile": profile_summary(p), "timeline": upcoming_timeline(profile=p)}
    except ProfileNotConfigured as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/radar/profile/full", summary="我的完整画像（编辑用）")
def api_full_profile(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..matching.scorer import profile_for

    p = dict(profile_for(uid))
    p.pop("_is_example", None)      # 内部标记，不该被用户编辑
    return {"profile": p}


class ProfileUpdate(BaseModel):
    profile: dict[str, Any] = Field(..., description="完整画像 YAML 结构（已解析为 JSON）")


@router.put("/radar/profile", summary="保存我的求职画像")
def api_save_profile(req: ProfileUpdate,
                     uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..auth import save_profile
    from ..matching.radar import profile_summary

    saved = save_profile(uid, req.profile)
    return {"status": "ok", "profile": profile_summary(saved)}


@router.post("/radar/reload", summary="从 profile.yaml 重新导入我的画像")
def api_radar_reload(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..auth import save_profile
    from ..matching.radar import profile_summary
    from ..matching.scorer import ProfileNotConfigured, reload_profile

    try:
        # 语义变了：不再是「刷新全局配置」，而是「用 yaml 覆盖我这一份」
        p = reload_profile()
        save_profile(uid, p)
        return {"status": "ok", "profile": profile_summary(p)}
    except ProfileNotConfigured as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/radar/job/{job_id}", summary="单个岗位的画像评分详情")
def api_radar_job(job_id: int, uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..matching.integrity import assess
    from ..matching.scorer import ProfileNotConfigured, profile_for, score_job

    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="岗位不存在")
    try:
        p = profile_for(uid)
        result = score_job(job, p)
    except ProfileNotConfigured as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 详情页也要给可信度，否则从列表点进来反而看不到红牌了
    return {"job": job, "score": result.__dict__,
            "integrity": assess(job, p).as_dict()}


@router.post("/resume/parse", summary="只解析简历，不做匹配")
def api_parse_resume(payload: dict = Body(...),
                     uid: int = Depends(current_user_id)) -> dict[str, Any]:
    text = str(payload.get("resume_text", ""))
    if not text.strip():
        raise HTTPException(status_code=400, detail="简历内容为空")
    return parse_resume(text)


# ==========================================================================
# 采集
#
# 这一组全部要求登录，理由和个人数据无关：
#   - /sources 会暴露各站点的配置与 Cookie 文件就绪状态
#   - /crawl 是拿**你自己的 Cookie** 去访问商业站点，被滥用可能导致账号封禁
#   - DELETE /jobs 能一次清空整个岗位库
# 服务默认只监听本机，但一旦有人改成 0.0.0.0 或做了端口转发，
# 这三个接口就是同一个局域网里任何人都能按的按钮。
# ==========================================================================
@router.get("/sources", summary="数据源清单与就绪状态")
def api_sources(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    try:
        return {"items": list_sources()}
    except (ConfigError, CrawlError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class CrawlRequest(BaseModel):
    source: str
    keyword: str = ""
    city: str = ""
    pages: int = Field(DEFAULT_MAX_PAGES, ge=1, le=MAX_PAGES_HARD_LIMIT)


# 后台任务句柄。采集是长任务，接口立刻返回 run_id，前端轮询进度。
_running: dict[int, asyncio.Task] = {}


@router.post("/crawl", summary="启动一次采集")
async def api_crawl(req: CrawlRequest,
                    uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..crawler.runner import get_source_config, start_run

    try:
        cfg = get_source_config(req.source)
    except ConfigError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not cfg.get("enabled", False):
        raise HTTPException(
            status_code=403,
            detail=(
                f"数据源「{cfg.get('display_name', req.source)}」当前未启用。\n"
                f"请在 config/sources.yaml 中把它的 enabled 改为 true。"
                f"改这一行代表你已阅读并接受该文件开头的合规说明。"
            ),
        )

    run_id = start_run(req.source, req.keyword, req.city, req.pages)

    async def _job() -> None:
        try:
            await run_crawl(req.source, req.keyword, req.city, req.pages, run_id=run_id)
        finally:
            _running.pop(run_id, None)

    _running[run_id] = asyncio.create_task(_job())
    return {"run_id": run_id, "status": "running", "source": req.source}


@router.get("/crawl/runs", summary="采集运行记录")
def api_runs(limit: int = Query(20, ge=1, le=100),
             uid: int = Depends(current_user_id)) -> dict[str, Any]:
    runs = list_runs(limit)
    for r in runs:
        r["is_running"] = r["id"] in _running
    return {"items": runs}


@router.delete("/jobs", summary="清除数据")
def api_delete_jobs(
    source: str = Query(..., description="要清除的数据源名；传 __all__ 清空全部"),
    uid: int = Depends(current_user_id),
) -> dict[str, Any]:
    conn = get_conn()
    if source == "__all__":
        deleted = conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
        conn.execute("DELETE FROM jobs")
    else:
        deleted = conn.execute(
            "SELECT COUNT(*) c FROM jobs WHERE source = ?", (source,)
        ).fetchone()["c"]
        conn.execute("DELETE FROM jobs WHERE source = ?", (source,))
    conn.commit()
    return {"deleted": deleted, "source": source}


@router.get("/health", summary="健康检查")
def api_health() -> dict[str, Any]:
    conn = get_conn()
    total = conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
    return {"status": "ok", "jobs": total}
