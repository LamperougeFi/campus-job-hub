"""用户账号与会话。

## 设计取向

**本地优先，但认真做。** 这套系统本来是单人自用的，加多用户是为了让别人也能用
同一套代码，而不是为了做成一个对外的招聘服务——那会改变整件事的法律性质
（见 README 合规章节）。所以这里的目标是「多个人各用各的、数据互不可见」，
不是「支撑并发注册的公网服务」。

即便如此，密码该怎么存还是得怎么存：

  * **PBKDF2-HMAC-SHA256，20 万轮，每人独立 salt**。用标准库实现，不引入
    bcrypt/argon2 依赖，也绝不自己发明哈希方案。
  * 密码**永不**落库、永不进日志、永不出现在任何 API 响应里。
  * 校验用 `secrets.compare_digest` 做常数时间比较，避免计时侧信道。

## 会话

随机 token（32 字节）+ 过期时间，存库。没有 JWT——本地单机场景下它只会
增加复杂度和「密钥放哪」的问题，而不带来任何好处。
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import get_conn, transaction

PBKDF2_ROUNDS = 200_000
SESSION_DAYS = 30
TOKEN_BYTES = 32

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_\-\.]{3,32}$")

AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT NOT NULL UNIQUE,
    display_name   TEXT,
    password_hash  TEXT NOT NULL,
    password_salt  TEXT NOT NULL,
    rounds         INTEGER NOT NULL,
    role           TEXT NOT NULL DEFAULT 'owner',   -- owner / viewer
    created_at     TEXT NOT NULL,
    last_login_at  TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    user_agent  TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

-- 每用户一份求职画像。原来放在 config/profile.yaml，多用户后必须进库，
-- 否则两个人共用一份匹配规则，打分结果毫无意义。
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id     INTEGER PRIMARY KEY,
    profile_json TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
"""


class AuthError(Exception):
    """认证失败。消息直接给用户看，所以措辞要具体但不能泄露账号是否存在。"""


def init_auth() -> None:
    conn = get_conn()
    conn.executescript(AUTH_SCHEMA)
    conn.commit()


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# 密码
# --------------------------------------------------------------------------
def hash_password(password: str, salt: str | None = None,
                  rounds: int = PBKDF2_ROUNDS) -> tuple[str, str, int]:
    """返回 (hash_hex, salt_hex, rounds)。salt 每人独立，防止彩虹表批量破解。"""
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(salt), rounds)
    return dk.hex(), salt, rounds


def verify_password(password: str, stored_hash: str, salt: str, rounds: int) -> bool:
    calc, _, _ = hash_password(password, salt, rounds)
    # 常数时间比较：普通 == 会因为提前返回而泄露前缀匹配长度
    return secrets.compare_digest(calc, stored_hash)


def check_password_strength(password: str) -> str | None:
    """返回问题描述；None 表示通过。

    刻意宽松——本地自用场景强制复杂密码只会逼用户写在便签上。
    只挡住明显危险的：太短、纯数字、常见弱口令。
    """
    if len(password) < 8:
        return "密码至少 8 位"
    if password.isdigit():
        return "密码不能全是数字"
    if password.isalpha():
        return "密码不能全是字母，请至少加入数字或符号"
    weak = {"12345678", "password", "qwerty123", "11111111", "abc12345",
            "admin123", "88888888", "00000000", "password1", "passw0rd"}
    if password.lower() in weak:
        return "这个密码太常见了，换一个"
    return None


# --------------------------------------------------------------------------
# 用户
# --------------------------------------------------------------------------
def _row_to_user(row) -> dict[str, Any]:
    """转成可安全返回给前端的形态——密码相关字段一律剔除。"""
    d = dict(row)
    for f in ("password_hash", "password_salt", "rounds"):
        d.pop(f, None)
    return d


def user_count() -> int:
    init_auth()
    return int(get_conn().execute("SELECT COUNT(*) c FROM users").fetchone()["c"])


def create_user(username: str, password: str, display_name: str | None = None,
                role: str | None = None) -> dict[str, Any]:
    init_auth()
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise AuthError("用户名需为 3–32 位，只能包含字母、数字、下划线、连字符和点")
    problem = check_password_strength(password or "")
    if problem:
        raise AuthError(problem)

    exists = get_conn().execute(
        "SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
    if exists:
        raise AuthError("该用户名已被占用")

    # 第一个注册的人是 owner，之后默认也是 owner（本地多人自用场景，
    # 每个人都是自己数据的主人）。viewer 留给「只想看市场分析」的场景。
    role = role or "owner"
    h, salt, rounds = hash_password(password)
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, display_name, password_hash, password_salt, "
            "rounds, role, created_at) VALUES (?,?,?,?,?,?,?)",
            (username, display_name or username, h, salt, rounds, role, _iso(_now())),
        )
        uid = int(cur.lastrowid)
    return get_user(uid)  # type: ignore[return-value]


