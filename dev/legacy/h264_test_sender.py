"""
H.264 链路验证：用 ffmpeg 生成真实 H.264 流 → 按访问单元切分 → UDP 发送 → PC 解码。
"""
import sys, io, os
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import subprocess, socket, struct, time
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
H264_FILE = os.path.join(BASE, "_test.h264")
MAGIC = b"WBR1"
HEADER_LEN = 20
UDP_PORT = 47800
CHUNK = 1200


def gen_h264(seconds=6, w=1280, h=720, fps=30):
    """生成带 AUD（访问单元分隔符）的 Annex-B H.264 流。"""
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}",
        "-t", str(seconds),
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-b:v", "3M", "-g", "60",
        "-x264opts", "aud=1:repeat-headers=1",
        "-bsf:v", "h264_mp4toannexb",
        "-f", "h264", H264_FILE,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("ffmpeg 失败:", r.stderr[:500])
        sys.exit(1)
    size = os.path.getsize(H264_FILE)
    print(f"生成 H.264: {size/1024:.1f} KB ({seconds}s @ {w}x{h})")
    return H264_FILE


def split_access_units(path):
    """按 AUD (NAL type 9) 切分访问单元；若无 AUD 则按关键帧切分。"""
    with open(path, "rb") as f:
        data = f.read()

    # 找所有起始码位置
    starts = []
    i = 0
    while i < len(data) - 3:
        if data[i] == 0 and data[i+1] == 0:
            if data[i+2] == 1:
                starts.append((i, 3))
                i += 3
                continue
            if data[i+2] == 0 and i + 3 < len(data) and data[i+3] == 1:
                starts.append((i, 4))
                i += 4
                continue
        i += 1

    if not starts:
        return [data]

    # 每个 NAL 的 (start, header_end, nal_type)
    nals = []
    for idx, (pos, sc_len) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else len(data)
        nal_type = data[pos + sc_len] & 0x1F
        nals.append((pos, end, nal_type))

    # 按 AUD 分组
    aus = []
    cur = None
    cur_start = None
    for (pos, end, nal_type) in nals:
        if nal_type == 9:  # AUD = 新访问单元开始
            if cur_start is not None:
                aus.append(data[cur_start:pos])
            cur_start = pos
    if cur_start is not None:
        aus.append(data[cur_start:])

    if not aus:  # 没有 AUD，按关键帧切
        key_positions = [pos for (pos, end, t) in nals if t == 5]
        if key_positions:
            for k, kp in enumerate(key_positions):
                nxt = key_positions[k+1] if k+1 < len(key_positions) else len(data)
                aus.append(data[kp:nxt])
        else:
            aus = [data]

    return aus


def send_stream(target_ip, aus, fps=30, loop=2):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 21)
    addr = socket.inet_aton(target_ip)
    target = (target_ip, UDP_PORT)

    print(f"→ {target_ip}:{UDP_PORT}  共 {len(aus)} 个访问单元，循环 {loop} 遍")
    frame_no = 0
    pkts = 0
    total_bytes = 0
    t0 = time.time()
    next_t = t0

    for _ in range(loop):
        for au in aus:
            total = (len(au) + CHUNK - 1) // CHUNK
            now = time.time()
            for idx in range(total):
                start = idx * CHUNK
                payload = au[start:start + CHUNK]
                hdr = MAGIC + struct.pack("<IHHd", frame_no & 0xFFFFFFFF, idx, total, now)
                sock.sendto(hdr + payload, target)
                pkts += 1
                total_bytes += len(hdr) + len(payload)
            frame_no += 1
            next_t += 1.0 / fps
            sleep = next_t - time.time()
            if sleep > 0:
                time.sleep(sleep)
    el = time.time() - t0
    sock.close()
    print(f"发送完成: {frame_no} 帧 / {pkts} 包 / {total_bytes/1024/1024:.2f} MB / "
          f"{el:.1f}s / {frame_no/el:.1f}fps / {total_bytes*8/el/1e6:.2f} Mbps")
    return frame_no


if __name__ == "__main__":
    ip = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    secs = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    gen_h264(secs)
    aus = split_access_units(H264_FILE)
    sizes = [len(a) for a in aus]
    print(f"切分出 {len(aus)} 个访问单元, 大小 {min(sizes)}~{max(sizes)} 字节, 均值 {sum(sizes)//len(sizes)}")
    # 循环时长 ≈ secs
    loop = max(1, secs // max(1, len(aus) // 30))
    send_stream(ip, aus, loop=loop)
