"""采集基础设施：限速、风控识别、robots 检查、适配器基类。

设计取向说明（重要，改代码前请先读）：

本模块**刻意不实现**任何风控绕过手段——没有验证码识别、没有加密签名逆向、
没有浏览器指纹伪造、没有代理池轮换。理由有二：

  1. 那些属于对抗目标站点的安全机制，法律与道德风险都由使用者承担；
  2. 它们也不解决真问题——签名算法一变就全线失效，维护成本无穷大。

这里采取的姿态是「像一个手速正常的真人那样访问你本来就能看到的页面」：
用你自己的登录 Cookie，默认 4 秒以上一次请求，一旦对方返回风控页就干净停下、
如实上报原因，让你自己决定下一步。这是唯一可长期维持的做法。
"""
from __future__ import annotations

import asyncio
import random
import re
import time
import urllib.robotparser
from dataclasses import dataclass, field
from typing import Any, AsyncIterator
from urllib.parse import urljoin, urlparse

import httpx

from ..config import (
    DEFAULT_JITTER,
    DEFAULT_MIN_INTERVAL,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    DEFAULT_USER_AGENT,
)


# --------------------------------------------------------------------------
# 异常
# --------------------------------------------------------------------------
class CrawlError(Exception):
    """采集过程中的可预期错误，消息直接展示给用户，所以要写人话。"""


class RiskControlDetected(CrawlError):
    """目标站点返回了风控/验证页面。到此为止，不做任何绕过尝试。"""


class ConfigError(CrawlError):
    """数据源配置有问题。"""


# --------------------------------------------------------------------------
# 风控识别
# --------------------------------------------------------------------------
# 命中任一即判定被拦截。宁可误报停下来问一句，也不要在被风控后继续空转打请求。
RISK_SIGNALS = [
    "验证码", "安全验证", "滑动验证", "人机验证", "请完成验证", "拖动滑块",
    "访问过于频繁", "请求过于频繁", "操作频繁", "访问受限", "暂时无法访问",
    "captcha", "robot check", "access denied", "forbidden",
    "请稍后再试", "系统繁忙", "非法请求", "参数校验失败", "登录后查看", "请先登录",
]
RISK_STATUS = {401, 403, 405, 429, 503}


def looks_like_risk_control(status_code: int, text: str) -> str | None:
    """返回命中的风控信号；没命中返回 None。"""
    if status_code in RISK_STATUS:
        return f"HTTP {status_code}"
    lowered = text[:4000].lower()
    for signal in RISK_SIGNALS:
        if signal.lower() in lowered:
            return signal
    return None


# --------------------------------------------------------------------------
# 限速
# --------------------------------------------------------------------------
class RateLimiter:
    """请求间隔控制器。抖动是为了不呈现出机器般的等间隔节奏。"""

    def __init__(self, min_interval: float = DEFAULT_MIN_INTERVAL, jitter: float = DEFAULT_JITTER):
        self.min_interval = max(float(min_interval), 0.5)   # 低于 0.5 秒一律拉回，别把人家站点打疼
        self.jitter = max(float(jitter), 0.0)
        self._last = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        target = self._last + self.min_interval + random.uniform(0, self.jitter)
        delay = target - now
        if delay > 0:
            await asyncio.sleep(delay)
        self._last = time.monotonic()


# --------------------------------------------------------------------------
# robots.txt
# --------------------------------------------------------------------------
_robots_cache: dict[str, urllib.robotparser.RobotFileParser | None] = {}


async def check_robots(url: str, user_agent: str = "*") -> tuple[bool, str]:
    """检查 robots.txt 是否允许抓取该 URL。

    返回 (是否允许, 说明)。取不到 robots.txt 时按「允许」处理并说明原因——
    站点没提供规则不等于禁止。
    """
    parsed = urlparse(url)
    root = f"{parsed.scheme}://{parsed.netloc}"

    if root not in _robots_cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                resp = await client.get(urljoin(root, "/robots.txt"),
                                        headers={"User-Agent": DEFAULT_USER_AGENT})
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
                _robots_cache[root] = rp
            else:
                _robots_cache[root] = None
        except Exception:
            _robots_cache[root] = None

    rp = _robots_cache[root]
    if rp is None:
        return True, "未取到 robots.txt（视为未设限）"
    allowed = rp.can_fetch(user_agent, url)
    return allowed, ("robots.txt 允许" if allowed else "robots.txt 禁止抓取此路径")


# --------------------------------------------------------------------------
# 适配器
# --------------------------------------------------------------------------
@dataclass
class FetchResult:
    """一页的采集结果。"""
    items: list[dict[str, Any]] = field(default_factory=list)
    total: int | None = None
    has_more: bool = True
    note: str | None = None


@dataclass
class CrawlContext:
    keyword: str = ""
    city: str = ""
    pages: int = 1
    extra: dict[str, Any] = field(default_factory=dict)


