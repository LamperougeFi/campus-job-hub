"""补齐项目提案与开场语自测。

这套功能最危险的地方不是生成质量差，而是**把「计划要做」当成「已经做过」**
写进简历——那在面试里是当场翻车级别的事故。所以下面的断言里，
「提案不进项目库 / 转正时不替你编数字」这几条比生成效果重要得多。

    python -m tests.test_proposals
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="cjh_prop_")
os.environ["CJH_DB_PATH"] = os.path.join(_TMP, "prop_test.db")

from backend import auth                                     # noqa: E402
from backend import profile_db as pdb                        # noqa: E402
from backend.db import init_db                               # noqa: E402
from backend.generation import proposals as pr               # noqa: E402
from backend.generation.fact_check import verify             # noqa: E402
from backend.generation.writing import generate_greeting     # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}"
          f"{(' — ' + str(hint)) if not cond and hint else ''}")


init_db()
pdb.init_profile_db()
pr.init_proposals()
UID = auth.create_user("prop_tester", "Str0ng-Pass-9")["id"]

# 一份最小档案：会 Python 和产品设计，不会 Kubernetes 和 Flink
pdb.upsert_me(UID, {"name_zh": "测试用户", "city_target": "上海"})
pdb.insert_row("projects", UID, {
    "name": "已有项目", "skills": ["Python", "需求分析"],
    "metrics": {"覆盖机房": "12 个"}, "outcome": "上线并稳定运行",
})
pdb.insert_row("experience", UID, {"org": "某公司", "role": "产品经理",
                                   "skills": ["PRD撰写"]})

JOBS = [
    {"id": 1, "title": "后端开发工程师", "company": "A 公司",
     "description": "要求熟悉 Kubernetes、Docker、Flink，有 Python 经验。"},
    {"id": 2, "title": "后端开发工程师", "company": "B 公司",
     "description": "需要 Kubernetes 与 Docker 实战经验，了解 Flink 流处理。"},
    {"id": 3, "title": "后端开发工程师", "company": "C 公司",
     "description": "熟悉 Kubernetes，加分项：Flink。"},
]


# ==========================================================================
print("\n=== 缺口分析 ===")
have = pr.my_skills(UID)
check("我的技能取自项目库+经历", "Python" in have and "PRA撰写" not in have, sorted(have))

gaps = pr.analyze_gaps(UID, JOBS)
names = [g["skill"] for g in gaps]
check(f"识别出缺口（{names[:4]}）", bool(gaps))
check("已有技能不算缺口", "Python" not in names, names)
check("在多个岗位重复出现的排在前面",
      names and gaps[0]["jobs"] >= gaps[-1]["jobs"], [(g['skill'], g['jobs']) for g in gaps])
check("缺口带证据（出现在几个岗位、稀缺度）",
      all({"jobs", "ratio", "weight", "priority"} <= set(g) for g in gaps))

check("空岗位列表不崩溃", pr.analyze_gaps(UID, []) == [])
check("技能全都已有时缺口为空",
      pr.analyze_gaps(UID, [{"title": "x", "description": "要求 Python"}]) == [])


# ==========================================================================
print("\n=== 提案生成（离线） ===")
out = pr.generate_proposals(UID, JOBS[0], related_jobs=JOBS[1:], use_cache=False)
props = out["proposals"]
check(f"生成了 {len(props)} 个提案", len(props) >= 2)
check("工作量从轻到重", props[0]["effort"] == "半天", [p["effort"] for p in props])
check("每个提案都有可直接开工的 agent_prompt",
      all(len(p.get("agent_prompt") or "") > 60 for p in props),
      [len(p.get("agent_prompt") or "") for p in props])
check("agent_prompt 里没有占位符",
      not any("{" in (p.get("agent_prompt") or "") for p in props))
check("每个提案有里程碑与验收标准",
      all(p.get("milestones") and p.get("acceptance") for p in props))
check("提案标注了它补哪些缺口",
      all(p.get("gap_skills") for p in props))
check("effort 只在三档之内",
      all(p["effort"] in ("半天", "2-3 天", "1 周") for p in props),
      [p["effort"] for p in props])
check("resume_bullet 不编造数字",
      all("待补充" in (p.get("resume_bullet") or "")
          or not any(c.isdigit() for c in (p.get("resume_bullet") or ""))
          for p in props),
      [p.get("resume_bullet") for p in props])


# ==========================================================================
print("\n=== 提案不是事实 ===")
before = len(pdb.list_rows("projects", UID))
ids = pr.save_proposals(UID, 1, props)
check(f"提案入库 {len(ids)} 条", len(ids) == len(props))
check("提案**没有**进项目库（不会被写进简历）",
      len(pdb.list_rows("projects", UID)) == before,
      f"{before} → {len(pdb.list_rows('projects', UID))}")

idx = pdb.project_fact_index(UID)
check("提案里的内容不进事实索引",
      not any(p["name"] in str(idx) for p in props), )

# 提案里的项目名如果被 AI 当成既有经历写进简历，事实校验应当抓不到——
# 因为它压根不在事实索引里，说明隔离是有效的
r = verify(f"我做过{props[0]['name']}，效率提升 40%", idx)
check("拿提案冒充经历时，编造的数字仍会被抓出", not r["ok"], r.get("unverified"))


# ==========================================================================
print("\n=== 状态机 ===")
pid = ids[0]
p = pr.get_proposal(UID, pid)
check("初始状态是 proposed", p["status"] == "proposed", p["status"])
check("JSON 字段被正确解析成列表",
      isinstance(p["milestones"], list) and isinstance(p["gap_skills"], list))

pr.update_proposal(UID, pid, status="building")
check("可以标记开工", pr.get_proposal(UID, pid)["status"] == "building")
pr.update_proposal(UID, pid, repo_url="https://github.com/x/y")
check("可以填仓库地址",
      pr.get_proposal(UID, pid)["repo_url"] == "https://github.com/x/y")

try:
    pr.update_proposal(UID, pid, status="不存在的状态")
    ok = False
except ValueError:
    ok = True
check("非法状态被拒", ok)

check("排序把进行中的排前面",
      pr.list_proposals(UID)[0]["status"] == "building",
      [x["status"] for x in pr.list_proposals(UID)])
check("按状态过滤", len(pr.list_proposals(UID, "proposed")) == len(ids) - 1)


# ==========================================================================
print("\n=== 转入项目库 ===")
r = pr.promote_to_project(UID, pid, outcome="做完了，跑通了核心链路")
proj = r["project"]
check("转成了项目库条目", proj.get("id") and proj["name"] == p["name"])
check("**metrics 留空**：数字必须自己填，不能替用户编", proj["metrics"] == {}, proj["metrics"])
check("提示里说清了为什么留空", "metrics" in r["note"])
check("提案被标记为 done", pr.get_proposal(UID, pid)["status"] == "done")
check("记录了转出去的项目 id",
      pr.get_proposal(UID, pid)["promoted_project_id"] == proj["id"])

# 转正后填了真实数字，才能被简历引用
pdb.update_row("projects", UID, proj["id"], {"metrics": {"接口延迟": "从 800ms 降到 120ms"}})
idx2 = pdb.project_fact_index(UID)
check("填了真实 metrics 之后，这个数字才可被引用",
      verify("接口延迟从 800ms 降到 120ms", idx2)["ok"])

r2 = pr.promote_to_project(UID, ids[1], outcome="也做完了",
                           metrics={"处理量": "12 万/天"})
check("显式传入的 metrics 会被采纳",
      r2["project"]["metrics"] == {"处理量": "12 万/天"})

check("删除提案", pr.delete_proposal(UID, ids[1]) is True)
check("删掉的取不到", pr.get_proposal(UID, ids[1]) is None)


# ==========================================================================
print("\n=== 跨用户隔离 ===")
OTHER = auth.create_user("prop_other", "Str0ng-Pass-9")["id"]
check("别人看不到我的提案", pr.list_proposals(OTHER) == [])
check("别人按 id 也取不到", pr.get_proposal(OTHER, pid) is None)
check("别人改不了", pr.update_proposal(OTHER, pid, status="dropped") is None)
check("别人删不掉", pr.delete_proposal(OTHER, pid) is False)
try:
    pr.promote_to_project(OTHER, pid)
    ok = False
except ValueError:
    ok = True
check("别人转不走", ok)


# ==========================================================================
print("\n=== 开场语 ===")
job = {"id": 1, "title": "数据中心产品经理", "company": "某某软件",
       "description": "负责 DCIM 产品，要求需求分析能力。"}
g = generate_greeting(UID, job, use_cache=False)
msg = g["greeting"]["message"]
check(f"生成开场语（{len(msg)} 字）", bool(msg))
check("长度适合聊天框（不超过 200 字）", len(msg) <= 200, len(msg))
check("是单段，没有信件格式", "\n" not in msg.strip())
check("提到了公司或岗位", "某某软件" in msg or "数据中心产品经理" in msg)
check("给了备选写法", len(g["greeting"].get("variants") or []) >= 2)
check("给了「别提什么」的提示", bool(g["greeting"].get("avoid")))
check("开场语也过事实校验", "ok" in g["fact_check"])
check("离线生成的开场语通过事实校验（内容都来自档案）",
      g["fact_check"]["ok"], g["fact_check"].get("unverified"))
check("避免「还在招吗」这类无信息开场",
      any("还在招" in a for a in g["greeting"]["avoid"]))


print("\n" + "=" * 60)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  -", f)
    sys.exit(1)
print("补齐项目提案与开场语：全部通过")
