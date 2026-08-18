"""简历与求职信导出：Markdown / Word。

**按结构渲染，不是把 Markdown 塞进 Word。**

结构化 JSON 是主存储格式（见 resume.py 开头的说明），导出层直接消费它：
每个区块拿到的是字段而不是一段文本，所以能给公司名加粗、给时间右对齐、
给要点套项目符号。把 Markdown 原文倒进一个段落里也能生成 .docx 文件，
但那东西没法直接投出去，等于没做导出。

python-docx 是**可选依赖**。这个项目的其余部分只用标准库跑得起来，
不该因为一个导出功能就变成装不上。没装时接口返回可执行的安装提示，
Markdown 导出照常可用。
"""
from __future__ import annotations

import io
import re
from typing import Any

# A4 210mm 宽，简历要紧凑，左右各留 18mm 比 Word 默认的 25.4mm 更能装内容
MARGIN_MM = 16
BODY_FONT = "Calibri"
CJK_FONT = "微软雅黑"


def available() -> bool:
    try:
        import docx  # noqa: F401
        return True
    except ImportError:
        return False


def install_hint() -> str:
    return ("Word 导出需要 python-docx，请运行：pip install python-docx\n"
            "（Markdown 导出不需要它，随时可用。）")


# --------------------------------------------------------------------------
# 内部：字体与段落工具
# --------------------------------------------------------------------------
def _setup(doc) -> None:
    from docx.enum.section import WD_SECTION
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt

    for section in doc.sections:
        section.left_margin = section.right_margin = Mm(MARGIN_MM)
        section.top_margin = section.bottom_margin = Mm(MARGIN_MM)

    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(10)
    # 中文必须单独设 eastAsia，否则会落到宋体默认字形上，和西文字重对不齐
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.25

    for style_name in ("List Bullet", "List Paragraph"):
        try:
            s = doc.styles[style_name]
            s.font.name = BODY_FONT
            s.element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
            s.font.size = Pt(10)
        except KeyError:
            pass
    _ = WD_SECTION


def _para(doc, text="", size=10, bold=False, color=None, space_before=0,
          space_after=3, align=None, italic=False):
    from docx.shared import Pt, RGBColor

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    if align is not None:
        p.alignment = align
    if text:
        r = p.add_run(text)
        r.font.size = Pt(size)
        r.bold = bold
        r.italic = italic
        if color:
            r.font.color.rgb = RGBColor(*color)
    return p


