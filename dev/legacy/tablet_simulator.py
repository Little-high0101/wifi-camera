#!/usr/bin/env python3
"""
WiFi 桥接 · 平板端模拟器（测试用）
==================================
在没有 Android 工程、或想先验证「网络链路 + 接收端」时使用。
它用合成的测试图案（带时间戳和帧号）模拟平板摄像头，通过 UDP 发给笔记本，
验证：UDP 通路、分片重组、解码显示、虚拟摄像头接入。

用法（笔记本上两个终端）：
    终端1: python pc_receiver.py             # 只看包
    终端2: python tablet_simulator.py 100.72.25.6   # 发流

或者它也可以单独发到局域网任何一台机器。
"""

import socket
import struct
import time
import sys
import math
import io

UDP_PORT = 47800
WIDTH, HEIGHT = 1280, 720
FPS = 30
CHUNK = 1200          # 每个 UDP 包有效载荷（避免 IP 分片）
MAGIC = b"WBR1"       # WiFi BRidge v1

try:
    from PIL import Image, ImageDraw
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def make_test_frame(frame_no: int, ts: float) -> bytes:
    """生成一帧测试图案，返回 JPEG 字节。"""
    if not HAS_PIL:
        raise RuntimeError("需要 Pillow：pip install pillow")

    img = Image.new("RGB", (WIDTH, HEIGHT), (18, 24, 38))
    d = ImageDraw.Draw(img)

    # 网格
    for x in range(0, WIDTH, 80):
        d.line([(x, 0), (x, HEIGHT)], fill=(30, 40, 60), width=1)
    for y in range(0, HEIGHT, 80):
        d.line([(0, y), (WIDTH, y)], fill=(30, 40, 60), width=1)

    # 移动的圆（制造运动感，便于人眼观察延迟/卡顿）
    cx = int(WIDTH / 2 + math.cos(frame_no * 0.08) * 300)
    cy = int(HEIGHT / 2 + math.sin(frame_no * 0.12) * 180)
    for r in range(90, 10, -10):
        c = int(255 * r / 90)
        d.ellipse([cx - r, cy - r, cx + r, cy + r],
                  fill=(30 + c // 3, 90 + c // 4, 30 + c // 2))

    # 中心十字
    d.line([(WIDTH//2 - 60, HEIGHT//2), (WIDTH//2 + 60, HEIGHT//2)], fill=(255, 255, 255), width=3)
    d.line([(WIDTH//2, HEIGHT//2 - 60), (WIDTH//2, HEIGHT//2 + 60)], fill=(255, 255, 255), width=3)

    # 文本信息
    d.text((40, 40), "WiFi Bridge · TEST PATTERN", fill=(255, 255, 255))
    d.text((40, 80), f"Frame #{frame_no}", fill=(120, 220, 255))
    d.text((40, 110), f"Time {time.strftime('%H:%M:%S')}.{int((ts % 1) * 1000):03d}", fill=(120, 220, 255))
    d.text((40, 140), f"{WIDTH}x{HEIGHT} @ {FPS}fps", fill=(180, 180, 180))

    # 四角标记
    for (px, py) in [(20, 20), (WIDTH-20, 20), (20, HEIGHT-20), (WIDTH-20, HEIGHT-20)]:
        d.ellipse([px-8, py-8, px+8, py+8], fill=(255, 80, 80))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def send_stream(target_ip: str, target_port: int, seconds: float = 30):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)

    print(f"→ 目标 {target_ip}:{target_port}")
    print(f"→ {WIDTH}x{HEIGHT} @ {FPS}fps，每包 {CHUNK} 字节，持续 {seconds}s")
    print("按 Ctrl+C 提前停止\n")

    frame_no = 0
    total_bytes = 0
    start = time.time()
    next_frame_time = start

    try:
        while time.time() - start < seconds:
            now = time.time()
            jpeg = make_test_frame(frame_no, now)

            # 分片：头部 = MAGIC(4) + frame_no(4) + chunk_idx(2) + chunk_total(2) + ts(8)
            total_chunks = (len(jpeg) + CHUNK - 1) // CHUNK
            ts = struct.pack("<d", now)

            for idx in range(total_chunks):
                payload = jpeg[idx * CHUNK:(idx + 1) * CHUNK]
                header = MAGIC + struct.pack("<IHH", frame_no, idx, total_chunks) + ts
                sock.sendto(header + payload, (target_ip, target_port))
                total_bytes += len(header) + len(payload)

            elapsed = time.time() - start
            if frame_no % 15 == 0:
                kbps = total_bytes * 8 / max(elapsed, 0.001) / 1000
                print(f"  帧 {frame_no:5d} | {len(jpeg):6d} 字节 | {total_chunks:2d} 片 | "
                      f"累计 {total_bytes/1024/1024:.2f} MB | {kbps:.0f} kbps", end="\r")
            frame_no += 1

            # 帧率控制
            next_frame_time += 1.0 / FPS
            sleep = next_frame_time - time.time()
            if sleep > 0:
                time.sleep(sleep)

    except KeyboardInterrupt:
        print("\n已手动停止。")
    finally:
        elapsed = time.time() - start
        sock.close()
        print(f"\n\n发送完成：{frame_no} 帧 / {total_bytes/1024/1024:.2f} MB / {elapsed:.1f}s "
              f"（平均 {frame_no/max(elapsed,0.001):.1f} fps, "
              f"{total_bytes*8/max(elapsed,0.001)/1e6:.2f} Mbps）")


if __name__ == "__main__":
    if not HAS_PIL:
        print("缺少 Pillow，正在提示安装：pip install pillow")
        sys.exit(1)
    ip = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else UDP_PORT
    dur = float(sys.argv[3]) if len(sys.argv) > 3 else 30
    send_stream(ip, port, dur)
