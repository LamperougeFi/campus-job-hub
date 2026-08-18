"""个人数据库与内容生成的接口层。

薄层：解析参数 → 调业务模块 → 返回。业务逻辑一律不写在这里。

**这个文件里每一个碰个人数据的路由都必须带 `uid: int = Depends(current_user_id)`。**
漏一个就是把那张表对所有人敞开。判断标准很简单：只要函数体里出现了
`pdb.` 或 `resume_versions` / `generations`，它就得有 uid。
"""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from .. import profile_db as pdb
from ..generation.client import get_client, reset_client, usage_summary
from ..query import get_job
from .deps import current_user_id

router = APIRouter(prefix="/api")

_TABLES = {"projects", "experience", "education", "applications", "interviews"}


def _check_table(table: str) -> str:
    if table not in _TABLES:
        raise HTTPException(400, f"未知的数据表 {table!r}，可选：{', '.join(sorted(_TABLES))}")
    return table


# ==========================================================================
# 个人档案
# ==========================================================================
@router.get("/me", summary="个人档案")
def api_get_me(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    return {
        "me": pdb.get_me(uid),
        "education": pdb.list_rows("education", uid),
        "experience": pdb.list_rows("experience", uid),
        "project_count": len(pdb.list_rows("projects", uid)),
    }


@router.post("/me", summary="更新个人档案")
def api_update_me(data: dict = Body(...),
                  uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    return {"me": pdb.upsert_me(uid, data)}


@router.post("/me/import", summary="从 profile.yaml 导入初始数据并生成项目骨架")
def api_import_profile(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    imported = pdb.import_from_profile_yaml(uid)
    imported["project_skeletons"] = pdb.seed_project_skeletons(uid)
    return imported


# ==========================================================================
# 项目库 / 经历 / 教育 / 投递 / 面试 —— 共用一套 CRUD
# ==========================================================================
@router.get("/db/{table}", summary="列出记录")
def api_list(table: str, uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    return {"items": pdb.list_rows(_check_table(table), uid)}


@router.get("/db/{table}/{row_id}", summary="单条记录")
def api_get(table: str, row_id: int,
            uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    row = pdb.get_row(_check_table(table), uid, row_id)
    if not row:
        raise HTTPException(404, "记录不存在")
    return row


@router.post("/db/{table}", summary="新建记录")
def api_create(table: str, data: dict = Body(...),
               uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    return pdb.insert_row(_check_table(table), uid, data)


@router.put("/db/{table}/{row_id}", summary="更新记录")
def api_update(table: str, row_id: int, data: dict = Body(...),
               uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    row = pdb.update_row(_check_table(table), uid, row_id, data)
    if not row:
        raise HTTPException(404, "记录不存在")
    return row


@router.delete("/db/{table}/{row_id}", summary="删除记录")
def api_delete(table: str, row_id: int,
               uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    if not pdb.delete_row(_check_table(table), uid, row_id):
        raise HTTPException(404, "记录不存在")
    return {"deleted": row_id}


@router.get("/facts", summary="事实索引（生成时可引用的数字与专有名词）")
def api_facts(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    return pdb.project_fact_index(uid)


# ==========================================================================
# 生成
# ==========================================================================
@router.get("/generate/status", summary="生成层状态：API Key、预算、模型")
def api_gen_status(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    return {"client": get_client().status(uid), "usage": usage_summary(uid)}


@router.post("/generate/reload", summary="重新加载 .env（改完 Key 无需重启）")
def api_gen_reload(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    return {"client": reset_client().status(uid)}


class GenerateRequest(BaseModel):
    job_id: int
    kind: str = Field("resume", description="resume / cover_letter / greeting / "
                                            "interview / analysis / proposals")
    use_cache: bool = True
    want_projects: int = 4
    save: bool = False


def _load_job_and_score(job_id: int, uid: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """取岗位并按**这个用户自己的**画像打分。

    画像必须传：这个 score 会被写进 prompt 当作「系统对该岗位的匹配分析」，
    落回全局 yaml 意味着 AI 拿到的是另一个人的择业期、目标城市和匹配缺口，
    既算错也泄露。
    """
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "岗位不存在")
    score = None
    try:
        from ..matching.scorer import profile_for, score_job
        score = score_job(job, profile_for(uid)).__dict__
    except Exception:  # noqa: BLE001 - 打分失败不该阻塞生成
        score = None
    return job, score


@router.post("/generate", summary="按岗位生成内容")
def api_generate(req: GenerateRequest,
                 uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    job, score = _load_job_and_score(req.job_id, uid)

    from ..db import normalize_company

    intel = (pdb.list_rows("company_intel", uid, "company_norm = ?",
                           [normalize_company(job.get("company") or "")])
             if job.get("company") else [])

    if req.kind == "resume":
        from ..generation.resume import generate_resume, save_resume_version
        out = generate_resume(uid, job, score=score, intel=intel,
                              want_projects=req.want_projects, use_cache=req.use_cache)
        if req.save:
            out["resume_id"] = save_resume_version(
                uid, job["id"], out, title=f"{job.get('company') or ''} {job.get('title')}")
        return out

    if req.kind == "cover_letter":
        from ..generation.writing import generate_cover_letter
        return generate_cover_letter(uid, job, score=score, intel=intel,
                                     use_cache=req.use_cache)

    if req.kind == "interview":
        from ..db import get_conn
        from ..generation.writing import generate_interview_prep

        # 有已生成的简历就一并喂给模型——面试官追问的正是简历上写的东西
        row = get_conn().execute(
            "SELECT content_md FROM resume_versions WHERE user_id=? AND job_id=? "
            "ORDER BY id DESC LIMIT 1", (uid, job["id"])).fetchone()
        resume_md = (row["content_md"] or "") if row else ""
        return generate_interview_prep(uid, job, resume_md=resume_md, intel=intel,
                                       use_cache=req.use_cache)

    if req.kind == "analysis":
        from ..generation.writing import analyze_jd
        return analyze_jd(uid, job, score=score, use_cache=req.use_cache)

    if req.kind == "greeting":
        from ..generation.writing import generate_greeting
        return generate_greeting(uid, job, score=score, intel=intel,
                                 use_cache=req.use_cache)

    if req.kind == "proposals":
        from ..generation.proposals import generate_proposals, save_proposals
        from ..query import JobFilter, search_jobs

        # 同类岗位一起看：单份 JD 的要求可能只是那家公司的偏好，
        # 在多份同类岗位里反复出现的才是这个方向真正的入场券。
        related = []
        if job.get("title"):
            try:
                related = [j for j in search_jobs(
                    JobFilter(keyword=str(job["title"])[:12], page_size=12)
                ).get("items", []) if j.get("id") != job.get("id")]
            except Exception:  # noqa: BLE001 - 找不到同类岗位不该阻塞生成
                related = []
        out = generate_proposals(uid, job, related_jobs=related,
                                 use_cache=req.use_cache)
        if req.save:
            out["proposal_ids"] = save_proposals(uid, job.get("id"),
                                                 out.get("proposals", []))
        return out

    raise HTTPException(400, f"未知的生成类型 {req.kind!r}")


# ==========================================================================
# 手工粘 URL 入库 + 真实性校验
#
# 岗位本身是公共数据（谁抓到都一样），所以入库不隔离用户；但仍要求登录，
# 免得未鉴权的请求驱动本机去抓外网。
# ==========================================================================
class InboxRequest(BaseModel):
    urls: list[str] = Field(default_factory=list, description="一行一个岗位链接")
    manual: dict[str, Any] | None = Field(
        None, description="手动补全字段（title/company/city/salary/description 等）；"
                          "登录墙站点抓不到时走这条路")
    respect_robots: bool = True
    interval: float = Field(2.0, ge=0.5, le=30, description="批量入库的请求间隔（秒）")


@router.post("/inbox", summary="粘贴 URL 入库（单条或批量）")
async def api_inbox(req: InboxRequest,
                    uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..crawler.inbox import add_from_url, add_many

    urls = [u.strip() for u in req.urls if u.strip()]
    if not urls and not (req.manual or {}).get("title"):
        raise HTTPException(400, "请至少提供一个 URL，或手动填写岗位标题")

    if len(urls) <= 1:
        r = await add_from_url(urls[0] if urls else "", manual=req.manual,
                               respect_robots=req.respect_robots)
        return {"items": [r], "ok": r.get("ok", False)}

    results = await add_many(urls, respect_robots=req.respect_robots,
                             interval=req.interval)
    return {
        "items": results,
        "ok": any(r.get("ok") for r in results),
        "succeeded": sum(1 for r in results if r.get("ok")),
        "failed": sum(1 for r in results if not r.get("ok")),
    }


@router.post("/jobs/{job_id}/verify", summary="校验岗位链接是否仍然有效")
async def api_verify_job(job_id: int, respect_robots: bool = True,
                         uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..crawler.inbox import verify_job

    r = await verify_job(job_id, respect_robots=respect_robots)
    if not r.get("ok"):
        raise HTTPException(404, r.get("note") or "校验失败")
    return r


@router.get("/jobs/{job_id}/checks", summary="岗位链接的校验历史")
def api_check_history(job_id: int,
                      uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..crawler.inbox import check_history

    return {"items": check_history(job_id)}


@router.get("/resumes", summary="简历版本列表")
def api_resumes(job_id: int | None = None, limit: int = Query(20, ge=1, le=100),
                uid: int = Depends(current_user_id)) -> dict[str, Any]:
    pdb.init_profile_db()
    from ..db import get_conn

    where = "WHERE user_id = ?" + (" AND job_id = ?" if job_id else "")
    params: list[Any] = [uid] + ([job_id] if job_id else [])
    rows = get_conn().execute(
        f"SELECT id, job_id, title, status, created_at, "
        f"length(content_md) AS size FROM resume_versions {where} "
        f"ORDER BY id DESC LIMIT ?", params + [limit]).fetchall()
    return {"items": [dict(r) for r in rows]}


# ==========================================================================
# 补齐项目提案
# ==========================================================================
class ProposalUpdate(BaseModel):
    status: str | None = Field(None, description="proposed / building / done / dropped")
    repo_url: str | None = None


class PromoteRequest(BaseModel):
    outcome: str = Field("", description="做完后的实际结果")
    metrics: dict[str, Any] = Field(
        default_factory=dict,
        description="真实的量化数据。留空也可以——生成简历时数字只能来自这里，"
                    "所以宁缺毋滥。")


@router.get("/proposals", summary="我的补齐项目提案")
def api_proposals(status: str | None = None,
                  uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation.proposals import list_proposals

    return {"items": list_proposals(uid, status)}


@router.get("/proposals/{pid}", summary="提案详情")
def api_proposal(pid: int, uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation.proposals import get_proposal

    p = get_proposal(uid, pid)
    if not p:
        raise HTTPException(404, "提案不存在")
    return p


@router.put("/proposals/{pid}", summary="更新提案状态或仓库地址")
def api_update_proposal(pid: int, req: ProposalUpdate,
                        uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation.proposals import update_proposal

    try:
        p = update_proposal(uid, pid, status=req.status, repo_url=req.repo_url)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not p:
        raise HTTPException(404, "提案不存在")
    return p


@router.delete("/proposals/{pid}", summary="删除提案")
def api_delete_proposal(pid: int, uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation.proposals import delete_proposal

    if not delete_proposal(uid, pid):
        raise HTTPException(404, "提案不存在")
    return {"deleted": pid}


@router.post("/proposals/{pid}/promote", summary="做完了，转入项目库")
def api_promote_proposal(pid: int, req: PromoteRequest,
                         uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation.proposals import promote_to_project

    try:
        return promote_to_project(uid, pid, outcome=req.outcome, metrics=req.metrics)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@router.get("/gaps", summary="技能缺口分析（跨同类岗位）")
def api_gaps(keyword: str = Query("", description="岗位关键词，空则用全部 A/B 档岗位"),
             limit: int = Query(12, ge=1, le=40),
             uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation.proposals import analyze_gaps, my_skills
    from ..query import JobFilter, search_jobs

    f = JobFilter(keyword=keyword.strip(), page_size=40)
    jobs = search_jobs(f).get("items", [])
    return {
        "gaps": analyze_gaps(uid, jobs, limit=limit),
        "scanned_jobs": len(jobs),
        "my_skill_count": len(my_skills(uid)),
        "keyword": keyword,
    }


# ==========================================================================
# 导出
# ==========================================================================
DOCX_MIME = ("application/vnd.openxmlformats-officedocument."
             "wordprocessingml.document")


def _export_response(data: bytes | str, filename: str, mime: str) -> Response:
    from urllib.parse import quote

    body = data.encode("utf-8") if isinstance(data, str) else data
    # 中文文件名必须走 RFC 5987 的 filename*，否则各浏览器解析结果五花八门；
    # 同时保留一个 ASCII 的 filename 兜底给老客户端。
    #
    # 字符类必须写死成 ASCII 范围：`\w` 在 str 模式下是**匹配中文的**，
    # 用它做兜底等于没做——中文原样留在 header 里，而 HTTP header 只能是
    # latin-1，直接 UnicodeEncodeError 抛 500。
    # 先把扩展名摘出来再清洗主干：否则「简历.docx」会被削成「.docx」，
    # 那在 Unix 上是个隐藏文件，在 Windows 上直接是非法文件名。
    stem, _, ext = filename.rpartition(".")
    if not stem:
        stem, ext = filename, "bin"
    stem = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._-]", "_", stem)).strip("._-")
    ascii_name = f"{stem or 'export'}.{re.sub(r'[^A-Za-z0-9]', '', ext) or 'bin'}"
    disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return Response(content=body, media_type=mime,
                    headers={"Content-Disposition": disp})


def _export_bundle(uid: int, resume: dict[str, Any], markdown: str,
                   job: dict[str, Any] | None, fmt: str, title: str) -> Response:
    from ..generation import export as ex

    if fmt == "md":
        return _export_response(markdown, ex.safe_filename(title, suffix=".md"),
                                "text/markdown; charset=utf-8")
    if fmt != "docx":
        raise HTTPException(400, f"不支持的格式 {fmt!r}，可选：docx / md")
    if not ex.available():
        raise HTTPException(503, ex.install_hint())

    data = ex.resume_to_docx(resume, me=pdb.get_me(uid), job=job,
                             education=pdb.list_rows("education", uid))
    return _export_response(data, ex.safe_filename(title), DOCX_MIME)


class ExportRequest(BaseModel):
    """导出工作台里刚生成、尚未入库的内容。"""
    kind: str = Field("resume", description="resume / cover_letter")
    format: str = Field("docx", description="docx / md")
    resume: dict[str, Any] | None = None
    letter: dict[str, Any] | None = None
    markdown: str = ""
    job_id: int | None = None


@router.get("/export/status", summary="导出能力：Word 是否可用")
def api_export_status(uid: int = Depends(current_user_id)) -> dict[str, Any]:
    from ..generation import export as ex

    ok = ex.available()
    return {"docx": ok, "md": True, "hint": None if ok else ex.install_hint()}


@router.post("/export", summary="导出未保存的生成结果")
def api_export(req: ExportRequest, uid: int = Depends(current_user_id)) -> Response:
    from ..generation import export as ex

    pdb.init_profile_db()
    job = get_job(req.job_id) if req.job_id else None
    tag = " ".join(x for x in ((job or {}).get("company"), (job or {}).get("title")) if x)

    if req.kind == "cover_letter":
        if req.format == "md":
            return _export_response(req.markdown,
                                    ex.safe_filename("求职信", tag, suffix=".md"),
                                    "text/markdown; charset=utf-8")
        if not ex.available():
            raise HTTPException(503, ex.install_hint())
        if not req.letter:
            raise HTTPException(400, "缺少求职信内容")
        data = ex.cover_letter_to_docx(req.letter, me=pdb.get_me(uid), job=job)
        return _export_response(data, ex.safe_filename("求职信", tag), DOCX_MIME)

    if not req.resume and req.format == "docx":
        raise HTTPException(400, "缺少简历结构化内容，无法排版；可改用 md 格式")
    return _export_bundle(uid, req.resume or {}, req.markdown, job,
                          req.format, f"简历 {tag}".strip())


@router.get("/resumes/{resume_id}/export", summary="导出已保存的简历")
def api_export_resume(resume_id: int, format: str = Query("docx", pattern="^(docx|md)$"),
                      uid: int = Depends(current_user_id)) -> Response:
    import json

    from ..db import get_conn

    pdb.init_profile_db()
    row = get_conn().execute(
        "SELECT * FROM resume_versions WHERE id=? AND user_id=?",
        (resume_id, uid)).fetchone()
    if not row:
        raise HTTPException(404, "简历不存在")

    d = dict(row)
    try:
        resume = json.loads(d.get("content_json") or "{}")
    except (ValueError, TypeError):
        resume = {}
    job = get_job(d["job_id"]) if d.get("job_id") else None
    return _export_bundle(uid, resume, d.get("content_md") or "", job, format,
                          d.get("title") or "简历")


@router.get("/resumes/{resume_id}", summary="简历详情")
def api_resume_detail(resume_id: int,
                      uid: int = Depends(current_user_id)) -> dict[str, Any]:
    import json

    from ..db import get_conn

    row = get_conn().execute(
        "SELECT * FROM resume_versions WHERE id=? AND user_id=?",
        (resume_id, uid)).fetchone()
    if not row:
        raise HTTPException(404, "简历不存在")
    d = dict(row)
    for f in ("content_json", "generation_meta", "fact_check", "used_project_ids"):
        if d.get(f):
            try:
                d[f] = json.loads(d[f])
            except (ValueError, TypeError):
                pass
    return d