def _rule(doc, color=(0x4F, 0x46, 0xE5)) -> None:
    """区块标题下面的那条细线。用底边框实现，比插图片可靠。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p = doc.paragraphs[-1]
    pPr = p._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), "%02X%02X%02X" % color)
    borders.append(bottom)
    pPr.append(borders)


def _section(doc, title: str) -> None:
    _para(doc, title, size=11.5, bold=True, color=(0x4F, 0x46, 0xE5),
          space_before=10, space_after=2)
    _rule(doc)


def _entry(doc, left: str, right: str = "") -> None:
    """一行「左边主体 + 右边时间」，用右对齐制表位实现。

    不用表格：表格在别人的 Word 里改字号会散架，制表位不会。
    """
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.shared import Mm, Pt, RGBColor

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(5)
    p.paragraph_format.space_after = Pt(1)
    usable = 210 - MARGIN_MM * 2
    p.paragraph_format.tab_stops.add_tab_stop(Mm(usable), WD_TAB_ALIGNMENT.RIGHT)

    r = p.add_run(left)
    r.bold = True
    r.font.size = Pt(10.5)
    if right:
        r2 = p.add_run("\t" + right)
        r2.font.size = Pt(9.5)
        r2.italic = True
        r2.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)


def _bullets(doc, items: list[str]) -> None:
    from docx.shared import Mm, Pt

    for b in items:
        if not b:
            continue
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.left_indent = Mm(5)
        p.paragraph_format.space_after = Pt(1)
        r = p.add_run(str(b))
        r.font.size = Pt(10)


# --------------------------------------------------------------------------
# 简历
# --------------------------------------------------------------------------
def resume_to_docx(resume: dict[str, Any], me: dict[str, Any] | None = None,
                   job: dict[str, Any] | None = None,
                   education: list[dict[str, Any]] | None = None) -> bytes:
    """把结构化简历渲染成 .docx，返回文件字节。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    me = me or {}
    doc = Document()
    _setup(doc)

    # ---------- 抬头 ----------
    name = me.get("name_zh") or resume.get("headline") or "简历"
    _para(doc, name, size=20, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=2)

    headline = resume.get("headline")
    if headline and headline != name:
        _para(doc, headline, size=10.5, color=(0x4F, 0x46, 0xE5),
              align=WD_ALIGN_PARAGRAPH.CENTER, space_after=3)

    contact = " · ".join(str(x) for x in (
        me.get("phone"), me.get("email"), me.get("city_target"),
        me.get("city_current") if not me.get("city_target") else None,
    ) if x)
    if contact:
        _para(doc, contact, size=9.5, color=(0x6B, 0x72, 0x80),
              align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4)

    # ---------- 个人简介 ----------
    if resume.get("summary"):
        _section(doc, "个人简介")
        _para(doc, resume["summary"], space_before=3)

    # ---------- 核心亮点 ----------
    if resume.get("highlights"):
        _section(doc, "核心亮点")
        _bullets(doc, resume["highlights"])

    # ---------- 教育背景 ----------
    if education:
        _section(doc, "教育背景")
        for e in education:
            period = " ~ ".join(x for x in (e.get("start_date"), e.get("end_date")) if x)
            head = " | ".join(str(x) for x in (
                e.get("school"), e.get("degree"), e.get("major")) if x)
            _entry(doc, head, period)
            extra = []
            if e.get("gpa"):
                extra.append(f"GPA {e['gpa']}")
            if e.get("honors"):
                extra.append(str(e["honors"]))
            if extra:
                _para(doc, "　".join(extra), size=9.5, color=(0x6B, 0x72, 0x80))

    # ---------- 工作经历 ----------
    if resume.get("experiences"):
        _section(doc, "工作与实习经历")
        for e in resume["experiences"]:
            head = " | ".join(str(x) for x in (e.get("org"), e.get("role")) if x)
            _entry(doc, head, str(e.get("period") or ""))
            _bullets(doc, e.get("bullets") or [])

    # ---------- 项目经历 ----------
    if resume.get("projects"):
        _section(doc, "项目经历")
        for p in resume["projects"]:
            head = " | ".join(str(x) for x in (p.get("name"), p.get("role")) if x)
            _entry(doc, head, str(p.get("period") or ""))
            _bullets(doc, p.get("bullets") or [])

    # ---------- 技能 ----------
    if resume.get("skills"):
        _section(doc, "专业技能")
        _para(doc, "、".join(str(s) for s in resume["skills"]), space_before=3)

    # ---------- 定制说明 ----------
    # 这部分是给本人复核用的，投出去之前应当删掉，所以做得很轻且明确标注。
    if resume.get("tailoring_notes"):
        _section(doc, "本版本的定制说明（投递前请删除本节）")
        for n in resume["tailoring_notes"]:
            _para(doc, "· " + str(n), size=9, color=(0x9C, 0xA3, 0xAF))
        if job:
            _para(doc, f"目标岗位：{job.get('company') or ''} {job.get('title') or ''}",
                  size=9, color=(0x9C, 0xA3, 0xAF))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------
# 求职信
# --------------------------------------------------------------------------
def cover_letter_to_docx(letter: dict[str, Any], me: dict[str, Any] | None = None,
                         job: dict[str, Any] | None = None) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    me = me or {}
    job = job or {}
    doc = Document()
    _setup(doc)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.5

    _para(doc, letter.get("salutation") or f"尊敬的{job.get('company') or ''}招聘团队：",
          size=11, bold=True, space_after=8)

    for key in ("opening", "body", "closing"):
        val = letter.get(key)
        if not val:
            continue
        for para in (val if isinstance(val, list) else [val]):
            p = _para(doc, str(para), space_after=8)
            p.paragraph_format.first_line_indent = Pt(21)  # 中文正文首行缩进两字

    _para(doc, "", space_after=10)
    _para(doc, "此致　敬礼", align=WD_ALIGN_PARAGRAPH.RIGHT)
    signature = letter.get("signature") or me.get("name_zh")
    if signature:
        _para(doc, str(signature), bold=True, align=WD_ALIGN_PARAGRAPH.RIGHT)
    contact = " · ".join(str(x) for x in (me.get("phone"), me.get("email")) if x)
    if contact:
        _para(doc, contact, size=9.5, color=(0x6B, 0x72, 0x80),
              align=WD_ALIGN_PARAGRAPH.RIGHT)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------
# 文件名
# --------------------------------------------------------------------------
_BAD_FILENAME = re.compile(r'[\\/:*?"<>|\r\n\t]')


def safe_filename(*parts: str, suffix: str = ".docx", limit: int = 60) -> str:
    """拼一个在 Windows / macOS 都能落地的文件名。

    非法字符直接删掉而不是替换成下划线——`产品经理_（2026届）` 里那串下划线
    只会让文件名更难读。
    """
    name = "_".join(_BAD_FILENAME.sub("", str(p)).strip() for p in parts if p)
    name = re.sub(r"_+", "_", name).strip("_ .") or "导出"
    return name[:limit] + suffix
