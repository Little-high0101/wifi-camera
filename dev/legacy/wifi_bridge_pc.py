#!/usr/bin/env python3
"""
WiFi 桥接 · 笔记本端生产版接收器
==================================
接收华为平板（或模拟器）通过 UDP 发来的 H.264 视频流，
解码后送进虚拟摄像头，让微信 / 腾讯会议可以直接选中。

输出模式：
    vcam     推送到虚拟摄像头（需要 OBS Virtual Camera 或 Unity Capture 后端）
    preview  窗口预览（带延迟/帧率叠加）
    both     同时做上面两件事

用法：
    python wifi_bridge_pc.py --mode both
    python wifi_bridge_pc.py --mode vcam --size 1280x720

依赖：
    pip install av numpy opencv-python pyvirtualcam
    另需 OBS Studio（提供 OBS Virtual Camera 驱动）
"""

import argparse
import io
import socket
import struct
import sys
import threading
import time
from collections import OrderedDict

# Windows 控制台 UTF-8 修正
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass

import numpy as np

try:
    import av
except ImportError:
    print("缺少 PyAV：pip install av")
    sys.exit(1)

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False

UDP_PORT = 47800
MAGIC = b"WBR1"
HEADER_LEN = 20          # MAGIC(4) + frameNo(4) + idx(2) + total(2) + ts(8)


# ═══════════════════════════════════════════════════════════
#  1. 分片重组
# ═══════════════════════════════════════════════════════════
class FrameAssembler:
    """把 UDP 分片重组成完整的访问单元（一个 H.264 解码单元）。"""

    def __init__(self, max_pending: float = 0.8):
        self.buffers: dict[int, dict[int, bytes]] = {}
        self.meta: dict[int, dict] = {}
        self.max_pending = max_pending
        self.last_completed = -1
        self.lock = threading.Lock()
        self.stats = {
            "packets": 0, "bytes": 0, "frames": 0,
            "dropped": 0, "late": 0, "restarts": 0, "src": None,
            "start": time.time(), "fps_window": [],
        }

    def add(self, data: bytes, addr) -> bytes | None:
        if len(data) < HEADER_LEN or data[:4] != MAGIC:
            return None
        frame_no, idx, total, ts = struct.unpack("<IHHd", data[4:HEADER_LEN])
        payload = data[HEADER_LEN:]

        with self.lock:
            self.stats["packets"] += 1
            self.stats["bytes"] += len(data)
            self.stats["src"] = addr

        # 帧号回退处理：
        #  - 小幅回退（≤30）= 网络乱序，丢弃
        #  - 大幅回退 = 推流端重启（帧号从 0 重新开始），重置重组状态
        if frame_no < self.last_completed:
            if self.last_completed - frame_no > 30:
                self.buffers.clear()
                self.meta.clear()
                self.last_completed = -1
                with self.lock:
                    self.stats["restarts"] += 1
                print(f"  ⟳ 检测到推流端重启（帧号 {self.last_completed} → {frame_no}），"
                      f"已重置重组状态", flush=True)
            else:
                with self.lock:
                    self.stats["late"] += 1
                return None

        buf = self.buffers.get(frame_no)
        if buf is None:
            buf = {}
            self.buffers[frame_no] = buf
            self.meta[frame_no] = {"total": total, "ts": ts, "first": time.time()}

        buf[idx] = payload

        # 等不齐的分片超时清理，防止内存泄漏
        m = self.meta.get(frame_no)
        if m and len(buf) < total and time.time() - m["first"] > self.max_pending:
            self.buffers.pop(frame_no, None)
            self.meta.pop(frame_no, None)
            with self.lock:
                self.stats["dropped"] += 1
            return None

        if len(buf) == total:
            au = b"".join(buf[i] for i in range(total))
            self.buffers.pop(frame_no, None)
            self.meta.pop(frame_no, None)
            self.last_completed = frame_no
            now = time.time()
            with self.lock:
                self.stats["frames"] += 1
                self.stats["fps_window"].append(now)
                # 只保留最近 2 秒用于算帧率
                self.stats["fps_window"] = [
                    t for t in self.stats["fps_window"] if now - t < 2.0
                ]
            # 清理更老的残留
            for k in [k for k in self.buffers if k < frame_no - 20]:
                self.buffers.pop(k, None)
                self.meta.pop(k, None)
            return au
        return None

    def snapshot(self) -> dict:
        with self.lock:
            s = dict(self.stats)
            fw = s["fps_window"]
            s["fps"] = len(fw) / 2.0 if fw else 0.0
            s["mbps"] = (s["bytes"] * 8 / max(time.time() - s["start"], 0.001) / 1e6)
            s["fps_window"] = None
            return s


