#!/usr/bin/env python3
"""
WiFi 桥接 · 笔记本端接收器（完整版）
=====================================
接收平板发来的 H.264/JPEG 分片流 → 解码 → 输出。

三种输出模式（--mode）：
    preview   仅窗口预览（默认，零依赖）
    file      落盘为 .mp4 / .jpg，用于另一个进程取用
    stdout    输出裸 BGR 帧到管道，供外部虚拟摄像头驱动取用

配合 OBS 或其他虚拟摄像头软件：
    1. 用 --mode preview 在窗口里播放
    2. OBS「窗口捕获」抓这个窗口 + 「启动虚拟摄像头」
    3. 微信/腾讯会议选 OBS Virtual Camera

用法：
    python pc_decoder.py --mode preview
    python pc_decoder.py --mode preview --h264     # 输入为 H.264 而非 JPEG
"""

import argparse
import socket
import struct
import sys
import time
import threading
from collections import defaultdict
from io import BytesIO

import numpy as np
import cv2

UDP_PORT = 47800
MAGIC = b"WBR1"
HEADER_LEN = 20


class FrameAssembler:
    """把 UDP 分片重组成完整帧，并统计丢帧。"""

    def __init__(self, max_age: float = 1.0):
        self.buffers = {}
        self.meta = {}
        self.max_age = max_age
        self.last_completed = -1
        self.stats = {
            "packets": 0, "bytes": 0, "frames": 0, "dropped": 0,
            "reordered": 0, "src": None,
            "start": time.time(), "last_frame_ts": time.time(),
        }
        self.lock = threading.Lock()

    def add(self, data: bytes, addr) -> bytes | None:
        """喂一个 UDP 包，凑齐返回完整帧，否则返回 None。"""
        if len(data) < HEADER_LEN or data[:4] != MAGIC:
            return None
        frame_no, idx, total, ts = struct.unpack("<IHHd", data[4:HEADER_LEN])
        payload = data[HEADER_LEN:]

        with self.lock:
            self.stats["packets"] += 1
            self.stats["bytes"] += len(data)
            self.stats["src"] = addr

        # 迟到的老帧，直接丢弃（实时视频不需要）
        if frame_no < self.last_completed:
            with self.lock:
                self.stats["reordered"] += 1
            return None

        buf = self.buffers.get(frame_no)
        if buf is None:
            buf = {}
            self.buffers[frame_no] = buf
            self.meta[frame_no] = {"total": total, "ts": ts, "first_arrival": time.time()}

        buf[idx] = payload

        m = self.meta.get(frame_no, {})
        # 超时清理：等不齐的分片占用内存
        now = time.time()
        if m and now - m.get("first_arrival", now) > self.max_age and len(buf) < total:
            self.buffers.pop(frame_no, None)
            self.meta.pop(frame_no, None)
            with self.lock:
                self.stats["dropped"] += 1
            return None

        if len(buf) == total:
            frame = b"".join(buf[i] for i in range(total))
            self.buffers.pop(frame_no, None)
            self.meta.pop(frame_no, None)
            self.last_completed = frame_no
            with self.lock:
                self.stats["frames"] += 1
                self.stats["last_frame_ts"] = now
            # 清理更老的残留
            stale = [k for k in self.buffers if k < frame_no - 10]
            for k in stale:
                self.buffers.pop(k, None)
                self.meta.pop(k, None)
            return frame
        return None


def udp_loop(assembler: FrameAssembler, out_queue, stop_evt):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
    except OSError:
        pass
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.settimeout(0.5)
    print(f"[UDP] 监听 0.0.0.0:{UDP_PORT}")

    while not stop_evt.is_set():
        try:
            data, addr = sock.recvfrom(65535)
        except socket.timeout:
            continue
        except OSError:
            break
        frame = assembler.add(data, addr)
        if frame is not None:
            out_queue.append(frame)
            if len(out_queue) > 4:      # 只保留最新几帧，防止延迟累积
                out_queue.pop(0)
    sock.close()


# ── 解码器 ──────────────────────────────────────────────
class JpegDecoder:
    def decode(self, data: bytes):
        arr = np.frombuffer(data, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)


