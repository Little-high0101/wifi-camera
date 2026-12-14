"""路径与日志。"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .version import APP_NAME, EXE_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """打包后资源解压目录（--onefile 为 _MEIPASS），开发时为 pc/。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    d = Path(base) / "WiFiCamera"
    d.mkdir(parents=True, exist_ok=True)
    return d


def unitycap_install_dir() -> Path:
    d = app_data_dir() / "UnityCapture"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bundled_unitycap_dir() -> Path:
    return resource_dir() / "assets" / "unitycap"


def icon_path() -> Path:
    return resource_dir() / "assets" / "icon.png"


def log_file() -> Path:
    return app_data_dir() / "wificam.log"


def setup_logging(debug: bool = False) -> logging.Logger:
    logger = logging.getLogger("wificam")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname)-7s [%(threadName)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )
    try:
        fh = RotatingFileHandler(
            log_file(), maxBytes=1024 * 1024, backupCount=2, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except Exception:
        pass

    # 窗口模式下（PyInstaller --windowed）sys.stderr 可能为 None，需保护
    if (debug or not is_frozen()) and sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    return logger
