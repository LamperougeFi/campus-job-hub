"""事实校验：生成内容里的每个数字，都必须能溯源到项目库。

## 为什么必须做这一步

prompt 里写「不得编造数字」是约束，不是保证。模型偶尔会把「提升了效率」
润色成「提升了 30%」——读起来更有力，但那个 30% 不存在。这种数字在面试
被追问时会当场穿帮，代价远大于它带来的好处。

所以生成之后再跑一遍机器校验：抽出文本里所有数字与专有名词，逐一比对项目库
的事实索引，对不上的高亮标红交给人确认。**校验不会自动删改内容**——它只负责
把可疑处指出来，改不改由本人决定。

## 刻意放过的东西

年份、常见的小整数（1-12，多半是月份或条目序号）、以及本来就在 JD 里出现过的
数字，都不算可疑。校验的目标是抓住「凭空多出来的成果数据」，不是把每个阿拉伯
数字都拦下来——误报太多的话，用户会直接忽略整个校验结果。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

# 可疑数字：带单位或量级的，才是「成果数据」的形态
_NUM_PATTERNS = [
    re.compile(r"\d+(?:\.\d+)?\s*%"),                      # 30% / 12.5%
    re.compile(r"\d+(?:\.\d+)?\s*(?:倍|x|×)", re.I),        # 3倍 / 2.5x
    re.compile(r"\d+(?:\.\d+)?\s*(?:万|亿|千|百万)"),        # 50万 / 1.2亿
    re.compile(r"\d+(?:\.\d+)?\s*(?:人|次|个月|天|小时|分钟|秒)"),
    re.compile(r"(?<![\d.])\d{2,}(?![\d.%])"),             # 裸的两位以上整数
]

_CURRENT_YEAR = date.today().year
# 年份区间放宽到未来两年，覆盖「2027届」这类表述
_YEAR_RE = re.compile(rf"^(19|20)\d{{2}}$")

_NORMALIZE_RE = re.compile(r"[\s,，]")


def _norm(s: str) -> str:
    return _NORMALIZE_RE.sub("", str(s)).lower()


def _digits(s: str) -> str:
    """取第一个数字，用于跨单位比对（"30%" 与 "30" 视作同一个数）。

    只用在**被校验的单个 token** 上——那种形态里本来只有一个数。
    构造白名单时不能用它，见 _all_digits。
    """
    m = re.findall(r"\d+(?:\.\d+)?", str(s))
    return m[0] if m else ""


def _all_digits(s: str) -> list[str]:
    """取字符串里的全部数字。

    白名单侧必须用这个：metrics 的值经常是「从 800ms 降到 120ms」这种
    前后对比——简历里最有力的写法之一。只取第一个数的话，
    120 会被判成编造，而它明明就写在项目库里。
    """
    return re.findall(r"\d+(?:\.\d+)?", str(s))


def extract_numbers(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    for pat in _NUM_PATTERNS:
        found.extend(m.group(0).strip() for m in pat.finditer(text))
    return list(dict.fromkeys(found))


def _is_benign(token: str) -> bool:
    """判断一个数字是否属于不必校验的类别。"""
    d = _digits(token)
    if not d:
        return True
    # 年份
    if _YEAR_RE.match(d) and 1990 <= float(d) <= _CURRENT_YEAR + 3:
        return True
    try:
        val = float(d)
    except ValueError:
        return True
    # 小整数多半是序号、月份、条目数，不是成果数据
    if val <= 12 and "%" not in token and "倍" not in token:
        return True
    return False


def verify(text: str, fact_index: dict[str, Any],
           allowed_extra: str = "") -> dict[str, Any]:
    """校验一段生成文本。

    参数
    ----
    fact_index    profile_db.project_fact_index() 的输出
    allowed_extra  额外允许的来源文本（通常是 JD 原文）——
                   JD 里本来就写着的数字，出现在简历里不算编造。
    """
    allowed_nums: set[str] = set()
    for n in fact_index.get("numbers", []):
        allowed_nums.update(_all_digits(n))
    for n in extract_numbers(allowed_extra):
        allowed_nums.update(_all_digits(n))
    # JD 原文里的数字也全都算已知——上面 extract_numbers 只挑「成果形态」的
    # 数字，但 JD 里「3 年经验」「5 人团队」这类写法同样是既有信息
    allowed_nums.update(_all_digits(allowed_extra))

    suspicious: list[dict[str, str]] = []
    for token in extract_numbers(text):
        if _is_benign(token):
            continue
        if _digits(token) in allowed_nums:
            continue
        suspicious.append({
            "value": token,
            "context": _context_of(text, token),
        })

    return {
        "ok": not suspicious,
        "checked_numbers": len(extract_numbers(text)),
        "unverified": suspicious,
        "message": (
            "所有量化数据均可溯源到项目库。"
            if not suspicious else
            f"发现 {len(suspicious)} 处数字无法溯源到项目库，"
            f"请逐一确认是否属实——若确实存在，请补进项目库的 metrics 字段；"
            f"若是模型自行推算的，务必删除。"
        ),
    }


def _context_of(text: str, token: str, span: int = 32) -> str:
    idx = text.find(token)
    if idx < 0:
        return token
    start = max(0, idx - span)
    end = min(len(text), idx + len(token) + span)
    frag = text[start:end].replace("\n", " ").strip()
    return ("…" if start else "") + frag + ("…" if end < len(text) else "")


def verify_resume(resume: dict[str, Any], fact_index: dict[str, Any],
                  jd_text: str = "") -> dict[str, Any]:
    """对整份简历做校验，逐区块定位问题。"""
    blocks: list[tuple[str, str]] = [
        ("个人简介", resume.get("summary", "")),
        ("核心亮点", "\n".join(resume.get("highlights") or [])),
    ]
    for e in resume.get("experiences") or []:
        blocks.append((f"经历·{e.get('org')}", "\n".join(e.get("bullets") or [])))
    for p in resume.get("projects") or []:
        blocks.append((f"项目·{p.get('name')}", "\n".join(p.get("bullets") or [])))

    issues: list[dict[str, Any]] = []
    total = 0
    for label, content in blocks:
        if not content:
            continue
        r = verify(content, fact_index, allowed_extra=jd_text)
        total += r["checked_numbers"]
        for item in r["unverified"]:
            issues.append({**item, "section": label})

    return {
        "ok": not issues,
        "checked_numbers": total,
        "unverified": issues,
        "message": (
            f"事实校验通过：{total} 处数字全部可溯源。"
            if not issues else
            f"事实校验发现 {len(issues)} 处存疑数字，已按区块标出。"
            f"这些数字在项目库中找不到来源——请确认属实后补进 metrics，或从简历中删除。"
        ),
    }
