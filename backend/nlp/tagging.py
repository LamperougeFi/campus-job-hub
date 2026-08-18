"""字段归一与校招标签识别。

把各站点五花八门的原始字段（学历、经验、城市、公司性质）压平成可筛选、可分组的
统一取值，并识别出面向大学生最关键的四个标签：应届 / 实习 / 校招 / 管培生。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

# --------------------------------------------------------------------------
# 学历
# --------------------------------------------------------------------------
EDU_LEVELS: list[tuple[int, str, tuple[str, ...]]] = [
    (4, "博士", ("博士", "phd", "doctor")),
    (3, "硕士", ("硕士", "研究生", "master", "mba", "mpa", "硕")),
    (2, "本科", ("本科", "学士", "bachelor", "统招本科", "全日制本科")),
    (1, "大专", ("大专", "专科", "高职", "college")),
    (0, "不限", ("不限", "学历不限", "中专", "高中", "初中", "中技", "无要求")),
]
EDU_RANK_LABEL = {0: "不限", 1: "大专", 2: "本科", 3: "硕士", 4: "博士"}


def parse_education(text: str | None) -> tuple[str, int]:
    """返回 (规范学历名, 等级)。等级用于「≥本科」这类范围筛选。"""
    if not text:
        return "不限", 0
    s = str(text).lower()
    for rank, label, keys in EDU_LEVELS:
        if any(k in s for k in keys):
            return label, rank
    return "不限", 0


# --------------------------------------------------------------------------
# 工作经验
# --------------------------------------------------------------------------
_EXP_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~到至]\s*(\d+(?:\.\d+)?)\s*年")
_EXP_SINGLE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*年")
_EXP_ZERO_KEYS = ("不限", "应届", "在校", "无经验", "经验不限", "无需经验", "实习", "1年以内", "一年以内", "毕业生")


def parse_experience(text: str | None) -> tuple[str, float]:
    """返回 (原文, 要求的最低年限)。应届/不限一律记 0——这正是大学生要筛的那一档。"""
    if not text:
        return "不限", 0.0
    s = str(text).strip()
    if any(k in s for k in _EXP_ZERO_KEYS):
        return s, 0.0
    m = _EXP_RANGE_RE.search(s)
    if m:
        return s, float(m.group(1))
    m = _EXP_SINGLE_RE.search(s)
    if m:
        years = float(m.group(1))
        # 「10年以下」这类上界表述不代表门槛
        if "以下" in s or "以内" in s:
            return s, 0.0
        return s, years
    return s, 0.0


# --------------------------------------------------------------------------
# 校招标签
# --------------------------------------------------------------------------
_INTERN_RE = re.compile(r"实习|intern|见习", re.I)
_FRESH_RE = re.compile(r"应届|毕业生|校招|校园招聘|春招|秋招|届生|校园招募", re.I)
_MT_RE = re.compile(r"管培生|管理培训生|储备干部|储备管理|trainee|培训生|后备人才|青训", re.I)
_GRAD_YEAR_RE = re.compile(r"(20\d{2}|\d{2})\s*届")

# 明确排除：正文里出现「不招实习生」「非应届」时不该打标
_NEGATIVE_RE = re.compile(r"不招(?:收)?实习|非应届|不接受应届|谢绝应届|仅限社招")

# ---- 干扰片段：描述的是「求职者的背景」，不是「这个岗位的性质」 ----
# 几乎每份 JD 都写「有实习经历者优先」，直接匹配「实习」会把全部岗位误判成实习岗。
# 这是本模块最容易出错的地方，务必先剔除这些片段再判断。
_BACKGROUND_NOISE_RE = re.compile(
    r"实习(?:经历|经验|背景|履历)"
    r"|(?:有|具备|拥有|相关)[^，。；\n]{0,8}实习"
    r"|实习[^，。；\n]{0,6}(?:优先|加分)"
    r"|应届(?:生)?(?:经历|背景)"
)

# ---- 正文里能证明「本岗位就是实习岗」的强表述 ----
_INTERN_BODY_RE = re.compile(
    r"实习岗位|本岗位为实习|实习生招聘|招聘实习生|实习期|实习时间|实习工资|实习补贴|实习薪资"
    r"|每周[^，。；\n]{0,8}(?:到岗|出勤|实习)"
    r"|可转正|转正机会|留用机会|实习转正"
)
# ---- 正文里能证明「本岗位面向应届/校招」的强表述 ----
_FRESH_BODY_RE = re.compile(
    r"应届毕业生|校园招聘|校园招募|(?:20\d{2}|\d{2})\s*届|仅限应届|面向应届|春季校园|秋季校园|校招"
)


def detect_campus_tags(
    title: str | None = None,
    nature: str | None = None,
    body: str | None = None,
    *extra: str | None,
) -> dict[str, Any]:
    """识别校招相关标签。

    刻意区分信号强弱，不把所有文本一锅煮：
      * **强信号**——标题、工作性质字段、学历/经验字段。这些字段里出现「实习」，
        就是在说这个岗位本身。命中即打标。
      * **弱信号**——JD 正文。正文里的「实习」多半在说求职者背景（「有实习经历者优先」），
        所以先剔除干扰片段，再要求命中「实习期」「可转正」这类明确指向岗位本身的表述。
    """
    strong = " ".join(t for t in (title, nature, *extra) if t)
    weak = body or ""

    if not strong and not weak:
        return {
            "is_intern": 0, "is_fresh_graduate": 0,
            "is_management_trainee": 0, "is_campus": 0, "grad_year": None,
        }

    negative = bool(_NEGATIVE_RE.search(strong + " " + weak))
    weak_clean = _BACKGROUND_NOISE_RE.sub(" ", weak)

    is_intern = int(
        (bool(_INTERN_RE.search(strong)) or bool(_INTERN_BODY_RE.search(weak_clean)))
        and not negative
    )
    is_fresh = int(
        (bool(_FRESH_RE.search(strong)) or bool(_FRESH_BODY_RE.search(weak_clean)))
        and not negative
    )
    is_mt = int(bool(_MT_RE.search(strong)) or bool(_MT_RE.search(weak_clean)))

    grad_year = None
    m = _GRAD_YEAR_RE.search(strong) or _GRAD_YEAR_RE.search(weak_clean)
    if m:
        y = m.group(1)
        grad_year = f"20{y}届" if len(y) == 2 else f"{y}届"

    return {
        "is_intern": is_intern,
        "is_fresh_graduate": is_fresh,
        "is_management_trainee": is_mt,
        "is_campus": int(bool(is_intern or is_fresh or is_mt)),
        "grad_year": grad_year,
    }


# --------------------------------------------------------------------------
# 城市 / 区域
# --------------------------------------------------------------------------
_CITY_SPLIT_RE = re.compile(r"[·•・\-—/,，\s|]+")
_MUNICIPALITIES = ("北京", "上海", "天津", "重庆")

HOT_CITIES = [
    "北京", "上海", "广州", "深圳", "杭州", "成都", "南京", "武汉", "西安", "苏州",
    "天津", "重庆", "长沙", "郑州", "青岛", "合肥", "东莞", "佛山", "宁波", "无锡",
    "厦门", "福州", "济南", "大连", "沈阳", "昆明", "南昌", "贵阳", "太原", "石家庄",
    "哈尔滨", "长春", "南宁", "兰州", "珠海", "常州", "烟台", "徐州", "嘉兴", "惠州",
]


def parse_location(*texts: str | None) -> tuple[str | None, str | None]:
    """从「深圳·南山区·科技园」「上海市浦东新区」里拆出 (城市, 区县)。"""
    for text in texts:
        if not text:
            continue
        s = str(text).strip()
        if not s:
            continue

        parts = [p for p in _CITY_SPLIT_RE.split(s) if p]
        if not parts:
            continue

        head = parts[0]
        # 「上海市浦东新区」这种没有分隔符，先按「市」切
        if len(parts) == 1 and "市" in head and not head.endswith("市"):
            idx = head.index("市")
            city, district = head[:idx], head[idx + 1:]
            return city.strip() or None, district.strip() or None

        city = head.replace("市", "").strip()
        district = parts[1].strip() if len(parts) > 1 else None

        # 直辖市偶尔会写成「北京·北京·朝阳区」，第二段是重复的市名
        if district and district.replace("市", "") == city and len(parts) > 2:
            district = parts[2].strip()

        if city:
            return city, (district or None)
    return None, None


# --------------------------------------------------------------------------
# 公司性质
# --------------------------------------------------------------------------
_COMPANY_TYPE_RULES = [
    ("国企/央企", ("国企", "央企", "国有", "中央企业", "国资")),
    ("事业单位", ("事业单位", "政府", "科研院所", "高校", "研究所")),
    ("外企", ("外企", "外资", "合资", "欧美", "港澳台", "foreign")),
    ("上市公司", ("上市", "已上市", "股份有限公司")),
    ("民营/创业", ("民营", "私营", "创业", "初创", "未融资", "天使轮", "a轮", "b轮", "c轮", "d轮")),
]


def parse_company_type(*texts: str | None) -> str | None:
    joined = " ".join(t for t in texts if t).lower()
    if not joined.strip():
        return None
    for label, keys in _COMPANY_TYPE_RULES:
        if any(k in joined for k in keys):
            return label
    return None


# --------------------------------------------------------------------------
# 日期
# --------------------------------------------------------------------------
_DATE_PATTERNS = [
    (re.compile(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})"), lambda m: (int(m.group(1)), int(m.group(2)), int(m.group(3)))),
    (re.compile(r"(?<!\d)(\d{1,2})[-/月.](\d{1,2})(?!\d)"), None),  # 缺年份，按当年补
]
_RELATIVE_RE = re.compile(r"(\d+)\s*(分钟|小时|天|周|月)前")
_DEADLINE_RE = re.compile(
    r"(?:投递|报名|申请|简历)?\s*截[止至]\s*(?:日期|时间|到)?\s*[:：]?\s*"
    r"((?:20\d{2}[-/年.])?\d{1,2}[-/月.]\d{1,2}日?)"
)


def parse_date(text: str | None, today: date | None = None) -> str | None:
    """归一成 ISO 日期字符串。支持「3天前」「2026-03-01」「03-15」这几类常见写法。"""
    if not text:
        return None
    s = str(text).strip()
    today = today or date.today()

    if any(k in s for k in ("今天", "刚刚", "今日")):
        return today.isoformat()
    if "昨天" in s:
        return (today - timedelta(days=1)).isoformat()

    m = _RELATIVE_RE.search(s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"分钟": timedelta(minutes=n), "小时": timedelta(hours=n),
                 "天": timedelta(days=n), "周": timedelta(weeks=n),
                 "月": timedelta(days=30 * n)}[unit]
        return (datetime.combine(today, datetime.min.time()) - delta).date().isoformat()

    pattern, extract = _DATE_PATTERNS[0]
    m = pattern.search(s)
    if m and extract:
        try:
            return date(*extract(m)).isoformat()
        except ValueError:
            return None

    pattern, _ = _DATE_PATTERNS[1]
    m = pattern.search(s)
    if m:
        try:
            return date(today.year, int(m.group(1)), int(m.group(2))).isoformat()
        except ValueError:
            return None
    return None


def parse_deadline(*texts: str | None, today: date | None = None) -> str | None:
    """从 JD 正文里捞投递截止日——校招最要命的信息，站点几乎从不做成结构化字段。"""
    joined = " ".join(t for t in texts if t)
    if not joined:
        return None
    m = _DEADLINE_RE.search(joined)
    if not m:
        return None
    return parse_date(m.group(1), today=today)


# --------------------------------------------------------------------------
# 工作性质
# --------------------------------------------------------------------------
def parse_job_nature(text: str | None, is_intern: int = 0) -> str:
    s = (text or "").strip()
    if "实习" in s or is_intern:
        return "实习"
    if "兼职" in s:
        return "兼职"
    if "校园" in s or "校招" in s:
        return "校招"
    return "全职"
