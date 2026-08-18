"""多用户与鉴权自测。

这一组测试的核心命题只有一句：**A 用不了 B 的任何东西。**
所以除了「功能能跑通」，每个资源都要正面验证一次跨用户访问确实被挡住。

跑法与其它测试一致，零额外依赖：

    python -m tests.test_auth
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 必须在 import backend 之前指定库路径：config 是模块级读取的。
# 用独立临时库，免得把真实数据搅乱。
_TMP = tempfile.mkdtemp(prefix="cjh_auth_")
os.environ["CJH_DB_PATH"] = os.path.join(_TMP, "auth_test.db")

from fastapi.testclient import TestClient          # noqa: E402

from backend import auth                           # noqa: E402
from backend import profile_db as pdb              # noqa: E402
from backend.db import get_conn, init_db           # noqa: E402
from backend.main import app                       # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}"
          f"{(' — ' + str(hint)) if not cond and hint else ''}")


PW = "Str0ng-Pass-9"

init_db()
pdb.init_profile_db()
client = TestClient(app)


def _register(name: str) -> dict:
    r = client.post("/api/auth/register", json={"username": name, "password": PW})
    assert r.status_code == 200, f"注册 {name} 失败：{r.text}"
    body = r.json()
    body["h"] = {"Authorization": f"Bearer {body['token']}"}
    # 注册/登录会下发 Cookie，TestClient 会一直带着它。
    # 后面要验证「匿名请求被拒」，必须清掉，否则测的是登录态。
    client.cookies.clear()
    return body


print("\n=== 密码哈希 ===")
h1, s1, rounds = auth.hash_password(PW)
h2, s2, _ = auth.hash_password(PW)
check("同一密码两次哈希不同（加了盐）", h1 != h2 and s1 != s2)
check("正确密码校验通过", auth.verify_password(PW, h1, s1, rounds))
check("错误密码校验失败", not auth.verify_password("wrong", h1, s1, rounds))
check("PBKDF2 轮数不低于 20 万", rounds >= 200_000, rounds)
check("弱密码被拒", all(auth.check_password_strength(b) is not None
                        for b in ("", "123", "abcdefgh", "12345678")))
check("强密码通过", auth.check_password_strength(PW) is None)

print("\n=== 注册与角色 ===")
alice = _register("alice")
bob = _register("bob")
check("首个账号是 admin", alice["user"]["role"] == "admin", alice["user"]["role"])
check("首个账号被标记 is_first_user", alice["is_first_user"] is True)
check("注册接口会把无主数据交给首个账号（adopted_rows 有值即走通了这条路）",
      isinstance(alice.get("adopted_rows"), int))
check("第二个账号是 owner", bob["user"]["role"] == "owner", bob["user"]["role"])
check("第二个账号不再接管存量数据", bob["adopted_rows"] == 0)
check("重名注册被拒",
      client.post("/api/auth/register",
                  json={"username": "alice", "password": PW}).status_code == 400)
check("用户名不合法被拒",
      client.post("/api/auth/register",
                  json={"username": "a b!", "password": PW}).status_code == 400)
check("返回体不含密码哈希",
      "password_hash" not in client.get("/api/auth/state", headers=alice["h"]).text)

print("\n=== 鉴权闸门 ===")
GUARDED = [
    ("get", "/api/me"), ("get", "/api/db/projects"), ("get", "/api/facts"),
    ("get", "/api/resumes"), ("get", "/api/radar/profile"),
    ("get", "/api/generate/status"), ("get", "/api/radar"),
    ("get", "/api/export/status"), ("get", "/api/radar/profile/full"),
    # 这几个不涉及个人数据，但同样不能对匿名开放：
    # /sources 暴露 Cookie 就绪状态，/crawl/runs 暴露你搜过什么，
    # DELETE /jobs 能一次清空整个岗位库。
    ("get", "/api/sources"), ("get", "/api/crawl/runs"),
]

# 写操作单独列，匿名调用必须被挡在业务逻辑之前
GUARDED_WRITES = [
    ("post", "/api/match", {"resume_text": "测试简历"}),
    ("post", "/api/resume/parse", {"resume_text": "测试简历"}),
    ("post", "/api/crawl", {"source": "selftest", "keyword": "x"}),
    ("post", "/api/export", {"kind": "resume", "format": "md", "markdown": "x"}),
]
client.cookies.clear()
for method, path in GUARDED:
    code = getattr(client, method)(path).status_code
    check(f"匿名访问 {path} 被拒", code == 401, f"实际 {code}")
for method, path, body in GUARDED_WRITES:
    code = getattr(client, method)(path, json=body).status_code
    check(f"匿名 {method.upper()} {path} 被拒", code == 401, f"实际 {code}")
check("匿名不能清空岗位库",
      client.delete("/api/jobs?source=__all__").status_code == 401)

for method, path in GUARDED:
    code = getattr(client, method)(path, headers=alice["h"]).status_code
    check(f"登录后 {path} 可访问", code == 200, f"实际 {code}")
check("伪造 token 被拒",
      client.get("/api/me", headers={"Authorization": "Bearer fake"}).status_code == 401)
check("公共接口不需要登录", client.get("/api/jobs").status_code == 200)

print("\n=== 数据隔离 ===")
r = client.post("/api/db/projects", headers=alice["h"],
                json={"name": "Alice 的项目", "skills": ["Python"],
                      "metrics": {"覆盖机房": "37 个"}})
pid = r.json()["id"]
bob_items = client.get("/api/db/projects", headers=bob["h"]).json()["items"]
check("bob 的列表看不到 alice 的项目",
      all(p["name"] != "Alice 的项目" for p in bob_items))
check("bob 猜 id 读不到",
      client.get(f"/api/db/projects/{pid}", headers=bob["h"]).status_code == 404)
check("bob 改不了",
      client.put(f"/api/db/projects/{pid}", headers=bob["h"],
                 json={"name": "篡改"}).status_code == 404)
check("bob 删不掉",
      client.delete(f"/api/db/projects/{pid}", headers=bob["h"]).status_code == 404)
own = client.get(f"/api/db/projects/{pid}", headers=alice["h"]).json()
check("alice 本人读得到且内容未被改动", own.get("name") == "Alice 的项目")

r = client.post("/api/db/projects", headers=alice["h"],
                json={"name": "越权尝试", "user_id": bob["user"]["id"]})
check("请求体里的 user_id 被忽略（归属只认 token）",
      r.json()["user_id"] == alice["user"]["id"], r.json().get("user_id"))

client.post("/api/me", headers=alice["h"], json={"name_zh": "爱丽丝", "city_target": "上海"})
client.post("/api/me", headers=bob["h"], json={"name_zh": "鲍勃", "city_target": "北京"})
check("个人档案互不串号",
      client.get("/api/me", headers=alice["h"]).json()["me"]["name_zh"] == "爱丽丝"
      and client.get("/api/me", headers=bob["h"]).json()["me"]["name_zh"] == "鲍勃")

facts_b = client.get("/api/facts", headers=bob["h"]).json()
check("事实索引不串号（AI 不会引用到别人的数字）", "37 个" not in str(facts_b))

# 简历原文里有姓名电话邮箱，和项目库一个待遇
client.post("/api/match", headers=alice["h"],
            json={"resume_text": "熊某某 13800000000 精通 DCIM", "save_as": "隔离验证"})
rows = get_conn().execute("SELECT user_id, raw_text FROM resumes").fetchall()
check("简历原文按用户归属（resumes 表也隔离）",
      all(r["user_id"] == alice["user"]["id"] for r in rows if "13800000000" in r["raw_text"]),
      [(r["user_id"], r["raw_text"][:12]) for r in rows])

a_app = client.post("/api/db/applications", headers=alice["h"],
                    json={"job_id": 999001, "status": "planned"})
b_app = client.post("/api/db/applications", headers=bob["h"],
                    json={"job_id": 999001, "status": "planned"})
check("两个人可以投同一个岗位（UNIQUE 带上了 user_id）",
      a_app.status_code == 200 and b_app.status_code == 200,
      f"{a_app.status_code}/{b_app.status_code}")

r = client.post("/api/export", headers=alice["h"],
                json={"kind": "resume", "format": "md", "markdown": "# Alice 的简历"})
rid = client.get("/api/resumes", headers=alice["h"]).json()["items"]
check("匿名不能导出",
      client.post("/api/export",
                  json={"kind": "resume", "format": "md", "markdown": "x"}).status_code == 401)
check("登录后可以导出", r.status_code == 200, r.text[:80])

auth.save_profile(alice["user"]["id"],
                  {"candidate": {"graduation_date": "2025-07"},
                   "hard_filters": {"cities_allowed": ["上海"]}})
auth.save_profile(bob["user"]["id"],
                  {"candidate": {"graduation_date": "2024-06"},
                   "hard_filters": {"cities_allowed": ["深圳"]}})
pa = client.get("/api/radar/profile", headers=alice["h"]).json()["profile"]
pb = client.get("/api/radar/profile", headers=bob["h"]).json()["profile"]
check("求职画像按用户区分（打分才有意义）",
      pa["cities_allowed"] == ["上海"] and pb["cities_allowed"] == ["深圳"],
      f"{pa['cities_allowed']} / {pb['cities_allowed']}")

print("\n=== 会话生命周期 ===")


def _login(name: str, pw: str) -> tuple[int, dict]:
    """登录并返回 (状态码, Bearer 头)，顺手清掉 Cookie。

    清 Cookie 是为了让后续断言测的确实是 Bearer 那条路径，
    而不是 TestClient 悄悄带上的会话 Cookie。
    """
    r = client.post("/api/auth/login", json={"username": name, "password": pw})
    client.cookies.clear()
    if r.status_code != 200:
        return r.status_code, {}
    return 200, {"Authorization": f"Bearer {r.json()['token']}"}


# Cookie 路径也要验一次：浏览器走的是它，不是 Bearer
r = client.post("/api/auth/login", json={"username": "bob", "password": PW})
check("登录下发了 HttpOnly 会话 Cookie",
      "cjh_session" in client.cookies, dict(client.cookies))
check("凭 Cookie 即可访问个人接口", client.get("/api/me").status_code == 200)
client.cookies.clear()
check("清掉 Cookie 后就访问不了", client.get("/api/me").status_code == 401)

_, h = _login("bob", PW)
check("登录后可访问", client.get("/api/me", headers=h).status_code == 200)
check("登出成功", client.post("/api/auth/logout", headers=h).status_code == 200)
check("登出后 token 失效", client.get("/api/me", headers=h).status_code == 401)

from datetime import datetime, timedelta, timezone   # noqa: E402

_, h_exp = _login("bob", PW)
token = h_exp["Authorization"].split()[1]
past = (datetime.now(timezone.utc) - timedelta(days=1)).astimezone().isoformat()
with get_conn() as conn:
    conn.execute("UPDATE sessions SET expires_at=? WHERE token=?", (past, token))
check("过期会话被拒", auth.resolve_token(token) is None)

_, h = _login("bob", PW)
new_pw = "An0ther-Pass-7"
check("改密成功",
      client.post("/api/auth/password", headers=h,
                  json={"old_password": PW, "new_password": new_pw}).status_code == 200)
client.cookies.clear()
check("改密后旧会话全部失效", client.get("/api/me", headers=h).status_code == 401)
check("新密码能登录", _login("bob", new_pw)[0] == 200)
check("旧密码登不上", _login("bob", PW)[0] in (401, 429))

print("\n=== 限流与账号删除 ===")
auth.create_user("dave", PW)
codes = [client.post("/api/auth/login",
                     json={"username": "dave", "password": f"bad-{i}"}).status_code
         for i in range(7)]
check("连续失败触发限流", 429 in codes, codes)

carol = auth.create_user("carol", PW)
pdb.insert_row("projects", carol["id"], {"name": "Carol 的项目"})
from backend.nlp.resume import save_resume   # noqa: E402

save_resume(carol["id"], "Carol 简历", "Carol 的简历原文", {})
removed = pdb.purge_user_data(carol["id"])
check("删账号会清空其个人数据", removed.get("projects", 0) >= 1, removed)
check("注销也会清掉简历原文（PII 不能留在库里）",
      removed.get("resumes", 0) >= 1, removed)
check("清空后确实为空", pdb.list_rows("projects", carol["id"]) == [])
check("账号本身被删除",
      auth.delete_user(carol["id"]) is True and auth.get_user(carol["id"]) is None)

print("\n=== 存量数据迁移 ===")
_MIG = os.path.join(_TMP, "legacy.db")
import sqlite3   # noqa: E402

lg = sqlite3.connect(_MIG)
lg.executescript("""
CREATE TABLE me (id INTEGER PRIMARY KEY CHECK (id = 1), name_zh TEXT, updated_at TEXT);
INSERT INTO me (id, name_zh) VALUES (1, '老用户');
CREATE TABLE projects (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                       weight REAL DEFAULT 1.0, confidential INTEGER DEFAULT 0);
INSERT INTO projects (name) VALUES ('升级前录的项目');
CREATE TABLE applications (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL,
                           status TEXT, UNIQUE (job_id));
