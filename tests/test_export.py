"""简历/求职信导出自测。

导出这件事最容易出的不是"生成失败"，而是**生成了一个打不开或名字乱码的文件**。
所以这里重点验证三件事：
  1. Word 里的内容确实按结构分了区块，而不是一坨文本；
  2. 中文文件名在 HTTP header 里能活着到浏览器（header 只能是 latin-1）；
  3. 没装 python-docx 时给出可执行的提示，而不是 500。

    python -m tests.test_export
"""
from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.generation import export as ex   # noqa: E402

_failures: list[str] = []


def check(label: str, cond, hint=""):
    if not cond:
        _failures.append(f"{label} {hint}")
    print(f"  {'OK  ' if cond else 'FAIL'} {label}"
          f"{(' — ' + str(hint)) if not cond and hint else ''}")


RESUME = {
    "headline": "AI产品经理 · DCIM/数据中心方向",
    "summary": "面向数据中心产品岗，具备 DCIM 与动环监控的产品设计经验。",
    "highlights": ["主导 DCIM 产品从 0 到 1", "熟悉 PUE 优化路径"],
    "experiences": [
        {"org": "某某科技", "role": "AI产品经理", "period": "2026-01 ~ 至今",
         "bullets": ["负责 DCIM 产品规划", "推动三个模块上线"]},
    ],
    "projects": [
        {"name": "机房能效看板", "role": "产品经理", "period": "2025",
         "bullets": ["上线后覆盖 12 个机房"]},
    ],
    "skills": ["DCIM", "动环监控", "PRD撰写"],
    "tailoring_notes": ["按 JD 把 DCIM 相关经历提前"],
}

ME = {"name_zh": "张明", "phone": "13800000000",
      "email": "test@example.com", "city_target": "上海"}

EDUCATION = [{"school": "示例大学", "degree": "MSc", "major": "智能机器人",
              "start_date": "2023-09", "end_date": "2025-07", "gpa": "69/100"}]


# ==========================================================================
print("\n=== 依赖探测 ===")
has_docx = ex.available()
check(f"python-docx 可用性探测（当前 {has_docx}）", isinstance(has_docx, bool))
check("不可用时给出可执行的安装命令",
      "pip install python-docx" in ex.install_hint(), ex.install_hint())


# ==========================================================================
print("\n=== 文件名 ===")
# HTTP header 只能是 latin-1，这里复刻接口层的构造逻辑，确保它编得动
def disposition(filename: str) -> tuple[str, str]:
    stem, _, ext = filename.rpartition(".")
    if not stem:
        stem, ext = filename, "bin"
    stem = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._-]", "_", stem)).strip("._-")
    ascii_name = f"{stem or 'export'}.{re.sub(r'[^A-Za-z0-9]', '', ext) or 'bin'}"
    disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return ascii_name, disp


CASES = [
    "简历_上海宝信软件_数据中心产品经理.docx",
    "简历.docx",
    "Resume_ABC.docx",
    "求职信.md",
    "无扩展名",
]
for name in CASES:
    ascii_name, disp = disposition(name)
    try:
        disp.encode("latin-1")
        ok = True
    except UnicodeEncodeError as e:
        ok = False
        print("   ", e)
    check(f"「{name}」的 header 可编码", ok)
    check(f"「{name}」的 ASCII 兜底不是隐藏文件",
          not ascii_name.startswith("."), ascii_name)
    check(f"「{name}」的 ASCII 兜底带扩展名", "." in ascii_name, ascii_name)

fn = ex.safe_filename("简历", "上海宝信软件股份有限公司 数据中心产品经理（2027届/校招）")
check("safe_filename 去掉了路径非法字符", not re.search(r'[\\/:*?"<>|]', fn), fn)
check("safe_filename 保留可读性且不超长", fn.endswith(".docx") and len(fn) <= 70, fn)


# ==========================================================================
if not has_docx:
    print("\n（未安装 python-docx，跳过 Word 内容校验）")
else:
    print("\n=== Word 结构 ===")
    from docx import Document

    data = ex.resume_to_docx(RESUME, me=ME, education=EDUCATION,
                             job={"company": "示例软件", "title": "数据中心产品经理"})
    check("产出非空字节", isinstance(data, bytes) and len(data) > 10_000, len(data))
    check("是合法的 docx（zip 容器且含 document.xml）",
          zipfile.is_zipfile(io.BytesIO(data))
          and "word/document.xml" in zipfile.ZipFile(io.BytesIO(data)).namelist())

    doc = Document(io.BytesIO(data))
    texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    blob = "\n".join(texts)

    check("抬头是姓名", texts[0] == "张明", texts[:1])
    for section in ("个人简介", "核心亮点", "教育背景", "工作与实习经历",
                    "项目经历", "专业技能"):
        check(f"有「{section}」区块", section in texts, )
    check("联系方式在抬头区",
          any("13800000000" in t and "test@example.com" in t for t in texts[:5]))
    check("教育背景带上了学校与时间",
          any("示例大学" in t and "2025-07" in t for t in texts), )
    check("经历的时间用制表位排在同一行",
          any("某某科技" in t and "2026-01" in t for t in texts), )
    check("要点逐条成段而不是挤成一坨",
          "负责 DCIM 产品规划" in texts and "推动三个模块上线" in texts)
    check("技能合成一行", "DCIM、动环监控、PRD撰写" in blob)
    check("定制说明标注了投递前删除", "投递前请删除" in blob)
    check("目标岗位写进了定制说明", "示例软件" in blob)

    print("\n=== 边界输入 ===")
    for name, payload in (
        ("空简历", {}),
        ("只有抬头", {"headline": "产品经理"}),
        ("字段为 None", {"summary": None, "experiences": None, "skills": None}),
        ("经历没有要点", {"experiences": [{"org": "X", "role": "Y", "bullets": []}]}),
        ("要点里混了 None", {"highlights": ["有效的一条", None, ""]}),
    ):
        try:
            b = ex.resume_to_docx(payload, me={})
            ok = zipfile.is_zipfile(io.BytesIO(b))
        except Exception as e:  # noqa: BLE001
            ok = False
            print("   异常:", type(e).__name__, e)
        check(f"{name} 不崩溃且产出合法文件", ok)

    print("\n=== 求职信 ===")
    letter = {
        "salutation": "尊敬的示例软件招聘团队：",
        "opening": "您好，我是张明。",
        "body": ["第一段论点。", "第二段论点。"],
        "closing": "期待进一步沟通。",
        "signature": "张明",
    }
    data = ex.cover_letter_to_docx(letter, me=ME, job={"company": "示例软件"})
    doc = Document(io.BytesIO(data))
    texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    check("称呼在第一行", texts[0].startswith("尊敬的"), texts[:1])
    check("正文分段而不是并成一段",
          "第一段论点。" in texts and "第二段论点。" in texts, texts)
    check("落款用了 signature 字段", "张明" in texts)
    check("有敬语", any("此致" in t for t in texts))

    b = ex.cover_letter_to_docx({}, me={})
    check("空求职信不崩溃", zipfile.is_zipfile(io.BytesIO(b)))


print("\n" + "=" * 60)
if _failures:
    print(f"失败 {len(_failures)} 项：")
    for f in _failures:
        print("  -", f)
    sys.exit(1)
print("导出：全部通过")
