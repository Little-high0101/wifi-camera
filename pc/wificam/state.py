"""线程安全的界面状态快照。"""

from __future__ import annotations

import threading
import time

STATUS_WAITING = "waiting"
STATUS_RECEIVING = "receiving"
STATUS_ERROR = "error"


class SharedState:
    """工作线程写入，GUI 线程读取。

    preview_bgr 只保留最近一帧（720p，约 2.7 MB），由 GUI 按 seq 判断是否重绘。
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.status = STATUS_WAITING
        self.device_name = ""
        self.source_ip = ""
        self.fps = 0.0
        self.mbps = 0.0
        self.frames = 0
        self.dropped = 0
        self.late = 0
        self.vcam_ok = False
        self.vcam_device = "Unity Video Capture"
        self.error = ""
        self.started_at = time.time()
        self.preview_seq = 0
        self.preview_bgr = None

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "status": self.status,
                "device_name": self.device_name,
                "source_ip": self.source_ip,
                "fps": self.fps,
                "mbps": self.mbps,
                "frames": self.frames,
                "dropped": self.dropped,
                "late": self.late,
                "vcam_ok": self.vcam_ok,
                "vcam_device": self.vcam_device,
                "error": self.error,
                "preview_seq": self.preview_seq,
                "preview_bgr": self.preview_bgr,
            }

    def set_error(self, message: str) -> None:
        with self.lock:
            self.error = message
            self.status = STATUS_ERROR