INSERT INTO applications (job_id, status) VALUES (77, 'applied');
""")
lg.commit()
lg.close()

# 用子进程跑迁移：库路径在 import 时就固化了，同进程改不掉
import subprocess   # noqa: E402

script = (
    "from backend import profile_db as p, auth;"
    "p.init_profile_db();"
    "u=auth.create_user('legacy_owner','Str0ng-Pass-9');"
    # 归属必须显式指定：不传 owner_id 时迁移只改结构、不动归属
    "r=p.migrate_to_multiuser(owner_id=u['id']);"
    "print('ROWS', len(p.list_rows('projects', u['id'])), "
    "(p.get_me(u['id']) or {}).get('name_zh'), "
    "len(p.list_rows('applications', u['id'])))"
)
env = {**os.environ, "CJH_DB_PATH": _MIG, "PYTHONIOENCODING": "utf-8"}
out = subprocess.run([sys.executable, "-c", script], capture_output=True,
                     text=True, encoding="utf-8", env=env,
                     cwd=str(Path(__file__).resolve().parent.parent))
line = [x for x in (out.stdout or "").splitlines() if x.startswith("ROWS")]
check("存量库能完成迁移", bool(line), (out.stdout or "") + (out.stderr or ""))
if line:
    _, n_proj, name, n_app = line[0].split()
    check("存量项目归属到首个账号", n_proj == "1", n_proj)
    check("存量档案迁移后仍在", name == "老用户", name)
    check("存量投递记录未丢失", n_app == "1", n_app)

print("\n" + "=" * 60)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  -", f)
    sys.exit(1)
print("多用户与鉴权：全部通过")
