"""接口层的公共依赖：筛选器解析 + 鉴权。

## 筛选器

`job_filter` 把 query string 解析成 `JobFilter`。数组型参数用重复 key
（`?cities=上海&cities=北京`），与前端 `URLSearchParams.append` 的行为一致。

## 鉴权

**所有涉及个人数据的路由都必须挂 `Depends(current_user)`。**
个人数据接口漏挂一个，就等于把那张表对所有人敞开——所以这里只提供
三个依赖，且它们的差别只在「没登录时怎么办」：

    current_user      没登录 → 401。个人数据的默认选择。
    optional_user     没登录 → None。公共接口想「顺带看看是谁」时用。
    admin_user        非 admin → 403。用户管理类接口用。

token 同时接受 Cookie 和 `Authorization: Bearer`：浏览器走 Cookie（刷新
不掉线、JS 读不到），命令行调试走 Header。
"""
from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Query, Request

from .. import auth
from ..query import JobFilter

COOKIE_NAME = "cjh_session"


# --------------------------------------------------------------------------
# 筛选器
# --------------------------------------------------------------------------
def job_filter(
    keyword: str = "",
    cities: list[str] = Query(default_factory=list),
    sources: list[str] = Query(default_factory=list),
    industries: list[str] = Query(default_factory=list),
    company_types: list[str] = Query(default_factory=list),
    skills: list[str] = Query(default_factory=list),
    skills_mode: str = Query("and", pattern="^(and|or)$"),
    education: list[str] = Query(default_factory=list),
    education_min_rank: int | None = None,
    salary_min: int | None = Query(None, ge=0),
    salary_max: int | None = Query(None, ge=0),
    experience_max: float | None = Query(None, ge=0),
    job_natures: list[str] = Query(default_factory=list),
    campus_only: bool = False,
    intern_only: bool = False,
    fresh_only: bool = False,
    mt_only: bool = False,
    has_deadline: bool = False,
    exclude_expired: bool = False,
    fold_duplicates: bool = True,
    sort: str = "relevance",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> JobFilter:
    return JobFilter(
        keyword=keyword.strip(), cities=cities, sources=sources,
        industries=industries, company_types=company_types,
        skills=skills, skills_mode=skills_mode, education=education,
        education_min_rank=education_min_rank,
        salary_min=salary_min, salary_max=salary_max,
        experience_max=experience_max, job_natures=job_natures,
        campus_only=campus_only, intern_only=intern_only,
        fresh_only=fresh_only, mt_only=mt_only,
        has_deadline=has_deadline, exclude_expired=exclude_expired,
        fold_duplicates=fold_duplicates, sort=sort,
        page=page, page_size=page_size,
    )


def _token_from(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.cookies.get(COOKIE_NAME) or None


def optional_user(request: Request) -> dict[str, Any] | None:
    return auth.resolve_token(_token_from(request))


def current_user(user: dict[str, Any] | None = Depends(optional_user)) -> dict[str, Any]:
    if not user:
        # 一个账号都没有时给出不同的提示，前端据此跳到「创建账号」而不是「登录」
        detail = ("尚未创建任何账号，请先注册" if auth.user_count() == 0
                  else "未登录或会话已过期")
        raise HTTPException(401, detail)
    return user


def current_user_id(user: dict[str, Any] = Depends(current_user)) -> int:
    return int(user["id"])


def admin_user(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user
