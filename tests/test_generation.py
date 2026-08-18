"""生成层与个人数据库自测。

**不调用真实 API**：全部走离线降级路径，所以不花钱、不依赖网络、不需要 Key。
API 路径本身由 client.generate() 的分支逻辑覆盖——真实调用留给手动验证。

`python -m tests.test_generation`
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.db import get_conn, init_db                       # noqa: E402
from backend.generation.client import (                        # noqa: E402
    LLMClient, estimate_cost, input_hash, spend_today, usage_summary,
)
from backend.generation.fact_check import verify, verify_resume  # noqa: E402
from backend.generation.selector import coarse_filter, select_projects  # noqa: E402
from backend.matching.scorer import reload_profile             # noqa: E402
from backend import auth                                        # noqa: E402
import backend.profile_db as pdb                                # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}{(' — ' + str(hint)) if not cond and hint else ''}")


init_db()
pdb.init_profile_db()
reload_profile()

# 测试跑在一个专用账号下，绝不碰真人的数据。
# （早期版本直接 DELETE FROM me，跑一次自测就把用户档案抹了。）
_TEST_USER = "__selftest__"
_u = auth.get_user_by_name(_TEST_USER) or auth.create_user(
    _TEST_USER, "S3lftest-Only", display_name="自测账号")
UID = int(_u["id"])

conn = get_conn()
for t in ("experience", "education", "projects", "generations", "llm_calls",
          "resume_versions", "me"):
    conn.execute(f"DELETE FROM {t} WHERE user_id = ?", (UID,))
conn.commit()

# --------------------------------------------------------------------------
print("\n[个人数据库]")
imported = pdb.import_from_profile_yaml(UID)
check(f"从 profile.yaml 导入：教育 {imported['education']} / 经历 {imported['experience']}",
      imported["education"] >= 2 and imported["experience"] >= 4)

n = pdb.seed_project_skeletons(UID)
check(f"生成 {n} 个项目骨架", n >= 4)
check("骨架标注了「待补全」而不是编造内容",
      all("待补全" in (p["name"] or "") for p in pdb.list_rows("projects", UID)))
check("骨架的 metrics 为空（没有真实数字就不填）",
      all(not p["metrics"] for p in pdb.list_rows("projects", UID)))

me = pdb.get_me(UID)
check(f"个人档案：{me.get('name_zh')}", me and me.get("name_zh"))
check("识别为境外毕业生", bool(me.get("overseas_graduate")))
check("中留服认证状态已记录", bool(me.get("credential_ready")))

print("\n[CRUD]")
p = pdb.insert_row("projects", UID, {
    "name": "测试项目", "role": "产品经理", "skills": ["DCIM", "数据中心"],
    "metrics": {"覆盖机房": "12个", "效率提升": "35%"},
    "outcome": "上线后覆盖 12个 机房，效率提升 35%",
})
check(f"新建项目 #{p['id']}", p.get("id") and p["name"] == "测试项目")
check("JSON 字段正确往返", p["skills"] == ["DCIM", "数据中心"])
check("metrics 正确往返", p["metrics"]["覆盖机房"] == "12个")

# 回归：insert_row 曾把未提供的字段显式写成 NULL，覆盖表的 DEFAULT 0，
# 导致 `WHERE confidential = 0` 一条也查不到（SQL 里 NULL = 0 不成立）
check("未提供的字段走表默认值而非 NULL",
      len(pdb.usable_projects(UID)) == len(pdb.list_rows("projects", UID)))

pdb.update_row("projects", UID, p["id"], {"weight": 2.5})
check("更新生效", pdb.get_row("projects", UID, p["id"])["weight"] == 2.5)

idx = pdb.project_fact_index(UID)
check(f"事实索引含 metrics 数字 {idx['numbers']}",
      "12个" in idx["numbers"] and "35%" in idx["numbers"])
check("事实索引含专有名词", "DCIM" in idx["terms"])

pdb.update_row("projects", UID, p["id"], {"confidential": 1})
check("涉密项目被排除出可用池",
      p["id"] not in [x["id"] for x in pdb.usable_projects(UID)])
pdb.update_row("projects", UID, p["id"], {"confidential": 0})

# --------------------------------------------------------------------------
print("\n[事实校验 — 生成层最重要的一道闸]")
idx = pdb.project_fact_index(UID)

r = verify("上线后覆盖 12个 机房，效率提升 35%", idx)
check("引用 metrics 中的数字 → 通过", r["ok"], r.get("unverified"))

r = verify("推动转化率提升 47%，节省成本 200万", idx)
check(f"编造的数字被抓出（{[u['value'] for u in r['unverified']]}）", not r["ok"])
check("给出可执行的处理建议", "metrics" in r["message"])

r = verify("2025 年 7 月毕业，参与 3 个项目", idx)
check("年份与小整数不误报", r["ok"], r.get("unverified"))

r = verify("覆盖 12个 机房", idx)
check("跨单位比对（12个 vs 12）", r["ok"])

r = verify("客单价提升 18%", idx, allowed_extra="JD 要求候选人有提升 18% 转化的经验")
check("JD 原文里出现过的数字不算编造", r["ok"], r.get("unverified"))

fake = {
    "summary": "负责产品设计",
    "highlights": ["带领团队完成 5 个项目"],
    "projects": [{"name": "X", "bullets": ["用户量增长 300%"]}],
}
rr = verify_resume(fake, idx)
check(f"整份简历校验定位到区块（{[u['section'] for u in rr['unverified']]}）",
      not rr["ok"] and any("项目" in u["section"] for u in rr["unverified"]))

# --------------------------------------------------------------------------
print("\n[成本核算]")
c = estimate_cost("claude-opus-5", 10000, 2000)
check(f"Opus 5：1万输入+2千输出 = ${c:.4f}", abs(c - (10000 * 5 + 2000 * 25) / 1e6) < 1e-9)

# 缓存只作用于**输入**部分，输出 token 照常计价——拿总成本比会得出错误结论
in_full = estimate_cost("claude-opus-5", 10000, 0)
in_cached = estimate_cost("claude-opus-5", 0, 0, cache_read=10000)
check(f"缓存读取按 0.1 倍计价（${in_full:.4f} → ${in_cached:.4f}）",
      abs(in_cached - in_full * 0.10) < 1e-9)
c_write = estimate_cost("claude-opus-5", 0, 0, cache_write=10000)
check("缓存写入按 1.25 倍计价",
      abs(c_write - 10000 * 5 * 1.25 / 1e6) < 1e-9)
check("写一次读一次仍比两次全价便宜", (c_write + in_cached) < in_full * 2)
check("Haiku 比 Opus 便宜",
      estimate_cost("claude-haiku-4-5", 10000, 2000) < c)

h1 = input_hash("a", "b")
check("同样输入 → 同样指纹", h1 == input_hash("a", "b"))
check("不同输入 → 不同指纹", h1 != input_hash("a", "c"))

# --------------------------------------------------------------------------
print("\n[LLM 客户端 — 离线降级]")
client = LLMClient()
st = client.status(UID)
check(f"模式识别正确（{st['mode']}）", st["mode"] in ("api", "offline"))
if not st["available"]:
    check("离线时给出可执行的启用说明",
          st["hint"] and ".env" in st["hint"] and "ANTHROPIC_API_KEY" in st["hint"])

# --------------------------------------------------------------------------
print("\n[项目选材 — 两段式]")
from backend.matching.radar import scan                        # noqa: E402
from backend.query import JobFilter                            # noqa: E402

jobs = scan(JobFilter(sources=["selftest_target"]), limit=3)["items"]
check("有可用的目标岗位", len(jobs) > 0)
job = jobs[0]

cands = coarse_filter(UID, job)
check(f"粗筛返回 {len(cands)} 个候选", len(cands) > 0)
check("按相关度降序",
      [c["_match"]["score"] for c in cands] == sorted(
          [c["_match"]["score"] for c in cands], reverse=True))
top = cands[0]
check(f"最相关项目有技能重合（{top['_match']['overlap']}）",
      top["_match"]["score"] > 0)

picked, sel = select_projects(UID, job, want=4)
check(f"选出 {len(picked)} 个项目", len(picked) > 0)
check("离线选材不硬凑零重合的项目",
      all(p["_match"]["score"] > 0 for p in picked) or len(picked) == 1)
check("每个选中项目带理由", all(p.get("_pick", {}).get("reason") for p in picked))

# --------------------------------------------------------------------------
print("\n[简历生成 — 全链路]")
from backend.generation.resume import generate_resume, save_resume_version  # noqa: E402

out = generate_resume(UID, job, score=job, use_cache=False)
check("产出简历结构", bool(out["resume"].get("headline")))
check("产出 Markdown", len(out["markdown"]) > 200)
check("Markdown 含教育背景", "教育背景" in out["markdown"])
check("Markdown 含技能", "专业技能" in out["markdown"])
check("记录了选用的项目", len(out["used_projects"]) > 0)
check("附带事实校验结果", "ok" in out["fact_check"])
check("事实校验通过（离线内容全部来自项目库）", out["fact_check"]["ok"],
      out["fact_check"].get("unverified"))
check("标注了生成方式", out["generation"]["offline"] is True)

rid = save_resume_version(UID, job["id"], out, title="测试版本")
check(f"简历版本入库 #{rid}", rid > 0)

out2 = generate_resume(UID, job, score=job, use_cache=True)
check("二次生成命中缓存", out2["generation"]["cached"] is True)
check("缓存命中不计费", out2["generation"]["cost"] == 0)

print("\n[求职信 / 面试题 / JD分析]")
from backend.generation.writing import (                       # noqa: E402
    analyze_jd, generate_cover_letter, generate_interview_prep,
)

cl = generate_cover_letter(UID, job, score=job, use_cache=False)
check("求职信有称呼与正文",
      cl["letter"].get("salutation") and cl["letter"].get("body"))
check("求职信通过事实校验", cl["fact_check"]["ok"], cl["fact_check"].get("unverified"))

iv = generate_interview_prep(UID, job, use_cache=False)
qs = iv["prep"]["questions"]
check(f"生成 {len(qs)} 道面试题", len(qs) >= 4)
cats = {q["category"] for q in qs}
check(f"覆盖多类问题（{cats}）", len(cats) >= 2)
check("每题有考察意图与回答要点",
      all(q.get("why_asked") and q.get("answer_outline") for q in qs))
check("给出反问问题", len(iv["prep"]["questions_to_ask"]) >= 3)

an = analyze_jd(UID, job, score=job, use_cache=False)
check("JD 分析给出结论", "worth_applying" in an["analysis"])
check("高分岗位判定为值得投", an["analysis"]["worth_applying"] is True)

# --------------------------------------------------------------------------
print("\n[调用流水与预算]")
u = usage_summary(UID)
check(f"记录了 {u['calls']} 次调用", u["calls"] > 0)
check("离线调用成本为 0", u["cost_usd"] == 0)
check("统计了缓存命中率", "cache_hit_rate" in u)
check("按用途分组", len(u["by_purpose"]) >= 3)
check("今日花费可查", spend_today(UID) >= 0)

# --------------------------------------------------------------------------
print("\n[URL 入库 — 解析器]")
from backend.crawler.inbox import normalize_url, parse_job_page, source_trust  # noqa: E402

check("去掉 utm 跟踪参数",
      normalize_url("https://x.com/job?id=1&utm_source=wx&spm=a1") == "https://x.com/job?id=1")
check("去掉锚点", "#" not in normalize_url("https://x.com/job#detail"))
check("补全协议", normalize_url("x.com/job").startswith("https://"))
check("企业官网评为高可信", source_trust("https://careers.example.com/job/1") == "high")
check("聚合站评为中等", source_trust("https://we.51job.com/job/1") == "medium")

HTML = """<html><head><title>数据中心产品经理-某某科技-招聘</title>
<meta property="og:title" content="数据中心产品经理">
<meta property="og:site_name" content="某某科技"></head>
<body><script>var x=1;</script><nav>导航</nav>
<div class="jd"><h1>数据中心产品经理</h1>
<p>负责 DCIM 动环监控产品的规划与设计，参与需求调研、PRD 撰写与原型设计。
要求本科及以上学历，熟悉数据中心基础设施业务，具备 B端产品 设计经验。
本次招聘面向 2027 届毕业生，接受择业期内的往届毕业生。</p></div></body></html>"""
parsed = parse_job_page(HTML, "https://careers.example.com/job/1")
check(f"解析出标题「{parsed['title']}」", parsed["title"] == "数据中心产品经理")
check(f"解析出公司「{parsed['company']}」", parsed["company"] == "某某科技")
check("解析出正文", "DCIM" in (parsed["description"] or ""))
check("剔除了 script 内容", "var x" not in (parsed["description"] or ""))

from backend.nlp.normalize import normalize_job                # noqa: E402

rec = normalize_job({**parsed, "source_job_id": "t1"}, "inbox")
check("入库记录能识别择业期相关标签", rec["is_campus"] == 1)
check("入库记录抽出技能", rec["skill_count"] > 0)

print("\n" + "=" * 62)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  ✗ " + f)
    sys.exit(1)
print("全部通过")