def get_user(user_id: int) -> dict[str, Any] | None:
    init_auth()
    row = get_conn().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def get_user_by_name(username: str) -> dict[str, Any] | None:
    init_auth()
    row = get_conn().execute(
        "SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
    return _row_to_user(row) if row else None


def list_users() -> list[dict[str, Any]]:
    init_auth()
    rows = get_conn().execute("SELECT * FROM users ORDER BY id").fetchall()
    return [_row_to_user(r) for r in rows]


def change_password(user_id: int, old_password: str, new_password: str) -> None:
    init_auth()
    row = get_conn().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise AuthError("用户不存在")
    if not verify_password(old_password, row["password_hash"], row["password_salt"],
                           row["rounds"]):
        raise AuthError("原密码不正确")
    problem = check_password_strength(new_password)
    if problem:
        raise AuthError(problem)
    h, salt, rounds = hash_password(new_password)
    with transaction() as conn:
        conn.execute(
            "UPDATE users SET password_hash=?, password_salt=?, rounds=? WHERE id=?",
            (h, salt, rounds, user_id))
        # 改密后踢掉所有旧会话——这是改密码的意义所在
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def delete_user(user_id: int) -> bool:
    """删除账号及其全部个人数据。不可撤销。"""
    from .profile_db import USER_SCOPED_TABLES

    init_auth()
    with transaction() as conn:
        for t in USER_SCOPED_TABLES:
            try:
                conn.execute(f"DELETE FROM {t} WHERE user_id = ?", (user_id,))
            except Exception:  # noqa: BLE001 - 表可能还没建
                pass
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM user_profiles WHERE user_id=?", (user_id,))
        cur = conn.execute("DELETE FROM users WHERE id=?", (user_id,))
        return cur.rowcount > 0


# --------------------------------------------------------------------------
# 会话
# --------------------------------------------------------------------------
def login(username: str, password: str, user_agent: str | None = None) -> dict[str, Any]:
    init_auth()
    row = get_conn().execute(
        "SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()

    # 用户名不存在时也要走一次哈希计算，否则响应时间差会暴露账号是否存在
    if not row:
        hash_password(password or "", secrets.token_hex(16))
        raise AuthError("用户名或密码不正确")
    if not verify_password(password or "", row["password_hash"], row["password_salt"],
                           row["rounds"]):
        raise AuthError("用户名或密码不正确")

    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = _now()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at, user_agent) "
            "VALUES (?,?,?,?,?)",
            (token, row["id"], _iso(now), _iso(now + timedelta(days=SESSION_DAYS)),
             (user_agent or "")[:200]),
        )
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (_iso(now), row["id"]))
    return {"token": token, "user": _row_to_user(row),
            "expires_at": _iso(now + timedelta(days=SESSION_DAYS))}


def resolve_token(token: str | None) -> dict[str, Any] | None:
    """token → 用户。过期会话顺手清掉。"""
    if not token:
        return None
    init_auth()
    row = get_conn().execute(
        "SELECT s.expires_at, u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ?", (token,)).fetchone()
    if not row:
        return None
    try:
        if datetime.fromisoformat(row["expires_at"]) < _now():
            logout(token)
            return None
    except (ValueError, TypeError):
        return None
    return _row_to_user(row)


def logout(token: str) -> bool:
    init_auth()
    with transaction() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        return cur.rowcount > 0


def logout_all(user_id: int) -> int:
    init_auth()
    with transaction() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return cur.rowcount


def purge_expired_sessions() -> int:
    init_auth()
    with transaction() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_iso(_now()),))
        return cur.rowcount


# --------------------------------------------------------------------------
# 每用户画像
# --------------------------------------------------------------------------
def get_profile(user_id: int) -> dict[str, Any] | None:
    import json

    init_auth()
    row = get_conn().execute(
        "SELECT profile_json FROM user_profiles WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["profile_json"])
    except (ValueError, TypeError):
        return None


def save_profile(user_id: int, profile: dict[str, Any]) -> dict[str, Any]:
    import json

    init_auth()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO user_profiles (user_id, profile_json, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET profile_json=excluded.profile_json, "
            "updated_at=excluded.updated_at",
            (user_id, json.dumps(profile, ensure_ascii=False), _iso(_now())),
        )
    return profile


def ensure_profile(user_id: int) -> dict[str, Any]:
    """取用户画像；没有就用模板初始化一份。

    新用户拿到的是 profile.example.yaml 的脱敏模板，而不是别人的画像——
    多用户系统里最不能出的错就是把 A 的个人信息给 B 看见。
    """
    existing = get_profile(user_id)
    if existing:
        return existing

    import yaml

    from .config import CONFIG_DIR

    template_path = CONFIG_DIR / "profile.example.yaml"
    template: dict[str, Any] = {}
    if template_path.exists():
        with open(template_path, "r", encoding="utf-8") as f:
            template = yaml.safe_load(f) or {}

    # 清掉模板里的示例个人信息，只保留规则骨架
    cand = template.get("candidate") or {}
    for key in ("education", "highlights", "skills"):
        cand.pop(key, None)
    cand["education"] = []
    template["candidate"] = cand
    template["meta"] = {"owner": "", "version": 1}
    return save_profile(user_id, template)