# ═══════════════════════════════════════════════════════════
#  2. H.264 解码（PyAV）
# ═══════════════════════════════════════════════════════════
class H264Decoder:
    """
    PyAV 解码 Annex-B H.264 访问单元。

    重要：平板端会在每个关键帧前补上 SPS/PPS（MediaCodec 本身只发一次）。
    这里检测到 SPS 就重建解码上下文 —— 这样即使中途加入、或前面丢包，
    也能在下一个关键帧（≤2 秒）立刻恢复解码。
    """

    def __init__(self):
        self.codec = av.CodecContext.create("h264", "r")
        self.frame_count = 0
        self.last_pts = None
        self._shape = None
        self.resets = 0

    @staticmethod
    def _contains_sps(au: bytes) -> bool:
        """扫描 Annex-B 起始码后的 NAL 头，判断是否含 SPS(type 7)。"""
        n = len(au)
        i = 0
        while i < n - 3:
            if au[i] == 0 and au[i + 1] == 0:
                if au[i + 2] == 1:
                    hdr = i + 3
                elif au[i + 2] == 0 and i + 3 < n and au[i + 3] == 1:
                    hdr = i + 4
                else:
                    i += 1
                    continue
                if hdr < n and (au[hdr] & 0x1F) == 7:
                    return True
                i = hdr + 1
            else:
                i += 1
        return False

    def decode(self, au: bytes):
        """返回 BGR ndarray 或 None（例如还在等 SPS/关键帧）。"""
        # 每个关键帧都带 SPS → 重建解码器，保证从干净状态开始
        if self._contains_sps(au):
            try:
                self.codec = av.CodecContext.create("h264", "r")
                self.resets += 1
            except Exception:
                pass

        try:
            packets = self.codec.parse(au)
            out = None
            for pkt in packets:
                try:
                    for frame in self.codec.decode(pkt):
                        img = frame.to_ndarray(format="bgr24")
                        self.frame_count += 1
                        self._shape = img.shape
                        self.last_pts = frame.pts
                        out = img
                except av.error.InvalidDataError:
                    continue
            return out
        except Exception:
            return None

    def shape(self):
        return self._shape


# ═══════════════════════════════════════════════════════════
#  3. 输出：虚拟摄像头
# ═══════════════════════════════════════════════════════════
class VirtualCamSink:
    """通过 pyvirtualcam 把帧送进系统虚拟摄像头。"""

    def __init__(self, width=1280, height=720, fps=30, backend=None):
        import pyvirtualcam
        self.width = width
        self.height = height
        self.fps = fps
        self.cam = None
        self.error = None

        print("正在连接虚拟摄像头后端…")
        # 先探测可用后端
        self._probe_backends()

        try:
            self.cam = pyvirtualcam.Camera(
                width=width, height=height, fps=fps,
                fmt=pyvirtualcam.PixelFormat.BGR,
                backend=backend,
                print_fps=False,
            )
            print(f"✅ 虚拟摄像头已启动: {self.cam.device}")
            print(f"   → 在微信/腾讯会议里选择「{self.cam.device}」")
        except Exception as e:
            self.error = str(e)
            print(f"❌ 虚拟摄像头启动失败: {e}")
            print("   需要先安装 OBS Studio（提供 OBS Virtual Camera 驱动）")
            raise

    @staticmethod
    def _probe_backends():
        try:
            import pyvirtualcam
            for b in ("obs", "unitycapture"):
                try:
                    info = pyvirtualcam.Camera.list_devices()
                    if info:
                        print(f"   检测到虚拟摄像头后端: {[d.name for d in info]}")
                        return
                except Exception:
                    pass
        except Exception:
            pass

    def send(self, bgr_frame):
        if self.cam is None:
            return
        if bgr_frame.shape[1] != self.width or bgr_frame.shape[0] != self.height:
            if HAS_CV2:
                bgr_frame = cv2.resize(bgr_frame, (self.width, self.height))
            else:
                return
        self.cam.send(bgr_frame)

    def close(self):
        if self.cam:
            self.cam.close()
            self.cam = None


