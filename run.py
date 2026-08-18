#!/usr/bin/env python
"""一键启动。

    python run.py                # 启动服务，浏览器打开 http://127.0.0.1:8000
    python run.py --seed         # 先灌一批自检数据再启动（第一次跑建议加上）
    python run.py --port 9000    # 换端口
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.db import get_conn, init_db     # noqa: E402


def seed() -> None:
    """灌入自检数据集，让第一次打开就能看到完整效果。"""
    from backend.crawler.runner import run_crawl

    init_db()
    print("正在生成自检数据集（本地生成，不联网）…")
    result = asyncio.run(run_crawl("selftest", pages=8))
    print(f"完成：新增 {result['inserted']} 条，更新 {result['updated']} 条")
    print("提示：这些是本地生成的演示数据，不是真实岗位。可在「采集控制台」一键清除。")


def main() -> None:
    parser = argparse.ArgumentParser(description="校园招聘信息聚合分析平台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--seed", action="store_true", help="启动前灌入自检数据集")
    parser.add_argument("--reload", action="store_true", help="改代码自动重载（开发用）")
    args = parser.parse_args()

    init_db()
    if args.seed:
        seed()
    else:
        count = get_conn().execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
        if count == 0:
            print("库里还没有数据。想先看效果的话，用 `python run.py --seed` 灌一批自检数据。")

    import uvicorn

    print(f"\n  服务地址   http://{args.host}:{args.port}")
    print(f"  接口文档   http://{args.host}:{args.port}/docs\n")
    uvicorn.run(
        "backend.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
