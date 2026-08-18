"""FastAPI 应用入口。

启动：`python run.py`，然后浏览器打开 http://127.0.0.1:8000
接口文档在 http://127.0.0.1:8000/docs
"""
from __future__ import annotations

import hashlib
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api.routes import router
from .api.routes_auth import router as auth_router
from .api.routes_profile import router as profile_router
from .config import FRONTEND_DIR
from .crawler.base import ConfigError, CrawlError
from .db import init_db
from .profile_db import init_profile_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_profile_db()
    yield


app = FastAPI(
    title="校园招聘信息聚合分析平台",
    description=(
        "面向中国大学生的招聘信息采集、分析与检索系统。\n\n"
        "⚠️ 采集商业招聘站点前请阅读 config/sources.yaml 开头的合规说明。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# 会话用 Cookie 承载，所以这里不能再写 allow_origins=["*"]——
# 带凭证的跨域必须是显式白名单，否则任意网页的 JS 都能借你的登录态打本机 API。
# 需要把前端跑在别的端口时，用 CJH_CORS_ORIGINS 逗号分隔追加。
_default_origins = [
    f"http://{host}:{port}"
    for host in ("127.0.0.1", "localhost")
    for port in (8000, 5173, 3000)
]
_extra = [o.strip() for o in os.environ.get("CJH_CORS_ORIGINS", "").split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_default_origins + _extra,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(CrawlError)
async def crawl_error_handler(request, exc: CrawlError):
    """采集类异常直接把人话消息返回给前端，不要吐 500 堆栈。"""
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(ConfigError)
async def config_error_handler(request, exc: ConfigError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


app.include_router(auth_router)
app.include_router(router)
app.include_router(profile_router)


@app.middleware("http")
async def no_stale_frontend(request, call_next):
    """前端资源一律走协商缓存（no-cache），不做强缓存。

    这不是性能考量而是正确性：浏览器默认会强缓存 .js/.css，改完代码刷新
    可能拿到「新的 account.js + 旧的 app.js」这种半新半旧的组合，表现是
    某些功能莫名其妙失效，而且极难排查——本地文件明明是对的。
    no-cache 仍然走 ETag 协商，没改动时是 304，不多传字节。
    """
    response = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def _asset_version() -> str:
    """前端文件的内容指纹。任何一个文件改了，它就变。"""
    h = hashlib.md5()
    for p in sorted(FRONTEND_DIR.glob("*.*")):
        if p.suffix in (".js", ".css"):
            h.update(p.name.encode())
            h.update(str(p.stat().st_mtime_ns).encode())
    return h.hexdigest()[:10]


_ASSET_RE = re.compile(r'(src|href)="(/static/[^"?]+\.(?:js|css))"')


@app.get("/", include_in_schema=False)
async def index():
    """把 index.html 里的资源引用打上版本号再吐出去。

    只靠 Cache-Control 挡不住浏览器对 <script src> 的缓存——实测改完代码
    刷新，页面加载的仍是上一版 app.js。URL 带上内容指纹之后，文件一改
    地址就变，任何层级的缓存都绕不过去，也就不会再出现「新 account.js
    配旧 app.js」那种半新半旧、极难排查的状态。
    """
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    html = _ASSET_RE.sub(rf'\1="\2?v={_asset_version()}"', html)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, must-revalidate"})


# 静态资源挂在最后，避免吃掉 /api 路由
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
