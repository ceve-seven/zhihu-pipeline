#!/usr/bin/env python3
"""
公共工具模块 - 统一日志、路径管理、配置加载等功能

使用方式：
    from utils import Logger, ProjectPaths, load_json

    logger = Logger("my-module")
    logger.info("开始执行")
    logger.error("执行失败")

    paths = ProjectPaths()
    print(paths.output_dir)
"""

import json
import os
import re
import sys
from datetime import datetime, timedelta
from typing import Any, Dict, Optional


class Logger:
    """统一日志类"""
    
    def __init__(self, module_name: str = "default"):
        self.module_name = module_name
        self._log_dir = self._get_log_dir()
        os.makedirs(self._log_dir, exist_ok=True)
    
    def _get_log_dir(self) -> str:
        """获取日志目录"""
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(project_root, "logs")
    
    def _get_log_file(self) -> str:
        """获取今日日志文件路径"""
        today = datetime.now().strftime("%Y%m%d")
        return os.path.join(self._log_dir, f"{self.module_name}-{today}.log")
    
    def _log(self, level: str, msg: str):
        """核心日志方法"""
        ts = datetime.now().strftime("%H:%M:%S")
        log_line = f"[{ts}] {msg}"
        print(f"  [{ts}] {msg}")
        
        try:
            with open(self._get_log_file(), "a", encoding="utf-8") as f:
                f.write(f"{log_line}\n")
        except Exception:
            pass
    
    def info(self, msg: str):
        """信息日志"""
        self._log("INFO", msg)
    
    def warning(self, msg: str):
        """警告日志"""
        self._log("WARN", f"[WARN] {msg}")
    
    def error(self, msg: str):
        """错误日志"""
        self._log("ERROR", f"[ERROR] {msg}")
    
    def success(self, msg: str):
        """成功日志"""
        self._log("SUCCESS", f"[OK] {msg}")


class ProjectPaths:
    """项目路径管理"""
    
    def __init__(self):
        self._project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    @property
    def root(self) -> str:
        """项目根目录"""
        return self._project_root
    
    @property
    def scripts_dir(self) -> str:
        """脚本目录"""
        return os.path.join(self._project_root, "scripts")
    
    @property
    def data_dir(self) -> str:
        """数据目录"""
        path = os.path.join(self._project_root, "data")
        os.makedirs(path, exist_ok=True)
        return path
    
    @property
    def plans_dir(self) -> str:
        """计划文件目录"""
        path = os.path.join(self._project_root, "plans")
        os.makedirs(path, exist_ok=True)
        return path
    
    @property
    def output_dir(self) -> str:
        """输出目录"""
        path = os.path.join(self._project_root, "output")
        os.makedirs(path, exist_ok=True)
        return path
    
    @property
    def logs_dir(self) -> str:
        """日志目录"""
        path = os.path.join(self._project_root, "logs")
        os.makedirs(path, exist_ok=True)
        return path
    
    @property
    def queue_dir(self) -> str:
        """队列目录"""
        path = os.path.join(self._project_root, "queue")
        os.makedirs(path, exist_ok=True)
        return path
    
    def get_today_output_dir(self) -> str:
        """今日输出子目录"""
        today = datetime.now().strftime("%Y%m%d")
        path = os.path.join(self.output_dir, today)
        os.makedirs(path, exist_ok=True)
        return path
    
    def get_today_plan_path(self) -> Optional[str]:
        """获取今日计划文件路径"""
        today = datetime.now().strftime("%Y%m%d")
        for name in [f"{today}-zhihu-plan.json", f"zhihu-{today}.json"]:
            path = os.path.join(self.plans_dir, name)
            if os.path.exists(path):
                return path
        return None


def load_json(filepath: str, default: Any = None) -> Any:
    """安全加载JSON文件"""
    if not os.path.exists(filepath):
        return default
    
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return default


def save_json(filepath: str, data: Any, indent: int = 2) -> bool:
    """安全保存JSON文件"""
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        return True
    except (TypeError, IOError):
        return False


def ensure_dir(path: str) -> bool:
    """确保目录存在"""
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except OSError:
        return False


def get_today_str() -> str:
    """获取今日字符串 YYYYMMDD"""
    return datetime.now().strftime("%Y%m%d")


def get_timestamp_str() -> str:
    """获取时间戳字符串 HH:MM:SS"""
    return datetime.now().strftime("%H:%M:%S")


def get_iso_timestamp() -> str:
    """获取ISO格式时间戳"""
    return datetime.now().isoformat()


def safe_filename(name: str, max_len: int = 40) -> str:
    """安全文件名转换（去除特殊字符）"""
    safe = re.sub(r'[^\u4e00-\u9fff\w]', '_', name)
    return safe[:max_len]


def cleanup_old_files(base_dir: str, days_to_keep: int = 7, pattern: str = "*") -> int:
    """
    清理指定目录下的旧文件
    
    Args:
        base_dir: 要清理的目录
        days_to_keep: 保留天数，超过此天数的文件将被删除
        pattern: 文件匹配模式
    
    Returns:
        删除的文件数量
    """
    if not os.path.isdir(base_dir):
        return 0
    
    import glob
    
    cutoff_time = datetime.now() - timedelta(days=days_to_keep)
    deleted_count = 0
    
    try:
        for filepath in glob.glob(os.path.join(base_dir, pattern)):
            if os.path.isfile(filepath):
                file_mtime = datetime.fromtimestamp(os.path.getmtime(filepath))
                if file_mtime < cutoff_time:
                    os.remove(filepath)
                    deleted_count += 1
    except Exception:
        pass
    
    return deleted_count


def cleanup_project_temp_files(days_to_keep: int = 7) -> dict:
    """
    清理项目中的临时文件
    
    Args:
        days_to_keep: 保留天数
    
    Returns:
        各目录删除文件统计
    """
    paths = ProjectPaths()
    stats = {}
    
    stats["output"] = cleanup_old_files(paths.output_dir, days_to_keep, "*/*")
    stats["logs"] = cleanup_old_files(paths.logs_dir, days_to_keep, "*.log")
    stats["queue"] = cleanup_old_files(paths.queue_dir, days_to_keep, "*.json")
    stats["plans"] = cleanup_old_files(paths.plans_dir, days_to_keep, "*.json")
    
    return stats