"""UDP 视频接收 + 分片重组（端口 47800）。

协议见 docs/PROTOCOL.md 第 3 节。要点：
- 固定 20 字节头 + ≤1200 字节载荷；
- 不做重传，只保留最近帧，迟到帧丢弃；
- 帧号大幅回退（>30）判定为推流端重启并重置；
- 等不齐的分片 0.8 秒后丢弃，避免内存泄漏。
"""

from __future__ import annotations

import logging
import socket
import struct
import sys
import threading
import time

log = logging.getLogger("wificam.receiver")

VIDEO_PORT = 47800
MAGIC = b"WBR1"
HEADER_LEN = 20
MAX_PENDING = 0.8
RESTART_GAP = 30
IDLE_GAP = 1.5   # 空闲超过该时长后帧号回退 → 视为新会话（短会话重启）
CLEANUP_AGE = 30  # 保留最近 30 帧的残留清理窗口


class VideoReceiver(threading.Thread):
    """独立线程收包、重组，凑齐一帧后回调 on_au(au, ip)。"""

    def __init__(self, on_au, port: int = VIDEO_PORT) -> None:
        super().__init__(name="VideoReceiver", daemon=True)
        self.on_au = on_au
        self.port = port
        # 注意：不能叫 _stop —— 会覆盖 threading.Thread 内部的 _stop() 方法
        self._stop_event = threading.Event()
        self._reset_event = threading.Event()
        self._sock: socket.socket | None = None
        self.bound = threading.Event()
        self.bind_error: str | None = None
        self._lock = threading.Lock()
        self._buffers: dict[int, dict[int, bytes]] = {}
        self._meta: dict[int, dict] = {}
        self._last_completed = -1
        self._stats = {
            "packets": 0,
            "bytes": 0,
            "frames": 0,
            "dropped": 0,
            "late": 0,
            "restarts": 0,
            "src": None,
            "last_rx": 0.0,
            "last_frame": 0.0,
        }

    # ── 对外状态 ──
    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._stats)

    @property
    def last_rx(self) -> float:
        with self._lock:
            return self._stats["last_rx"]

    # ── 线程主体 ──
    def run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Windows 上 SO_REUSEADDR 会让冲突绑定"成功"却收不到包，故不启用
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        except OSError:
            pass
        try:
            sock.bind(("0.0.0.0", self.port))
        except OSError as e:
            self.bind_error = f"视频端口 {self.port} 监听失败（可能被其它程序占用）"
            log.error("%s: %s", self.bind_error, e)
            self.bound.set()
            try:
                sock.close()
            except OSError:
                pass
            return
        sock.settimeout(0.5)
        self._sock = sock
        self.bound.set()
        log.info("视频接收已启动（UDP %s）", self.port)

        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                # 无包到达时也要清理等不齐的残缺帧，否则推流中断会残留分片
                self._sweep(time.time())
                continue
            except OSError:
                break
            try:
                self._handle(data, addr)
            except Exception as e:  # noqa: BLE001 - 坏包不得杀死接收线程
                log.warning("处理视频包失败: %s", e)

        try:
            sock.close()
        except OSError:
            pass
        self._sock = None

    def _sweep(self, now: float) -> None:
        """清理超时未凑齐的残缺帧（只在接收线程调用）。"""
        stale = [
            fn for fn, meta in self._meta.items()
            if now - meta["first"] > MAX_PENDING
            and len(self._buffers.get(fn, {})) < meta["total"]
        ]
        for fn in stale:
            self._buffers.pop(fn, None)
            self._meta.pop(fn, None)
            with self._lock:
                self._stats["dropped"] += 1

    def reset_stream(self, reason: str = "") -> None:
        """请求重置重组状态（线程安全；由接收线程在下一个包/下一轮循环处理）。

        用于：收到 HELLO（平板开始新会话）、短会话重启等场景。
        """
        self._reset_event.set()

    def _handle(self, data: bytes, addr) -> None:
        if len(data) < HEADER_LEN or data[:4] != MAGIC:
            return
        frame_no, idx, total, _ts = struct.unpack_from("<IHHd", data, 4)
        if total == 0 or idx >= total:
            return
        payload = data[HEADER_LEN:]
        now = time.time()
        ip = addr[0]

        with self._lock:
            prev_rx = self._stats["last_rx"]
            prev_src = self._stats["src"]
            self._stats["packets"] += 1
            self._stats["bytes"] += len(data)
            self._stats["src"] = ip
            self._stats["last_rx"] = now

        # ── 判断是否需要重置重组状态 ──
        # 1) 收到 HELLO（平板开始新会话）
        # 2) 推流端 IP 变化
        # 3) 帧号大幅回退（> RESTART_GAP）
        # 4) 空闲一段时间后帧号回退（短会话重启：上次只推到 0..29，新会话又从 0 开始）
        reset_reason = None
        if self._reset_event.is_set():
            self._reset_event.clear()
            reset_reason = "收到 HELLO"
        elif prev_src is not None and prev_src != ip:
            reset_reason = "推流端 IP 变化"
        elif frame_no < self._last_completed:
            if self._last_completed - frame_no > RESTART_GAP:
                reset_reason = "帧号大幅回退"
            elif prev_rx > 0 and now - prev_rx > IDLE_GAP:
                reset_reason = "空闲后帧号回退"
            else:
                with self._lock:
                    self._stats["late"] += 1
                return

        if reset_reason is not None:
            self._buffers.clear()
            self._meta.clear()
            self._last_completed = -1
            with self._lock:
                self._stats["restarts"] += 1
            log.info("重置重组状态（%s）", reset_reason)

        buf = self._buffers.get(frame_no)
        if buf is None:
            buf = {}
            self._buffers[frame_no] = buf
            self._meta[frame_no] = {"total": total, "first": now}

        buf[idx] = payload

        if len(buf) == total:
            au = b"".join(buf[i] for i in range(total))
            del self._buffers[frame_no]
            self._meta.pop(frame_no, None)
            self._last_completed = frame_no
            with self._lock:
                self._stats["frames"] += 1
                self._stats["last_frame"] = now
            # 清理残留
            stale = [k for k in self._buffers if k < frame_no - CLEANUP_AGE]
            for k in stale:
                self._buffers.pop(k, None)
                self._meta.pop(k, None)
            try:
                self.on_au(au, addr[0])
            except Exception as e:  # noqa: BLE001
                log.warning("on_au 回调失败: %s", e)
        else:
            meta = self._meta.get(frame_no)
            if meta is not None and now - meta["first"] > MAX_PENDING:
                self._buffers.pop(frame_no, None)
                self._meta.pop(frame_no, None)
                with self._lock:
                    self._stats["dropped"] += 1

    def stop(self) -> None:
        self._stop_event.set()
