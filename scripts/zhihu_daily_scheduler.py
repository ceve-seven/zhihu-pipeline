#!/usr/bin/env python3
"""
知乎每日回答调度器 v2 — 从创作中心推荐问题页直接回答

新流程（2026-05-12 重构）：
  1. 取消选题池（zhihu-pool.json / zhihu-planner.py 不再使用）
  2. 每次运行直接访问 创作中心→推荐问题页
  3. 从推荐问题列表中选择 N 个，逐个生成+发布
  4. 自动记录已发布问题，避免重复

用法：
    python3 scripts/zhihu_daily_scheduler.py --recommend          # 默认5条
    python3 scripts/zhihu_daily_scheduler.py --recommend --count 8  # 指定条数
    python3 scripts/zhihu_daily_scheduler.py --dry-run            # 预览
"""
import json
import os
import subprocess
import sys
import time
import fcntl
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from utils import Logger, ProjectPaths, load_json, save_json, get_today_str

logger = Logger("zhihu-scheduler")
paths = ProjectPaths()
TODAY = get_today_str()

LOCKFILE = os.path.join(paths.data_dir, ".scheduler.lock")


def acquire_lock() -> bool:
    try:
        lock_fd = open(LOCKFILE, "w")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fd.write(str(os.getpid()))
        lock_fd.flush()
        return True
    except (IOError, BlockingIOError):
        return False


def release_lock():
    try:
        if os.path.exists(LOCKFILE):
            os.remove(LOCKFILE)
    except OSError:
        pass


def check_edge_running():
    """检查 Edge CDP 是否可用"""
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:9222/json/version", timeout=3):
            return True
    except Exception:
        return False


def run_recommend(count=5, dry_run=False):
    """调用发布器的推荐模式"""
    publisher = os.path.join(paths.scripts_dir, "zhihu-publisher.py")
    cmd = [sys.executable, publisher, "--recommend", "--count", str(count)]
    if dry_run:
        cmd.append("--dry-run")

    logger.info(f"运行命令: {' '.join(cmd[-6:])}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)

    for line in result.stdout.split("\n"):
        if line.strip():
            logger.info(line.strip())
    if result.stderr:
        for line in result.stderr.split("\n"):
            if line.strip():
                logger.warning(f"[WARN] {line.strip()}")

    return result.returncode == 0


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="知乎每日回答调度器 v2")
    p.add_argument("--recommend", action="store_true", help="推荐模式：从创作中心推荐页回答")
    p.add_argument("--count", type=int, default=5, help="回答数量（默认5）")
    p.add_argument("--dry-run", action="store_true", help="预览模式")
    args = p.parse_args()

    print(f"\n知乎每日回答调度器 v2")
    print(f"{'='*50}")

    # 进程锁
    if not acquire_lock():
        logger.warning("[WARN] 已有调度器进程在运行，跳过本次")
        sys.exit(0)

    try:
        if args.dry_run:
            logger.info("[INFO] 预览模式 - 仅检查")
            run_recommend(count=args.count, dry_run=True)
            release_lock()
            sys.exit(0)

        # 检查 Edge
        if not check_edge_running():
            logger.error("[ERROR] Edge CDP 不可用，请先启动 Edge")
            logger.info("启动命令:")
            logger.info("  /mnt/c/Windows/System32/taskkill.exe /F /IM msedge.exe /T 2>/dev/null")
            logger.info("  /mnt/c/Windows/System32/cmd.exe /c start \"\" \"C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe\" --remote-debugging-port=9222 --user-data-dir=\"C:\\Users\\cwh13\\AppData\\Local\\Microsoft\\Edge\\User Data\"")
            release_lock()
            sys.exit(1)

        if args.recommend:
            logger.info(f"推荐模式：回答 {args.count} 个推荐问题")
            run_recommend(count=args.count)
        else:
            # 默认模式 = recommend 5条
            logger.info(f"默认模式：回答 5 个推荐问题")
            run_recommend(count=5)

    except KeyboardInterrupt:
        logger.info("[INFO] 用户中断")
    except Exception as e:
        logger.error(f"[ERROR] 调度器异常: {e}")
        import traceback
        traceback.print_exc()
    finally:
        release_lock()

    print(f"\n{'='*50}")
    logger.info("[OK] 调度完成")