# ═══════════════════════════════════════════════════════════
#  4. 主流程
# ═══════════════════════════════════════════════════════════
class BridgePC:
    def __init__(self, args):
        self.args = args
        self.assembler = FrameAssembler()
        self.decoder = H264Decoder()
        self.vcam: VirtualCamSink | None = None
        self.stop = threading.Event()
        self.frame_queue: list[bytes] = []
        self.queue_lock = threading.Lock()
        self.latency_ms = 0.0

    # ── UDP 接收线程 ──
    def udp_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        except OSError:
            pass
        sock.bind(("0.0.0.0", self.args.port))
        sock.settimeout(0.5)
        print(f"[UDP] 监听 0.0.0.0:{self.args.port}")

        while not self.stop.is_set():
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            au = self.assembler.add(data, addr)
            if au is not None:
                with self.queue_lock:
                    self.frame_queue.append(au)
                    # 只保留最近 3 个，防止延迟累积
                    if len(self.frame_queue) > 3:
                        self.frame_queue.pop(0)
        sock.close()

    # ── 解码/输出线程 ──
    def output_loop(self):
        window = "WiFi Bridge - Tablet Camera"
        if self.args.mode in ("preview", "both") and HAS_CV2:
            cv2.namedWindow(window, cv2.WINDOW_NORMAL)
            cv2.resizeWindow(window, 960, 540)

        last_stat = time.time()
        drawn = 0

        while not self.stop.is_set():
            au = None
            with self.queue_lock:
                if self.frame_queue:
                    au = self.frame_queue.pop(0)

            if au is None:
                if self.args.mode in ("preview", "both") and HAS_CV2:
                    key = cv2.waitKey(5) & 0xFF
                    if key in (27, ord("q")):
                        self.stop.set()
                        break
                else:
                    time.sleep(0.005)
                continue

            t_recv = time.time()
            img = self.decoder.decode(au)
            if img is None:
                continue

            self.latency_ms = (time.time() - t_recv) * 1000

            # 送虚拟摄像头
            if self.vcam is not None:
                self.vcam.send(img)

            # 预览窗口
            if self.args.mode in ("preview", "both") and HAS_CV2:
                drawn += 1
                now = time.time()
                if now - last_stat >= 1.0:
                    s = self.assembler.snapshot()
                    stat_text = (f"{img.shape[1]}x{img.shape[0]} "
                                 f"{s['fps']:.0f}fps {s['mbps']:.1f}Mbps "
                                 f"dec={self.decoder.frame_count} "
                                 f"drop={s['dropped']} "
                                 f"lat={self.latency_ms:.0f}ms")
                    last_stat = now
                    drawn = 0
                else:
                    s = None
                show = img.copy()
                if s is not None:
                    cv2.putText(show, stat_text, (10, 26),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 0), 2, cv2.LINE_AA)
                if s["src"] if s else True:
                    src = (s["src"][0] if s and s["src"] else "-")
                    cv2.putText(show, f"src {src}", (10, 52),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 255), 1, cv2.LINE_AA)
                cv2.imshow(window, show)
                key = cv2.waitKey(1) & 0xFF
                if key in (27, ord("q")):
                    self.stop.set()
                    break

        if HAS_CV2:
            try:
                cv2.destroyWindow(window)
            except Exception:
                pass

    # ── 状态监视线程 ──
    def monitor_loop(self):
        """每 2 秒打印一次实时状态，便于诊断平板是否在推流。"""
        last_frames = 0
        last_pkts = 0
        idle_ticks = 0
        while not self.stop.is_set():
            time.sleep(2.0)
            s = self.assembler.snapshot()
            frames = s["frames"]
            pkts = s["packets"]
            delta_f = frames - last_frames

            if pkts != last_pkts:
                src = s["src"][0] if s["src"] else "-"
                print(f"  [{time.strftime('%H:%M:%S')}] 来源 {src} | "
                      f"收包 {pkts} (+{pkts - last_pkts}) | "
                      f"帧 {frames} (+{delta_f}) | 解码 {self.decoder.frame_count} | "
                      f"{s['fps']:.0f}fps {s['mbps']:.1f}Mbps | "
                      f"丢 {s['dropped']} 迟到 {s['late']} 重启 {s['restarts']} | "
                      f"延迟 {self.latency_ms:.0f}ms", flush=True)
                idle_ticks = 0
            else:
                idle_ticks += 1
                if idle_ticks == 1 or idle_ticks % 15 == 0:
                    print(f"  [{time.strftime('%H:%M:%S')}] 等待推流中… "
                          f"（若平板已点「开始推流」，请检查 IP/防火墙/Wi-Fi）", flush=True)

            last_frames = frames
            last_pkts = pkts

    # ── 启动 ──
    def run(self):
        print("=" * 66)
        print("  WiFi 桥接 · 笔记本接收端  (平板摄像头 → 虚拟摄像头)")
        print("=" * 66)

        # 防火墙放行
        if sys.platform == "win32":
            import subprocess
            subprocess.run(
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 "name=WiFiBridge-UDP-47800", "dir=in", "action=allow",
                 "protocol=UDP", f"localport={self.args.port}"],
                capture_output=True)

        # 虚拟摄像头
        if self.args.mode in ("vcam", "both"):
            w, h = (int(x) for x in self.args.size.lower().split("x"))
            try:
                self.vcam = VirtualCamSink(w, h, self.args.fps, self.args.backend)
            except Exception:
                if self.args.mode == "vcam":
                    print("\n降级为 preview 模式。")
                    self.args.mode = "preview"
                self.vcam = None

        t_udp = threading.Thread(target=self.udp_loop, daemon=True)
        t_out = threading.Thread(target=self.output_loop, daemon=True)
        t_mon = threading.Thread(target=self.monitor_loop, daemon=True)
        t_udp.start()
        t_out.start()
        t_mon.start()

        print("\n等待平板推流…（按 Ctrl+C 退出）\n")
        try:
            while t_out.is_alive() and not self.stop.is_set():
                time.sleep(0.3)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop.set()
            time.sleep(0.2)
            if self.vcam:
                self.vcam.close()
            s = self.assembler.snapshot()
            print(f"\n统计: {s['packets']} 包 / {s['frames']} 帧 / "
                  f"解码 {self.decoder.frame_count} / 丢弃 {s['dropped']} / "
                  f"迟到 {s['late']} / {s['bytes']/1024/1024:.1f} MB")


def main():
    ap = argparse.ArgumentParser(description="WiFi 桥接笔记本接收端")
    ap.add_argument("--mode", choices=["vcam", "preview", "both"], default="both",
                    help="输出方式（默认 both）")
    ap.add_argument("--port", type=int, default=UDP_PORT)
    ap.add_argument("--size", default="1920x1080",
                    help="虚拟摄像头分辨率（UnityCapture 仅支持 1920x1080）")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--backend", default=None,
                    help="pyvirtualcam 后端：obs / unitycapture")
    args = ap.parse_args()
    BridgePC(args).run()


if __name__ == "__main__":
    main()
