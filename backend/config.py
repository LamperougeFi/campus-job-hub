"""全局配置：路径、数据库位置、采集默认参数。

所有文件读写一律显式指定 encoding="utf-8"——Windows 下 open() 默认走 GBK，
中文岗位描述会直接炸掉，这是本项目最容易踩的坑。
"""
from __future__ import annotations

import os
from pathlib import Path

# ---- 目录 ----
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_DIR = BASE_DIR / "config"
FRONTEND_DIR = BASE_DIR / "frontend"

DATA_DIR.mkdir(parents=True, exist_ok=True)

# ---- 数据库 ----
DB_PATH = Path(os.environ.get("CJH_DB_PATH", DATA_DIR / "jobs.db"))

# ---- 采集默认参数 ----
# 默认按「人类浏览速度」访问：每次请求间隔 4 秒起，外加随机抖动。
# 调低这些值等于主动加大对目标站点的压力，也更容易触发风控——不建议改。
DEFAULT_MIN_INTERVAL = 4.0
DEFAULT_JITTER = 2.0
DEFAULT_TIMEOUT = 20.0
DEFAULT_MAX_PAGES = 5
DEFAULT_RETRIES = 2

# 单次采集任务的硬上限，防止误操作打出一场事故
MAX_PAGES_HARD_LIMIT = 50

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# ---- 配置文件 ----
SOURCES_FILE = CONFIG_DIR / "sources.yaml"
SKILLS_FILE = CONFIG_DIR / "skills.yaml"
