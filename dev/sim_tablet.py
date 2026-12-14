"""模拟平板：验证 PC 端的发现应答与视频接收（无需真机）。

流程：
1. 广播/单播 DISCOVER → 收集 PC 回复；
2. 向选中的 PC 发 HELLO；
3. 用 ffmpeg 生成带 AUD 的 H.264 测试流，按访问单元切分后经 UDP 47800 发送。

用法：
    python dev/sim_tablet.py              # 自动发现并推流 15 秒
    python dev/sim_tablet.py --no-disc    # 跳过发现，直接推给 127.0.0.1
    python dev/sim_tablet.py --seconds 30
"""

from __future__ import annotations

import argparse
import base64
import io
import os
import random
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass

DISCOVERY_PORT = 47802
VIDEO_PORT = 47800
MAGIC = b"WBR1"
HEADER_LEN = 20
CHUNK = 1200
FPS = 30
WIDTH, HEIGHT = 1280, 720
TABLET_NAME = "模拟平板"


def b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def discover(timeout: float = 3.0) -> list[tuple[str, int, str]]:
    """广播 DISCOVER，返回 [(ip, videoPort, name)]。"""
    req = f"{random.randint(0, 0xFFFFFFFF):08x}"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.5)
    found: dict[str, tuple[int, str]] = {}

    # 广播地址 + 本机回环（便于同机测试）
    targets = {"255.255.255.255", "127.0.0.1"}
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127."):
                continue
            parts = ip.split(".")
            targets.add(".".join(parts[:3] + ["255"]))
    except Exception:
        pass

    deadline = time.time() + timeout
    while time.time() < deadline:
        for t in targets:
            try:
                sock.sendto(f"WBD2 DISCOVER {req}\n".encode("ascii"),
                            (t, DISCOVERY_PORT))
            except OSError:
                pass

        t_end = time.time() + 0.7
        while time.time() < t_end:
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                break
            except OSError:
                break
            parts = data.decode("utf-8", errors="replace").strip().split()
            if len(parts) != 6 or parts[0] != "WBD2" or parts[1] != "PC":
                continue
            if parts[2] != req or parts[5] != "2":
                continue
            try:
                name = base64.urlsafe_b64decode(parts[3] + "=" * (-len(parts[3]) % 4)).decode("utf-8")
                vport = int(parts[4])
            except Exception:
                continue
            found[addr[0]] = (vport, name)
        if found:
            break

    sock.close()
    return [(ip, vp, name) for ip, (vp, name) in found.items()]


def gen_h264(path: str, seconds: int) -> None:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={WIDTH}x{HEIGHT}:rate={FPS}",
        "-t", str(seconds),
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-b:v", "3M", "-g", "60",
        "-x264opts", "aud=1:repeat-headers=1",
        "-bsf:v", "h264_mp4toannexb",
        "-f", "h264", path,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"ffmpeg 生成失败: {r.stderr[:300]}")


def split_access_units(path: str) -> list[bytes]:
    data = Path(path).read_bytes()
    starts = []
    i = 0
    while i < len(data) - 3:
        if data[i] == 0 and data[i + 1] == 0:
            if data[i + 2] == 1:
                starts.append((i, 3))
                i += 3
                continue
            if data[i + 2] == 0 and i + 3 < len(data) and data[i + 3] == 1:
                starts.append((i, 4))
                i += 4
                continue
        i += 1
    aus = []
    cur = None
    for pos, sc in starts:
        nal_type = data[pos + sc] & 0x1F
        if nal_type == 9:  # AUD 开始新访问单元
            if cur is not None:
                aus.append(data[cur:pos])
            cur = pos
    if cur is not None:
        aus.append(data[cur:])
    return aus or [data]


def stream(dest_ip: str, video_port: int, aus: list[bytes], seconds: float,
           send_hello: bool = True) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)

    if send_hello:
        hello = f"WBD2 HELLO {b64url(TABLET_NAME)}\n".encode("ascii")
        try:
            sock.sendto(hello, (dest_ip, DISCOVERY_PORT))
        except OSError:
            pass

    frame_no = 0
    total_bytes = 0
    t0 = time.time()
    next_t = t0
    while time.time() - t0 < seconds:
        au = aus[frame_no % len(aus)]
        total = (len(au) + CHUNK - 1) // CHUNK
        ts = time.time()
        for idx in range(total):
            payload = au[idx * CHUNK:(idx + 1) * CHUNK]
            header = MAGIC + struct.pack("<IHHd", frame_no & 0xFFFFFFFF, idx, total, ts)
            sock.sendto(header + payload, (dest_ip, video_port))
            total_bytes += len(header) + len(payload)
        frame_no += 1
        next_t += 1.0 / FPS
        sleep = next_t - time.time()
        if sleep > 0:
            time.sleep(sleep)

    sock.close()
    el = time.time() - t0
    print(f"推流结束: {frame_no} 帧 / {total_bytes/1024/1024:.2f} MB / "
          f"{el:.1f}s / {frame_no/el:.1f} fps")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=15)
    ap.add_argument("--no-disc", action="store_true", help="不发现，直接推给 127.0.0.1")
    ap.add_argument("--ip", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=VIDEO_PORT)
    ap.add_argument("--no-hello", action="store_true")
    args = ap.parse_args()

    if args.no_disc:
        dest_ip, video_port = args.ip, args.port
        print(f"跳过发现，直接推流 → {dest_ip}:{video_port}")
    else:
        print("正在发现电脑…")
        pcs = discover()
        if not pcs:
            print("❌ 未发现任何电脑（检查 PC 端是否启动 / 防火墙 / 同一 WiFi）")
            sys.exit(1)
        for ip, vp, name in pcs:
            print(f"  发现: {name} ({ip}:{vp})")
        dest_ip, video_port, _ = pcs[0]

    with tempfile.TemporaryDirectory() as td:
        h264 = os.path.join(td, "test.h264")
        print("生成 H.264 测试流…")
        gen_h264(h264, max(int(args.seconds) + 1, 3))
        aus = split_access_units(h264)
        print(f"切分 {len(aus)} 个访问单元，开始推流 {args.seconds:.0f} 秒…")
        stream(dest_ip, video_port, aus, args.seconds,
               send_hello=not args.no_hello)


if __name__ == "__main__":
    main()
