"""应用编排：注册虚拟摄像头 → 启动发现/接收 → 解码 → 输出。"""

from __future__ import annotations

import ctypes
import logging
import socket
import threading
import time

from .decoder import H264Decoder, make_placeholder, resize_bgr
from .discovery import DiscoveryServer
from .paths import is_frozen, log_file, setup_logging
from .receiver import VideoReceiver
from .state import STATUS_RECEIVING, STATUS_WAITING, SharedState
from .vcam import VirtualCam, ensure_registered
from .version import VERSION

log = logging.getLogger("wificam")

IDLE_RESET_SECONDS = 3.0
PLACEHOLDER_INTERVAL = 0.25  # 无信号时约 4fps 推占位画面

_MUTEX_HANDLE = None


def acquire_single_instance() -> bool:
    """命名互斥量；返回 True 表示获得锁（首次启动）。"""
    global _MUTEX_HANDLE
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\WiFiCameraSingleInstance")
        if not handle:
            return True
        err = kernel32.GetLastError()
        _MUTEX_HANDLE = handle
        return err != 183  # ERROR_ALREADY_EXISTS
    except Exception:  # noqa: BLE001 - 非 Windows/异常时按可启动处理
        return True


class BridgeApp:
    def __init__(self, host_name: str | None = None, preview: bool = True) -> None:
        self.host_name = host_name or socket.gethostname() or "我的电脑"
        self.preview = preview
        self.state = SharedState()
        self.decoder = H264Decoder()
        self.vcam: VirtualCam | None = None
        self.receiver: VideoReceiver | None = None
        self.discovery: DiscoveryServer | None = None

        self._stop = threading.Event()
        self._au_lock = threading.Lock()
        self._latest_au = None
        self._au_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._names: dict[str, str] = {}
        self._placeholder = None
        self._vcam_errors = 0
        self._last_frame_ts = 0.0

    # ── 生命周期 ──
    def start(self) -> None:
        log.info("WiFi 摄像头 v%s 启动；本机名称: %s", VERSION, self.host_name)

        # 1) 虚拟摄像头
        ok, msg = ensure_registered()
        with self.state.lock:
            self.state.vcam_ok = ok
            if not ok:
                self.state.error = msg
        if ok:
            self.vcam = VirtualCam()
            try:
                device = self.vcam.open()
                with self.state.lock:
                    self.state.vcam_device = device
            except Exception as e:  # noqa: BLE001
                self.vcam = None
                with self.state.lock:
                    self.state.vcam_ok = False
                    self.state.error = f"虚拟摄像头启动失败：{e}"
                log.exception("虚拟摄像头启动失败")
        if not ok:
            log.error("虚拟摄像头不可用: %s", msg)

        # 2) 接收与发现
        self.receiver = VideoReceiver(self._on_au)
        self.receiver.start()
        self.discovery = DiscoveryServer(
            lambda: self.host_name, video_port=47800, on_hello=self._on_hello
        )
        self.discovery.start()

        # 等端口绑定结果（最多约 1 秒），失败要在界面上明确提示
        self.discovery.bound.wait(1.2)
        self.receiver.bound.wait(1.2)
        bind_errors = []
        if self.discovery.bind_error:
            bind_errors.append(self.discovery.bind_error)
        if self.receiver.bind_error:
            bind_errors.append(self.receiver.bind_error)
        if bind_errors:
            msg = "；".join(bind_errors)
            log.error("端口监听失败: %s", msg)
            with self.state.lock:
                if not self.state.error:
                    self.state.error = msg

        # 3) 解码/输出线程
        self._worker = threading.Thread(target=self._worker_loop, name="Worker", daemon=True)
        self._worker.start()

    def shutdown(self) -> None:
        if self._stop.is_set():
            return
        log.info("正在退出…")
        self._stop.set()
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery.join(timeout=1.0)
        if self.receiver is not None:
            self.receiver.stop()
            self.receiver.join(timeout=1.0)
        if self._worker is not None:
            self._worker.join(timeout=1.5)
        if self.vcam is not None:
            self.vcam.close()
            self.vcam = None
        log.info("已退出")

    # ── 回调 ──
    def _on_au(self, au: bytes, ip: str) -> None:
        with self._au_lock:
            self._latest_au = (au, ip)
        self._au_event.set()

    def _on_hello(self, name: str, ip: str) -> None:
        if len(self._names) > 32:
            self._names.clear()
        self._names[ip] = name
        # HELLO 表示平板开始了一次新的推流会话：让接收端重置重组状态，
        # 这样短会话重启（帧号只到 0..29 后又从 0 开始）也能立即恢复。
        if self.receiver is not None:
            self.receiver.reset_stream("收到 HELLO")
        with self.state.lock:
            if self.state.source_ip in ("", ip):
                self.state.device_name = name

    # ── 解码/输出线程 ──
    def _worker_loop(self) -> None:
        last_stat = time.time()
        last_frames = 0
        last_bytes = 0
        last_placeholder = 0.0

        while not self._stop.is_set():
            got = self._au_event.wait(0.05)
            if got:
                self._au_event.clear()
                with self._au_lock:
                    item, self._latest_au = self._latest_au, None
                if item is not None:
                    au, ip = item
                    self._process_au(au, ip)

            now = time.time()

            # 每秒更新一次统计
            if now - last_stat >= 1.0 and self.receiver is not None:
                snap = self.receiver.snapshot()
                dt = max(now - last_stat, 0.001)
                fps = (snap["frames"] - last_frames) / dt
                mbps = (snap["bytes"] - last_bytes) * 8 / dt / 1e6
                last_stat = now
                last_frames = snap["frames"]
                last_bytes = snap["bytes"]
                with self.state.lock:
                    self.state.fps = round(fps, 1)
                    self.state.mbps = round(mbps, 2)
                    self.state.frames = self.decoder.frames
                    self.state.dropped = snap["dropped"]
                    self.state.late = snap["late"]
                    if (self.state.status == STATUS_RECEIVING
                            and now - self._last_frame_ts > IDLE_RESET_SECONDS):
                        self.state.status = STATUS_WAITING
                        self.state.device_name = ""
                        self.state.source_ip = ""
                        self.state.fps = 0.0
                        self.state.mbps = 0.0
                        log.info("超过 %.0f 秒无画面，回到等待状态", IDLE_RESET_SECONDS)

            # 无信号时推占位画面，避免会议软件里显示黑屏/花屏
            if (self.vcam is not None
                    and now - self._last_frame_ts > 0.6
                    and now - last_placeholder > PLACEHOLDER_INTERVAL):
                try:
                    if self._placeholder is None:
                        self._placeholder = make_placeholder(
                            self.vcam.width, self.vcam.height,
                            "等待平板连接", "在平板上打开「WiFi 摄像头」并点一下本机名称",
                        )
                    self.vcam.send(self._placeholder)
                except Exception as e:  # noqa: BLE001
                    self._note_vcam_error("占位画面发送失败", e)
                last_placeholder = now

    def _process_au(self, au: bytes, ip: str) -> None:
        frame = self.decoder.decode(au)
        if frame is None:
            return

        now = time.time()
        self._last_frame_ts = now

        # 输出到虚拟摄像头（缩放到 1920×1080）
        if self.vcam is not None:
            try:
                scaled = resize_bgr(frame, self.vcam.width, self.vcam.height)
                self.vcam.send(scaled)
                self._vcam_errors = 0
            except Exception as e:  # noqa: BLE001
                self._note_vcam_error("虚拟摄像头送帧失败", e)

        # 更新状态 + 预览
        with self.state.lock:
            self.state.status = STATUS_RECEIVING
            self.state.source_ip = ip
            # 只信任该 IP 对应的 HELLO 名称，避免换设备时沿用旧名字
            self.state.device_name = self._names.get(ip) or ip
            if self.preview:
                self.state.preview_bgr = frame
                self.state.preview_seq += 1

    def _note_vcam_error(self, prefix: str, exc: Exception) -> None:
        self._vcam_errors += 1
        if self._vcam_errors == 1 or self._vcam_errors % 100 == 0:
            log.warning("%s: %s", prefix, exc)
        if self._vcam_errors == 30:
            with self.state.lock:
                self.state.vcam_ok = False
                self.state.error = f"{prefix}：{exc}"


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="WiFiCamera", description="把平板/手机变成电脑摄像头")
    ap.add_argument("--name", help="本机在平板上显示的名称（默认计算机名）")
    ap.add_argument("--no-preview", action="store_true", help="关闭预览（更省内存）")
    ap.add_argument("--headless", action="store_true", help="不显示界面（调试用）")
    ap.add_argument("--auto-exit", type=float, default=0, help="N 秒后自动退出（调试用）")
    ap.add_argument("--unregister", action="store_true", help="移除虚拟摄像头注册并退出")
    ap.add_argument("--debug", action="store_true", help="输出调试日志")
    args = ap.parse_args(argv)

    logger = setup_logging(debug=args.debug)

    if args.unregister:
        from .paths import unitycap_install_dir
        from .vcam import unregister

        errors = unregister()
        # 清理释放到本地的 DLL（失败不影响结果）
        try:
            d = unitycap_install_dir()
            for f in ("UnityCaptureFilter32.dll", "UnityCaptureFilter64.dll"):
                try:
                    (d / f).unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            try:
                d.rmdir()
            except OSError:
                pass
        except Exception:  # noqa: BLE001
            pass

        if errors == 0:
            logger.info("已移除虚拟摄像头注册")
            msg = "已移除虚拟摄像头注册。\n现在可以安全删除 WiFiCamera.exe。"
        else:
            logger.error("移除虚拟摄像头注册时有 %d 项失败", errors)
            msg = f"移除虚拟摄像头注册时有 {errors} 项失败。\n请重启后重试，或查看日志：\n{log_file()}"
        if not args.headless:
            try:
                import tkinter.messagebox as mb

                (mb.showinfo if errors == 0 else mb.showerror)("WiFi 摄像头", msg)
            except Exception:  # noqa: BLE001
                pass
        return 0 if errors == 0 else 1

    if not acquire_single_instance():
        logger.warning("已有实例在运行")
        if not args.headless:
            try:
                import tkinter.messagebox as mb

                mb.showinfo("WiFi 摄像头", "WiFi 摄像头已经在运行了。")
            except Exception:  # noqa: BLE001
                pass
        return 0

    app = BridgeApp(host_name=args.name, preview=not args.no_preview)

    try:
        app.start()
    except Exception as e:  # noqa: BLE001
        logger.exception("启动失败")
        if not args.headless:
            try:
                import tkinter.messagebox as mb

                mb.showerror("WiFi 摄像头", f"启动失败：\n{e}")
            except Exception:  # noqa: BLE001
                pass
        return 1

    if args.auto_exit > 0:
        def _auto_stop() -> None:
            time.sleep(args.auto_exit)
            app.shutdown()

        threading.Thread(target=_auto_stop, daemon=True).start()

    if args.headless:
        try:
            while not app._stop.is_set():  # noqa: SLF001
                time.sleep(0.5)
                snap = app.state.snapshot()
                logger.info(
                    "状态=%s 设备=%s fps=%.1f mbps=%.2f 解码=%d 丢=%d 迟到=%d 重启=%d vcam=%s err=%s",
                    snap["status"], snap["device_name"] or "-", snap["fps"],
                    snap["mbps"], snap["frames"], snap["dropped"], snap["late"],
                    app.receiver.snapshot()["restarts"] if app.receiver else 0,
                    snap["vcam_ok"], snap["error"] or "-",
                )
        except KeyboardInterrupt:
            pass
        finally:
            app.shutdown()
        return 0

    # GUI 模式
    from .gui import BridgeGUI

    gui = BridgeGUI(app)
    try:
        gui.run()
    finally:
        app.shutdown()
    return 0
