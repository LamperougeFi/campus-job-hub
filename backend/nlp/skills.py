"""技能抽取。

从岗位 JD 正文里把技能关键词挖出来，是「技能图谱」和「简历匹配」两个功能的共同前提。

两个必须处理好的坑：
  1. **误匹配**。裸匹配 "java" 会命中 "javascript"，裸匹配 "R" 会命中满篇的英文字母。
     所以 ASCII 别名一律加词边界，超短别名（R / Go / AI）额外要求处在顿号、逗号、
     斜杠这类列表分隔上下文中。
  2. **性能**。词典 ~150 条、别名上千个，逐条跑正则的话，几万条 JD 会慢到不可接受。
     这里用两阶段：先用 `in` 做 C 层的裸子串预筛（极快），只有粗筛命中的才跑
     精确正则验边界。实测比全量正则快一个数量级以上。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Iterable

import yaml

from ..config import SKILLS_FILE

# 超短别名允许出现的上下文分隔符：「熟悉 Python、R、SQL」里的 R 才算数
_CTX = r"[\s、，,/|·和及与（）()\[\]【】:：;；]"


@dataclass
class Skill:
    name: str
    category: str
    aliases: list[str]
    weight: float
    _patterns: list[re.Pattern] = None      # type: ignore[assignment]
    _probes: list[str] = None               # type: ignore[assignment]

    def matches(self, lowered: str) -> bool:
        # 阶段一：裸子串粗筛，绝大多数技能在这里就被排除
        if not any(p in lowered for p in self._probes):
            return False
        # 阶段二：正则验边界
        return any(p.search(lowered) for p in self._patterns)


def _is_ascii_token(s: str) -> bool:
    return all(ord(c) < 128 for c in s)


def _build_patterns(alias: str) -> tuple[list[re.Pattern], str]:
    """为一个别名编译匹配模式，返回 (正则列表, 粗筛探针)。"""
    a = alias.lower().strip()
    esc = re.escape(a)
    probe = a

    if not _is_ascii_token(a):
        # 中文别名：直接子串匹配即可，中文没有词边界问题
        return [re.compile(esc)], probe

    if len(a) <= 2:
        # R / Go / AI 这类：必须被分隔符或行首行尾包围
        return [re.compile(rf"(?:^|{_CTX}){esc}(?:{_CTX}|$)")], probe

    # 普通 ASCII 别名：前后不能再接字母数字，"java" 因此不会命中 "javascript"
    return [re.compile(rf"(?<![a-z0-9_]){esc}(?![a-z0-9_])")], probe


@lru_cache(maxsize=1)
def load_skills() -> tuple[list[Skill], dict[str, str]]:
    with open(SKILLS_FILE, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    categories: dict[str, str] = data.get("categories", {})
    skills: list[Skill] = []

    for item in data.get("skills", []):
        name = str(item["name"])
        aliases = [str(a) for a in item.get("aliases", [])]
        # 规范名本身也参与匹配
        all_aliases = list(dict.fromkeys([name] + aliases))

        patterns: list[re.Pattern] = []
        probes: list[str] = []
        for alias in all_aliases:
            pats, probe = _build_patterns(alias)
            patterns.extend(pats)
            probes.append(probe)

        skills.append(
            Skill(
                name=name,
                category=str(item.get("category", "other")),
                aliases=all_aliases,
                weight=float(item.get("weight", 1.0)),
                _patterns=patterns,
                _probes=probes,
            )
        )
    return skills, categories


def extract_skills(*texts: str | None) -> list[str]:
    """从若干段文本（标题+正文+福利…）中抽取技能规范名，保持词典顺序、去重。"""
    joined = " ".join(t for t in texts if t)
    if not joined.strip():
        return []
    lowered = joined.lower()
    skills, _ = load_skills()
    return [s.name for s in skills if s.matches(lowered)]


@lru_cache(maxsize=1)
def skill_index() -> dict[str, Skill]:
    skills, _ = load_skills()
    return {s.name: s for s in skills}


def skill_weight(name: str) -> float:
    s = skill_index().get(name)
    return s.weight if s else 1.0


def skill_category(name: str) -> str:
    s = skill_index().get(name)
    return s.category if s else "other"


def category_labels() -> dict[str, str]:
    _, categories = load_skills()
    return categories


def all_skill_names() -> list[str]:
    return [s.name for s in load_skills()[0]]


def grouped_skills() -> list[dict[str, Any]]:
    """按类别分组，给前端做技能选择器用。"""
    skills, categories = load_skills()
    buckets: dict[str, list[str]] = {}
    for s in skills:
        buckets.setdefault(s.category, []).append(s.name)
    return [
        {"key": key, "label": categories.get(key, key), "skills": names}
        for key, names in buckets.items()
    ]
