"""账号：注册、登录、会话、改密、账号管理。

设计上的几个取舍：

* **第一个注册的人是 admin**，之后默认 owner。这台机器是谁装的谁管，
  不需要预置账号，也就没有默认密码这种东西可泄露。
* **首个账号自动接管存量数据**。升级到多用户之前录进去的简历、项目、
  投递记录都是无主的，跑一次迁移把它们归到第一个账号名下——否则老用户
  升级完会发现自己的数据「不见了」。
* **登录失败按用户名限流**。本地部署也可能开在局域网上，几行代码换掉
  一整类暴力破解，值得。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import auth
from .. import profile_db as pdb
from .deps import COOKIE_NAME, current_user, optional_user

router = APIRouter(prefix="/api/auth", tags=["账号"])

# 用户名 → (连续失败次数, 最近一次失败时间)。进程内存即可：
# 本地单进程部署，重启清零不构成风险，也省掉一张表。
_FAILS: dict[str, tuple[int, float]] = {}
MAX_FAILS = 5
LOCK_SECONDS = 300


def _fail_state(username: str) -> tuple[int, float]:
    now = time.time()
    # 顺手清掉过期条目。不清的话，拿随机用户名连打就能让这个字典无限长大。
    if len(_FAILS) > 256:
        for k, (_, t) in list(_FAILS.items()):
            if now - t > LOCK_SECONDS:
                _FAILS.pop(k, None)
    n, ts = _FAILS.get(username, (0, 0.0))
    if n and now - ts > LOCK_SECONDS:
        _FAILS.pop(username, None)
        return 0, 0.0
    return n, ts


def _adopt_local_profile(user_id: int) -> bool:
    """首个账号接管本机 config/profile.yaml 里的求职画像。

    只对第一个账号做。这个人就是装这台机器的人，画像本来就是他写的；
    让他注册完还要再点一次「从 yaml 导入」纯属多余。后续注册的人拿的是
    脱敏模板——把别人的教育经历、目标城市塞给新用户是最不能犯的错。
    """
    from ..matching.scorer import PROFILE_FILE, load_profile

    if not PROFILE_FILE.exists():
        return False
    try:
        p = dict(load_profile())
    except Exception:  # noqa: BLE001 - 画像坏了不该挡住注册
        return False
    if p.pop("_is_example", False):
        return False
    auth.save_profile(user_id, p)
    return True


def _set_cookie(response: Response, token: str, max_age: int) -> None:
    # httponly：JS 读不到，XSS 也偷不走。secure 不能开——本地是 http。
    response.set_cookie(COOKIE_NAME, token, max_age=max_age, httponly=True,
                        samesite="lax", path="/")


class RegisterRequest(BaseModel):
    username: str = Field(..., description="3–32 位，字母数字下划线连字符点")
    password: str
    display_name: str | None = None


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordChangeRequest(BaseModel):
    old_password: str
    new_password: str


@router.get("/state", summary="鉴权状态：是否需要初始化、当前登录的是谁")
def api_auth_state(user: dict[str, Any] | None = Depends(optional_user)) -> dict[str, Any]:
    count = auth.user_count()
    return {
        "needs_setup": count == 0,   # 前端据此决定跳注册还是跳登录
        "user_count": count,
        "authenticated": user is not None,
        "user": user,
    }


@router.post("/register", summary="注册账号")
def api_register(req: RegisterRequest, request: Request, response: Response) -> dict[str, Any]:
    first = auth.user_count() == 0
    try:
        # 第一个人是 admin：这台机器是他装的，用户管理归他
        user = auth.create_user(req.username, req.password, req.display_name,
                                role="admin" if first else "owner")
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e

    pdb.init_profile_db()
    adopted = 0
    if first:
        # 升级前录入的数据是无主的，归给第一个账号，否则老用户会以为数据丢了
        adopted = int(pdb.migrate_to_multiuser(owner_id=user["id"]).get("assigned", 0))
        _adopt_local_profile(user["id"])
    auth.ensure_profile(user["id"])

    session = auth.login(req.username, req.password,
                         user_agent=request.headers.get("user-agent"))
    _set_cookie(response, session["token"], auth.SESSION_DAYS * 86400)
    return {"user": user, "token": session["token"], "is_first_user": first,
            "adopted_rows": adopted}


@router.post("/login", summary="登录")
def api_login(req: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    name = (req.username or "").strip()
    fails, ts = _fail_state(name)
    if fails >= MAX_FAILS:
        wait = int(LOCK_SECONDS - (time.time() - ts))
        raise HTTPException(429, f"失败次数过多，请 {max(wait, 1)} 秒后再试")

    try:
        session = auth.login(name, req.password,
                             user_agent=request.headers.get("user-agent"))
    except auth.AuthError as e:
        _FAILS[name] = (fails + 1, time.time())
        raise HTTPException(401, str(e)) from e

    _FAILS.pop(name, None)
    pdb.init_profile_db()
    auth.ensure_profile(session["user"]["id"])
    _set_cookie(response, session["token"], auth.SESSION_DAYS * 86400)
    return session


@router.post("/logout", summary="退出登录")
def api_logout(request: Request, response: Response) -> dict[str, Any]:
    token = request.cookies.get(COOKIE_NAME)
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
    ok = auth.logout(token) if token else False
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": ok}


@router.post("/logout-all", summary="退出全部设备")
def api_logout_all(response: Response,
                   user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    n = auth.logout_all(int(user["id"]))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"revoked": n}


@router.post("/password", summary="修改密码")
def api_change_password(req: PasswordChangeRequest, response: Response,
                        user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    try:
        auth.change_password(int(user["id"]), req.old_password, req.new_password)
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    # 改完密码把所有会话踢掉，包括当前这个——密码泄露后改密才真的有意义
    auth.logout_all(int(user["id"]))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True, "note": "密码已修改，所有设备需重新登录"}


@router.get("/users", summary="账号列表（仅管理员可见完整信息）")
def api_users(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if user.get("role") == "admin":
        return {"items": auth.list_users(), "admin": True}
    # 非管理员只看得到自己，看不到这台机器上还有谁
    return {"items": [user], "admin": False}


@router.delete("/users/{user_id}", summary="删除账号及其全部个人数据")
def api_delete_user(user_id: int,
                    confirm: str = Body(..., embed=True,
                                        description="填入被删账号的用户名以确认"),
                    user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    target = auth.get_user(user_id)
    if not target:
        raise HTTPException(404, "账号不存在")
    if user.get("role") != "admin" and int(user["id"]) != user_id:
        raise HTTPException(403, "只能删除自己的账号")
    if confirm != target["username"]:
        raise HTTPException(400, "确认用的用户名不匹配，未执行删除")

    removed = pdb.purge_user_data(user_id)
    auth.delete_user(user_id)
    return {"deleted": user_id, "rows_removed": removed}
