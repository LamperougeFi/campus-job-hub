"""LLM 客户端：Anthropic API 封装 + 缓存 + 成本控制 + 离线降级。

## 双模式设计

没有配置 API Key 时，整条生成链路仍然可用——每个生成模块自带一个规则驱动的
离线实现，`generate()` 在无 Key 时调用它。这不是摆设：

  * 你还没申请 Key 就能看到完整效果，判断这套东西值不值得配；
  * 测试可以覆盖全链路而不花一分钱、不依赖网络；
  * API 挂了或超预算时系统降级而不是罢工。

离线结果会被明确标记 `offline=True`，前端显示「规则生成·未调用 AI」。

## 三条省钱的措施

  1. **Prompt caching**：把稳定内容（个人档案、项目库）放进 system 块并打
     cache_control，把每次都变的 JD 放进 user 消息。缓存是**前缀匹配**——
     顺序反了就一次也命中不了。命中后这部分按 0.1 倍计价。
  2. **结果缓存**：同样的输入（input_hash）直接返回历史结果，不重复调用。
  3. **预算上限**：按日累计成本，超限拒绝调用并说明，而不是悄悄烧钱。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, TypeVar

from pydantic import BaseModel

from ..db import get_conn, transaction

# --------------------------------------------------------------------------
# 模型与定价（美元 / 每百万 token）
# --------------------------------------------------------------------------
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "claude-opus-5": (5.00, 25.00),
    "claude-sonnet-5": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
}

# 缓存写入按输入价 1.25 倍（5 分钟 TTL），命中读取按 0.1 倍
CACHE_WRITE_MULTIPLIER = 1.25
CACHE_READ_MULTIPLIER = 0.10

# 按任务难度分配模型：选材是机械活，终稿才值得用最强的
DEFAULT_MODELS = {
    "select": "claude-haiku-4-5",     # 项目选材：从候选里挑几个，便宜的够用
    "resume": "claude-opus-5",        # 简历终稿：质量直接决定投递效果
    "cover_letter": "claude-opus-5",
    "interview": "claude-sonnet-5",   # 面试题：量大，中档模型性价比高
    "analysis": "claude-sonnet-5",
}

DEFAULT_MAX_TOKENS = 16000            # 非流式的安全上限；Opus 5 默认开启思考，
                                      # thinking 与正文共享这个额度，别设太小
DEFAULT_EFFORT = "medium"             # low/medium/high/xhigh/max
DEFAULT_DAILY_BUDGET_USD = 5.0


class BudgetExceeded(Exception):
    """当日预算用尽。消息直接给用户看。"""


class GenerationError(Exception):
    """生成失败，消息可直接展示。"""


T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMResult:
    data: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    model: str = ""
    offline: bool = False           # True = 规则生成，未调用 API
    cached: bool = False            # True = 命中本地结果缓存
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost: float = 0.0
    latency_ms: int = 0
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model, "offline": self.offline, "cached": self.cached,
            "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
            "cache_read": self.cache_read, "cache_write": self.cache_write,
            "cost": round(self.cost, 6), "latency_ms": self.latency_ms,
            "note": self.note,
        }


def estimate_cost(model: str, tokens_in: int, tokens_out: int,
                  cache_read: int = 0, cache_write: int = 0) -> float:
    """按官方定价估算单次调用成本（美元）。

    注意 usage.input_tokens 只是**未缓存**的部分，缓存读写是独立字段，
    三者相加才是完整的输入量。
    """
    in_price, out_price = MODEL_PRICING.get(model, (5.0, 25.0))
    return (
        tokens_in * in_price
        + tokens_out * out_price
        + cache_write * in_price * CACHE_WRITE_MULTIPLIER
        + cache_read * in_price * CACHE_READ_MULTIPLIER
    ) / 1_000_000


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def input_hash(*parts: Any) -> str:
    """输入指纹：同样的输入不重复花钱。"""
    blob = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


# --------------------------------------------------------------------------
# 成本与预算
# --------------------------------------------------------------------------
def record_call(user_id: int, purpose: str, result: LLMResult,
                error: str | None = None) -> None:
    with transaction() as conn:
        conn.execute(
            "INSERT INTO llm_calls (user_id, purpose, model, tokens_in, tokens_out, "
            "cache_read, cache_write, cost_estimate, latency_ms, cache_hit, error, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, purpose, result.model, result.tokens_in, result.tokens_out,
             result.cache_read, result.cache_write, result.cost, result.latency_ms,
             int(result.cached), error, _now()),
        )


def spend_today(user_id: int) -> float:
    """预算按用户各算各的——多用户下共用一个额度会互相挤占。"""
    row = get_conn().execute(
        "SELECT COALESCE(SUM(cost_estimate), 0) AS s FROM llm_calls "
        "WHERE user_id = ? AND date(created_at) = date('now', 'localtime')",
        (user_id,)
    ).fetchone()
    return float(row["s"] or 0.0)


def usage_summary(user_id: int, days: int = 30) -> dict[str, Any]:
    conn = get_conn()
    total = conn.execute(
        "SELECT COUNT(*) c, COALESCE(SUM(cost_estimate),0) cost, "
        "COALESCE(SUM(tokens_in),0) tin, COALESCE(SUM(tokens_out),0) tout, "
        "COALESCE(SUM(cache_read),0) cr, COALESCE(SUM(cache_write),0) cw, "
        "SUM(cache_hit) hits "
        "FROM llm_calls WHERE user_id = ? AND created_at >= date('now', ?)",
        (user_id, f"-{days} days"),
    ).fetchone()
    by_purpose = conn.execute(
        "SELECT purpose, COUNT(*) c, COALESCE(SUM(cost_estimate),0) cost "
        "FROM llm_calls WHERE user_id = ? AND created_at >= date('now', ?) "
        "GROUP BY purpose ORDER BY cost DESC",
        (user_id, f"-{days} days"),
    ).fetchall()
    calls = total["c"] or 0
    return {
        "days": days,
        "calls": calls,
        "cost_usd": round(total["cost"] or 0.0, 4),
        "tokens_in": total["tin"] or 0,
        "tokens_out": total["tout"] or 0,
        "cache_read": total["cr"] or 0,
        "cache_write": total["cw"] or 0,
        "cache_hit_rate": round((total["hits"] or 0) / calls, 3) if calls else 0.0,
        "spend_today": round(spend_today(user_id), 4),
        "by_purpose": [
            {"purpose": r["purpose"], "calls": r["c"], "cost_usd": round(r["cost"], 4)}
            for r in by_purpose
        ],
    }


# --------------------------------------------------------------------------
# 结果缓存
# --------------------------------------------------------------------------
def cache_lookup(user_id: int, kind: str, ihash: str) -> dict[str, Any] | None:
    row = get_conn().execute(
        "SELECT * FROM generations WHERE user_id=? AND kind=? AND input_hash=? "
        "ORDER BY id DESC LIMIT 1", (user_id, kind, ihash),
    ).fetchone()
    return dict(row) if row else None


def cache_store(user_id: int, kind: str, ihash: str, job_id: int | None,
                content_json: dict[str, Any],
                content_md: str, result: LLMResult, prompt_version: str) -> int:
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO generations (user_id, job_id, kind, content_md, content_json, "
            "model, prompt_version, input_hash, tokens_in, tokens_out, cache_read, "
            "cache_write, cost_estimate, offline, status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, job_id, kind, content_md,
             json.dumps(content_json, ensure_ascii=False), result.model, prompt_version,
             ihash, result.tokens_in, result.tokens_out, result.cache_read,
             result.cache_write, result.cost, int(result.offline), "draft", _now()),
        )
        return int(cur.lastrowid)


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------
class LLMClient:
    """统一入口。有 Key 走 Anthropic API，没有就走各模块自带的规则实现。"""

    def __init__(self, daily_budget: float | None = None, effort: str | None = None):
        self.api_key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip() or None
        if not self.api_key:
            self.api_key = self._read_env_file()
        self.daily_budget = float(
            daily_budget if daily_budget is not None
            else os.environ.get("CJH_DAILY_BUDGET", DEFAULT_DAILY_BUDGET_USD)
        )
        self.effort = effort or os.environ.get("CJH_EFFORT", DEFAULT_EFFORT)
        self._client = None

    @staticmethod
    def _read_env_file() -> str | None:
        """从项目根的 .env 读 Key——比教人配环境变量现实得多。"""
        from ..config import BASE_DIR

        path = BASE_DIR / ".env"
        if not path.exists():
            return None
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("ANTHROPIC_API_KEY"):
                _, _, val = line.partition("=")
                return val.strip().strip('"').strip("'") or None
        return None

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def status(self, user_id: int) -> dict[str, Any]:
        spent = spend_today(user_id)
        return {
            "available": self.available,
            "mode": "api" if self.available else "offline",
            "daily_budget_usd": self.daily_budget,
            "spend_today": round(spent, 4),
            "budget_left": round(max(0.0, self.daily_budget - spent), 4),
            "effort": self.effort,
            "models": DEFAULT_MODELS,
            "hint": None if self.available else (
                "未检测到 ANTHROPIC_API_KEY。当前为离线模式：所有生成走规则实现，"
                "结果可用但不如 AI 贴合。要启用 AI，在项目根目录建一个 .env 文件，"
                "写入 ANTHROPIC_API_KEY=sk-ant-... 即可（该文件已在 .gitignore 中）。"
            ),
        }

    def _sdk(self):
        if self._client is None:
            import anthropic

            # SDK 自带指数退避重试（429 / 5xx / 连接错误），这里给到 3 次
            self._client = anthropic.Anthropic(api_key=self.api_key, max_retries=3)
        return self._client

    # ----------------------------------------------------------------------
    def generate(
        self,
        user_id: int,
        purpose: str,
        schema: type[T],
        stable_context: str,
        task: str,
        offline_fn: Callable[[], dict[str, Any]],
        model: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        cache_kind: str | None = None,
        job_id: int | None = None,
        prompt_version: str = "v1",
        use_cache: bool = True,
    ) -> LLMResult:
        """结构化生成的统一入口。

        参数
        ----
        stable_context  跨请求不变的内容（角色设定、个人档案、项目库）。
                        它会被放进 system 块并打上 cache_control——**必须**是稳定的，
                        混进时间戳或 JD 之类的变动内容，缓存一次也命不中。
        task            本次请求特有的内容（目标 JD、具体要求）。放在 user 消息里。
        offline_fn      无 Key / 超预算 / 调用失败时的规则实现，返回同构 dict。
        """
        kind = cache_kind or purpose
        ihash = input_hash(purpose, prompt_version, stable_context, task, schema.__name__)

        # --- 1. 结果缓存 ---
        if use_cache:
            hit = cache_lookup(user_id, kind, ihash)
            if hit:
                r = LLMResult(
                    data=json.loads(hit["content_json"] or "{}"),
                    text=hit["content_md"] or "", model=hit["model"] or "",
                    offline=bool(hit["offline"]), cached=True,
                    note="命中历史结果，未重复调用",
                )
                record_call(user_id, purpose, r)
                return r

        # --- 2. 离线降级 ---
        if not self.available:
            return self._run_offline(user_id, purpose, kind, ihash, job_id, offline_fn,
                                     prompt_version, "未配置 API Key，使用规则生成")

        left = self.daily_budget - spend_today(user_id)
        if left <= 0:
            return self._run_offline(
                user_id, purpose, kind, ihash, job_id, offline_fn, prompt_version,
                f"当日预算 ${self.daily_budget:.2f} 已用尽，降级为规则生成",
            )

        # --- 3. 调用 API ---
        model = model or DEFAULT_MODELS.get(purpose, "claude-opus-5")
        t0 = time.monotonic()
        try:
            resp = self._sdk().messages.parse(
                model=model,
                max_tokens=max_tokens,
                output_format=schema,
                output_config={"effort": self.effort},
                # 稳定前缀打缓存断点：命中后这部分按 0.1 倍计价
                system=[{
                    "type": "text",
                    "text": stable_context,
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=[{"role": "user", "content": task}],
            )
        except Exception as exc:  # noqa: BLE001 - 统一降级，不让生成链路整条断掉
            msg = self._explain(exc)
            r = self._run_offline(user_id, purpose, kind, ihash, job_id, offline_fn,
                                  prompt_version, f"API 调用失败，已降级：{msg}")
            record_call(user_id, purpose, r, error=msg)
            return r

        latency = int((time.monotonic() - t0) * 1000)
        u = resp.usage
        result = LLMResult(
            data=(resp.parsed_output.model_dump() if resp.parsed_output else {}),
            text=next((b.text for b in resp.content if b.type == "text"), ""),
            model=model, offline=False, cached=False,
            tokens_in=u.input_tokens or 0,
            tokens_out=u.output_tokens or 0,
            cache_read=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0,
            latency_ms=latency,
        )
        result.cost = estimate_cost(model, result.tokens_in, result.tokens_out,
                                    result.cache_read, result.cache_write)

        if resp.stop_reason == "refusal":
            result.note = "模型拒绝了本次请求。请检查输入内容是否触发了安全策略。"
        elif resp.stop_reason == "max_tokens":
            result.note = f"输出被 max_tokens({max_tokens}) 截断，结果可能不完整。"

        record_call(user_id, purpose, result)
        if use_cache and result.data:
            cache_store(user_id, kind, ihash, job_id, result.data, result.text,
                        result, prompt_version)
        return result

    # ----------------------------------------------------------------------
    def _run_offline(self, user_id: int, purpose: str, kind: str, ihash: str,
                     job_id: int | None,
                     offline_fn: Callable[[], dict[str, Any]], prompt_version: str,
                     note: str) -> LLMResult:
        t0 = time.monotonic()
        try:
            data = offline_fn()
        except Exception as exc:  # noqa: BLE001
            raise GenerationError(f"离线生成也失败了：{type(exc).__name__}: {exc}") from exc
        r = LLMResult(
            data=data, text=data.get("markdown", "") if isinstance(data, dict) else "",
            model="offline-rules", offline=True,
            latency_ms=int((time.monotonic() - t0) * 1000), note=note,
        )
        record_call(user_id, purpose, r)
        cache_store(user_id, kind, ihash, job_id, data, r.text, r, prompt_version)
        return r

    @staticmethod
    def _explain(exc: Exception) -> str:
        """把 SDK 异常翻译成人话。"""
        name = type(exc).__name__
        table = {
            "AuthenticationError": "API Key 无效或已失效，请检查 .env 中的 ANTHROPIC_API_KEY",
            "PermissionDeniedError": "API Key 没有访问该模型的权限",
            "RateLimitError": "触发速率限制，稍后再试",
            "NotFoundError": "模型 ID 不存在，请检查配置",
            "APIConnectionError": "网络连接失败，检查网络或代理设置",
            "BadRequestError": "请求参数有误",
        }
        for key, msg in table.items():
            if key in name:
                return f"{msg}（{name}）"
        return f"{name}: {exc}"


_client: LLMClient | None = None


def get_client() -> LLMClient:
    global _client
    if _client is None:
        _client = LLMClient()
    return _client


def reset_client() -> LLMClient:
    """改了 .env 之后重新加载，不用重启服务。"""
    global _client
    _client = LLMClient()
    return _client