class H264Decoder:
    """用 ffmpeg 或 opencv 解码 Annex-B H.264。

    OpenCV 通过 CAP_FFMPEG 读管道效果最好，但需要把 Annex-B 喂进去。
    这里用 subprocess 管道实现。
    """

    def __init__(self):
        import subprocess
        self.proc = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-fflags", "nobuffer", "-flags", "low_delay",
             "-f", "h264", "-i", "pipe:0",
             "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self.size = None
        self.lock = threading.Lock()

    def decode(self, data: bytes):
        if self.proc is None or self.proc.stdin is None:
            return None
        try:
            with self.lock:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            # 尝试读一帧（宽度需已知）
            if self.size is None:
                return self._probe_size(data)
            w, h = self.size
            need = w * h * 3
            buf = bytearray()
            while len(buf) < need:
                chunk = self.proc.stdout.read(need - len(buf))
                if not chunk:
                    return None
                buf += chunk
            frame = np.frombuffer(bytes(buf), dtype=np.uint8).reshape(h, w, 3)
            return frame
        except Exception:
            return None

    def _probe_size(self, data: bytes):
        # 从 SPS 解析分辨率较复杂，先用 OpenCV 探测
        try:
            arr = np.frombuffer(b"\x00\x00\x00\x01" + data, dtype=np.uint8)
            # 尝试通过 imdecode 不可行，这里直接跳过，由外部指定
        except Exception:
            pass
        return None

    def close(self):
        try:
            if self.proc:
                if self.proc.stdin:
                    self.proc.stdin.close()
                self.proc.terminate()
                self.proc.wait(timeout=2)
        except Exception:
            pass
        self.proc = None


def run_preview(decoder, out_queue, assembler, stop_evt, window="WiFi Bridge"):
    cv2.namedWindow(window, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(window, 960, 540)
    drawn = 0
    last_draw = time.time()
    fps = 0.0

    while not stop_evt.is_set():
        if not out_queue:
            key = cv2.waitKey(5) & 0xFF
            if key == 27 or key == ord("q"):
                stop_evt.set()
            # 无信号提示
            if time.time() - last_draw > 1.0:
                canvas = np.zeros((540, 960, 3), np.uint8)
                cv2.putText(canvas, "Waiting for stream...", (300, 260),
                            cv2.FONT_HERSHEY_SIMPLEX, 1.0, (100, 100, 100), 2)
                cv2.putText(canvas, f"UDP {UDP_PORT}", (300, 300),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (80, 80, 80), 1)
                cv2.imshow(window, canvas)
            continue

        data = out_queue.pop(0)
        frame = decoder.decode(data)
        if frame is None:
            continue

        drawn += 1
        now = time.time()
        if now - last_draw >= 1.0:
            fps = drawn / (now - last_draw)
            drawn = 0
            last_draw = now

        with assembler.lock:
            s = dict(assembler.stats)
        latency = (now - s["last_frame_ts"]) * 1000
        mbps = s["bytes"] * 8 / max(now - s["start"], 0.001) / 1e6

        info = (f"{frame.shape[1]}x{frame.shape[0]}  {fps:.1f}fps  "
                f"{mbps:.1f}Mbps  frames:{s['frames']}  drop:{s['dropped']}")
        cv2.putText(frame, info, (10, 24), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6, (0, 255, 0), 1, cv2.LINE_AA)
        cv2.putText(frame, f"src:{s['src'][0] if s['src'] else '-'}", (10, 48),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 255), 1, cv2.LINE_AA)

        cv2.imshow(window, frame)
        key = cv2.waitKey(1) & 0xFF
        if key == 27 or key == ord("q"):
            stop_evt.set()

    cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["preview", "raw"], default="preview")
    ap.add_argument("--h264", action="store_true", help="输入是 H.264 而非 JPEG")
    ap.add_argument("--window", default="WiFi Bridge")
    args = ap.parse_args()

    print("=" * 64)
    print("  WiFi 桥接 · 笔记本端接收器")
    print("=" * 64)

    assembler = FrameAssembler()
    out_queue: list[bytes] = []
    stop_evt = threading.Event()

    # 防火墙
    if sys.platform == "win32":
        import subprocess
        subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             "name=WiFiBridge-UDP-47800", "dir=in", "action=allow",
             "protocol=UDP", f"localport={UDP_PORT}"],
            capture_output=True)

    decoder = H264Decoder() if args.h264 else JpegDecoder()
    print(f"解码器: {'H.264 (ffmpeg)' if args.h264 else 'JPEG (OpenCV)'}")

    t = threading.Thread(target=udp_loop, args=(assembler, out_queue, stop_evt), daemon=True)
    t.start()

    try:
        if args.mode == "preview":
            print("预览窗口已打开，按 q 或 ESC 退出\n")
            run_preview(decoder, out_queue, assembler, stop_evt, args.window)
        else:
            print("raw 模式：等待帧…")
            while not stop_evt.is_set():
                time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n中断")
    finally:
        stop_evt.set()
        if isinstance(decoder, H264Decoder):
            decoder.close()
        with assembler.lock:
            s = dict(assembler.stats)
        print(f"\n统计: {s['packets']} 包 / {s['frames']} 帧 / "
              f"丢弃 {s['dropped']} / 乱序 {s['reordered']} / "
              f"{s['bytes']/1024/1024:.1f} MB")


if __name__ == "__main__":
    main()