class BaseAdapter:
    """所有数据源适配器的基类。

    子类只需实现 `fetch_page`，限速、重试、风控识别、robots 检查由基类统一负责。
    """

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.name: str = config["name"]
        self.display_name: str = config.get("display_name", self.name)
        self.enabled: bool = bool(config.get("enabled", False))
        self.requires_cookie: bool = bool(config.get("requires_cookie", False))
        self.robots_mode: str = config.get("robots_mode", "warn")   # strict / warn / off
        self.notes: str = config.get("notes", "")

        rl = config.get("rate_limit", {}) or {}
        self.limiter = RateLimiter(
            rl.get("min_interval", DEFAULT_MIN_INTERVAL),
            rl.get("jitter", DEFAULT_JITTER),
        )
        self.timeout = float(config.get("timeout", DEFAULT_TIMEOUT))
        self.retries = int(config.get("retries", DEFAULT_RETRIES))
        self.warnings: list[str] = []

    # -- 子类实现 ------------------------------------------------------
    async def fetch_page(self, client: httpx.AsyncClient, ctx: CrawlContext, page: int) -> FetchResult:
        raise NotImplementedError

    def build_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        headers.update({str(k): str(v) for k, v in (self.config.get("headers") or {}).items()})
        cookie = self.load_cookie()
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def load_cookie(self) -> str | None:
        """从 config/cookies/<name>.txt 读取用户自己的登录 Cookie。

        为什么用文件而不是环境变量：让用户从浏览器 DevTools 复制一行粘进去，
        比教一个大学生配环境变量现实得多。该目录已写进 .gitignore。
        """
        from ..config import CONFIG_DIR

        path = CONFIG_DIR / "cookies" / f"{self.name}.txt"
        if not path.exists():
            return None
        content = path.read_text(encoding="utf-8").strip()
        # 允许用户直接粘贴带 "Cookie: " 前缀的整行
        content = re.sub(r"^\s*cookie\s*:\s*", "", content, flags=re.I)
        return content or None

    # -- 主流程 --------------------------------------------------------
    async def crawl(self, ctx: CrawlContext) -> AsyncIterator[FetchResult]:
        """逐页产出结果。调用方负责入库，这样长任务能边采边存。"""
        if self.requires_cookie and not self.load_cookie():
            raise ConfigError(
                f"「{self.display_name}」需要登录态才能返回数据。\n"
                f"请在浏览器登录后打开 DevTools → Network，复制任意请求的 Cookie 整行，\n"
                f"保存到 config/cookies/{self.name}.txt 再重试。"
            )

        headers = self.build_headers()
        limits = httpx.Limits(max_connections=2, max_keepalive_connections=2)

        async with httpx.AsyncClient(
            timeout=self.timeout, headers=headers, follow_redirects=True, limits=limits
        ) as client:
            for page in range(1, ctx.pages + 1):
                await self.limiter.wait()
                result = await self._fetch_with_retry(client, ctx, page)
                yield result
                if not result.has_more or not result.items:
                    break

    async def _fetch_with_retry(self, client: httpx.AsyncClient, ctx: CrawlContext, page: int) -> FetchResult:
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                return await self.fetch_page(client, ctx, page)
            except RiskControlDetected:
                raise            # 风控不重试：重试只会让情况更糟
            except (httpx.HTTPError, CrawlError) as exc:
                last_err = exc
                if attempt < self.retries:
                    # 退避重试，纯粹为了应付网络抖动
                    await asyncio.sleep(2.0 * (attempt + 1))
        raise CrawlError(f"第 {page} 页采集失败：{last_err}")

    async def verify_robots(self, url: str) -> None:
        if self.robots_mode == "off":
            return
        allowed, reason = await check_robots(url)
        if not allowed:
            msg = f"[{self.display_name}] {reason}：{url}"
            if self.robots_mode == "strict":
                raise CrawlError(msg + "\n（该源 robots_mode=strict，已阻止本次采集）")
            self.warnings.append(msg)


# --------------------------------------------------------------------------
# 取值工具
# --------------------------------------------------------------------------
_INDEX_RE = re.compile(r"^(.*?)\[(\d+)\]$")


def dig(data: Any, path: str, default: Any = None) -> Any:
    """按 "a.b[0].c" 这样的点分路径取值，任一环节缺失即返回默认值。

    各站点接口层级都很深（resultbody.job.items），硬写 data["a"]["b"] 会到处 KeyError。
    """
    if not path:
        return data
    cur = data
    for part in path.split("."):
        if cur is None:
            return default
        m = _INDEX_RE.match(part)
        idx = None
        if m:
            part, idx = m.group(1), int(m.group(2))
        if part:
            if isinstance(cur, dict):
                cur = cur.get(part)
            else:
                return default
        if idx is not None:
            if isinstance(cur, (list, tuple)) and -len(cur) <= idx < len(cur):
                cur = cur[idx]
            else:
                return default
    return cur if cur is not None else default


def render_template(value: Any, ctx: CrawlContext, page: int) -> Any:
    """把配置里的 {keyword} / {city} / {page} 占位符替换成实际值。

    用手写替换而非 str.format，是因为站点参数里常有 JSON 花括号，format 会当场报错。
    """
    if not isinstance(value, str):
        return value
    mapping = {
        "keyword": ctx.keyword,
        "city": ctx.city,
        "page": str(page),
        "page0": str(page - 1),        # 有的接口页码从 0 起
        "offset": str((page - 1) * int(ctx.extra.get("page_size", 20))),
        "page_size": str(ctx.extra.get("page_size", 20)),
    }
    mapping.update({k: str(v) for k, v in ctx.extra.items()})
    out = value
    for key, val in mapping.items():
        out = out.replace("{" + key + "}", val)
    return out
