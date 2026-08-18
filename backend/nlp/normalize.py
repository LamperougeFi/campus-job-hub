"""把适配器吐出的原始岗位字典，加工成可直接入库的规范记录。

采集适配器只负责「按 YAML 映射把站点字段搬到统一 key 上」，一切语义加工都集中在这里。
好处是：新接一个站点只要写映射配置，清洗逻辑零改动。
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from typing import Any

from ..db import make_dedup_key
from . import tagging
from .salary import parse_salary
from .skills import extract_skills

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t　]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def clean_text(value: Any) -> str | None:
    """站点 JD 大量夹带 HTML 标签和实体，不清干净会污染技能抽取和全文检索。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = "，".join(str(v) for v in value if v)
    s = str(value)
    if not s.strip():
        return None
    s = s.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    s = s.replace("</p>", "\n").replace("</li>", "\n").replace("<li>", "· ")
    s = _TAG_RE.sub("", s)
    s = html.unescape(s)
    s = s.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    s = _WS_RE.sub(" ", s)
    s = _MULTI_NL_RE.sub("\n\n", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    return s.strip() or None


def normalize_job(raw: dict[str, Any], source: str) -> dict[str, Any] | None:
    """原始字段 → 入库记录。标题为空的记录直接丢弃，那是解析失败的信号。"""
    title = clean_text(raw.get("title"))
    if not title:
        return None

    company = clean_text(raw.get("company"))
    description = clean_text(raw.get("description")) or ""
    benefits = clean_text(raw.get("benefits"))
    industry = clean_text(raw.get("industry"))
    company_size = clean_text(raw.get("company_size"))

    # --- 地点 ---
    city, district = tagging.parse_location(
        raw.get("city"), raw.get("location"), raw.get("district"), raw.get("area")
    )
    if raw.get("district") and not district:
        district = clean_text(raw.get("district"))

    # --- 薪资 ---
    salary_raw = raw.get("salary")
    if salary_raw is None and (raw.get("salary_min") or raw.get("salary_max")):
        # 少数接口给的是分离的数值字段，拼回文本再统一走解析器
        salary_raw = f"{raw.get('salary_min') or ''}-{raw.get('salary_max') or ''}"
    salary_raw = clean_text(salary_raw)
    salary = parse_salary(salary_raw)

    # --- 学历 / 经验 ---
    education, education_rank = tagging.parse_education(raw.get("education"))
    experience, experience_years = tagging.parse_experience(raw.get("experience"))

    # --- 校招标签：标题 + 正文 + 工作性质字段一起看 ---
    tags = tagging.detect_campus_tags(
        title, raw.get("job_nature"), description, raw.get("education"), raw.get("experience")
    )
    job_nature = tagging.parse_job_nature(raw.get("job_nature"), tags["is_intern"])

    # 实习岗普遍不要求经验，站点却常留空——显式压到 0，否则筛选会漏
    if tags["is_intern"] or tags["is_fresh_graduate"]:
        experience_years = 0.0

    company_type = tagging.parse_company_type(
        raw.get("company_type"), raw.get("company_nature"), company_size, industry
    )

    skills = extract_skills(title, description, benefits)

    publish_date = tagging.parse_date(raw.get("publish_date") or raw.get("update_date"))
    deadline = tagging.parse_deadline(description, raw.get("deadline"))

    source_job_id = str(
        raw.get("source_job_id") or raw.get("id") or raw.get("url") or f"{title}|{company}"
    )

    return {
        "source": source,
        "source_job_id": source_job_id,
        "dedup_key": make_dedup_key(title, company, city),
        "url": clean_text(raw.get("url")),
        "title": title,
        "company": company,
        "company_size": company_size,
        "company_type": company_type,
        "industry": industry,
        "city": city,
        "district": district,
        "salary_raw": salary_raw,
        "salary_kind": salary.kind,
        "salary_min": salary.min_monthly,
        "salary_max": salary.max_monthly,
        "salary_months": salary.months,
        "salary_annual": salary.annual,
        "education": education,
        "education_rank": education_rank,
        "experience": experience,
        "experience_years": experience_years,
        "job_nature": job_nature,
        "is_campus": tags["is_campus"],
        "is_intern": tags["is_intern"],
        "is_fresh_graduate": tags["is_fresh_graduate"],
        "is_management_trainee": tags["is_management_trainee"],
        "grad_year": tags["grad_year"],
        "deadline": deadline,
        "description": description,
        "benefits": benefits,
        "skills": json.dumps(skills, ensure_ascii=False),
        "skill_count": len(skills),
        "publish_date": publish_date,
        "crawled_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "raw": json.dumps(raw, ensure_ascii=False, default=str)[:20000],
    }
