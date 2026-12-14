"""PC 端协议与核心逻辑自测（不依赖 pytest，直接运行）。

用法：
    python pc/tests/test_protocol.py
"""

from __future__ import annotations

import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wificam.decoder import H264Decoder, resize_bgr  # noqa: E402
from wificam.discovery import (  # noqa: E402
    DiscoveryServer,
    b64url_decode,
    b64url_encode,
)
from wificam.receiver import HEADER_LEN, MAGIC, VideoReceiver  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}" + (f"  ({extra})" if extra else ""))
    else:
        FAIL += 1
        print(f"  ❌ {name}" + (f"  ({extra})" if extra else ""))


def make_video_packet(frame_no: int, idx: int, total: int, payload: bytes) -> bytes:
    return MAGIC + struct.pack("<IHHd", frame_no, idx, total, time.time()) + payload


# ── 1. base64url ──────────────────────────────────────
def test_b64url() -> None:
    print("\n[1] base64url 编解码")
    for s in ["我的电脑", "HUAWEI MatePad", "A", "电脑 #1 (测试)", "a/b+c=d"]:
        enc = b64url_encode(s)
        check(f"往返: {s!r}", b64url_decode(enc) == s and "=" not in enc)
    check("非法输入返回 None", b64url_decode("!!!not-base64!!!") is None)


# ── 2. 发现服务 ───────────────────────────────────────
def test_discovery() -> None:
    print("\n[2] 发现服务（UDP 47812）")
    port = 47812
    hellos: list[tuple[str, str]] = []
    srv = DiscoveryServer(lambda: "测试电脑", video_port=47800,
                          on_hello=lambda n, ip: hellos.append((n, ip)), port=port)
    srv.start()
    time.sleep(0.3)

    c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    c.settimeout(1.5)

    # 正常 DISCOVER
    c.sendto(b"WBD2 DISCOVER a1b2c3d4\n", ("127.0.0.1", port))
    data, _ = c.recvfrom(512)
    parts = data.decode().strip().split()
    check("回复格式 WBD2 PC", len(parts) == 6 and parts[0] == "WBD2" and parts[1] == "PC")
    check("reqId 回显", parts[2] == "a1b2c3d4")
    check("名称正确", b64url_decode(parts[3]) == "测试电脑")
    check("videoPort / proto", parts[4] == "47800" and parts[5] == "2")

    # 畸形包应被忽略（随后正常请求仍能收到回复）
    for bad in [b"hello\n", b"WBD2 DISCOVER\n", b"WBD2 DISCOVER zzzz\n",
                b"WBD2 PC a1b2c3d4 eA 47800 2\n", b"WBD2 DISCOVER a1b2c3d4 extra\n"]:
        c.sendto(bad, ("127.0.0.1", port))
    c.sendto(b"WBD2 DISCOVER 12345678\n", ("127.0.0.1", port))
    data2, _ = c.recvfrom(512)
    check("畸形包被忽略、后续正常", data2.decode().startswith("WBD2 PC 12345678 "))

    # HELLO
    c.sendto(f"WBD2 HELLO {b64url_encode('HUAWEI MatePad')}\n".encode(), ("127.0.0.1", port))
    time.sleep(0.3)
    check("HELLO 回调收到正确名称", hellos and hellos[0][0] == "HUAWEI MatePad",
          str(hellos[:1]))

    c.close()
    srv.stop()
    srv.join(timeout=2.0)  # 也验证 _stop 不再覆盖 Thread._stop
    check("发现线程可正常 join", not srv.is_alive())


# ── 3. 视频接收与重组 ─────────────────────────────────
def test_receiver() -> None:
    print("\n[3] 视频接收与分片重组（UDP 47813）")
    port = 47813
    got: list[tuple[bytes, str]] = []

    def on_au(au: bytes, ip: str) -> None:
        got.append((au, ip))

    rx = VideoReceiver(on_au, port=port)
    rx.start()
    time.sleep(0.3)

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(fn: int, chunks: list[bytes]) -> None:
        for i, ch in enumerate(chunks):
            s.sendto(make_video_packet(fn, i, len(chunks), ch), ("127.0.0.1", port))

    # 3.1 正常 3 分片，乱序到达
    send(0, [b"AAA", b"BBB", b"CCC"])  # 实际发送顺序是 0,1,2，再打乱一次
    s.sendto(make_video_packet(1, 2, 3, b"c2"), ("127.0.0.1", port))
    s.sendto(make_video_packet(1, 0, 3, b"c0"), ("127.0.0.1", port))
    s.sendto(make_video_packet(1, 1, 3, b"c1"), ("127.0.0.1", port))
    time.sleep(0.4)
    check("收到 2 帧", len(got) == 2, f"{len(got)}")
    check("帧 0 内容正确", got[0][0] == b"AAABBBCCC")
    check("帧 1 乱序重组正确", got[1][0] == b"c0c1c2")
    check("来源 IP 正确", got[0][1] == "127.0.0.1")

    # 3.2 迟到旧帧被丢弃
    send(0, [b"old"])
    time.sleep(0.25)
    snap = rx.snapshot()
    check("迟到帧计入 late", snap["late"] >= 1 and len(got) == 2, f"late={snap['late']}")

    # 3.3 帧号大幅回退 → 判定重启
    send(50, [b"X"])
    time.sleep(0.2)
    send(0, [b"new0"])  # 50 → 0 回退 > 30
    time.sleep(0.3)
    snap = rx.snapshot()
    check("检测到推流端重启", snap["restarts"] == 1, f"restarts={snap['restarts']}")
    check("重启后的帧被接收", got[-1][0] == b"new0")

    # 3.4 缺片超时丢弃（帧 2 声明 2 片但只发 1 片，1.3 秒后应计 dropped）
    s.sendto(make_video_packet(2, 0, 2, b"only-one"), ("127.0.0.1", port))
    time.sleep(1.4)
    snap = rx.snapshot()
    check("缺片帧超时丢弃", snap["dropped"] >= 1, f"dropped={snap['dropped']}")

    # 3.5 短会话重启：帧号只到 5，随后新会话从 0 开始
    #   (a) 收到 HELLO → reset_stream 后可立即恢复
    for i in range(6):
        send(i, [bytes([i])])
    time.sleep(0.2)
    n0 = len(got)
    rx.reset_stream("HELLO")
    time.sleep(0.1)
    send(0, [b"n0"])
    send(1, [b"n1"])
    time.sleep(0.3)
    check("HELLO 重置后短会话恢复", len(got) == n0 + 2 and got[-1][0] == b"n1",
          f"got={len(got)} expect={n0 + 2}")

    #   (b) 无 HELLO：空闲超过 IDLE_GAP 后帧号回退也视为新会话
    for i in range(10):
        send(i, [bytes([i])])
    time.sleep(0.3)
    n1 = len(got)
    time.sleep(1.8)          # 超过 IDLE_GAP(1.5s)
    send(0, [b"m0"])
    send(1, [b"m1"])
    time.sleep(0.3)
    check("空闲后帧号回退可恢复", len(got) == n1 + 2 and got[-1][0] == b"m1",
          f"got={len(got)} expect={n1 + 2}")

    s.close()
    rx.stop()
    rx.join(timeout=2.0)
    check("接收线程可正常 join", not rx.is_alive())


# ── 4. 解码器辅助函数 ─────────────────────────────────
def test_decoder_helpers() -> None:
    print("\n[4] 解码器辅助逻辑")
    sps_au = b"\x00\x00\x00\x01\x67\x42\x00\x1f" + b"\x00\x00\x00\x01\x68\xce"
    p_au = b"\x00\x00\x00\x01\x61\xe0\x12\x34"
    check("识别含 SPS 的访问单元", H264Decoder._contains_sps(sps_au) is True)
    check("识别不含 SPS 的 P 帧", H264Decoder._contains_sps(p_au) is False)

    import numpy as np

    small = np.zeros((720, 1280, 3), dtype=np.uint8)
    out = resize_bgr(small, 1920, 1080)
    check("720p → 1080p 缩放", out.shape == (1080, 1920, 3), str(out.shape))
    same = resize_bgr(out, 1920, 1080)
    check("尺寸相同不重复缩放", same is out)


def main() -> int:
    print("=" * 60)
    print("  WiFi 摄像头 · PC 端协议自测")
    print("=" * 60)
    test_b64url()
    test_discovery()
    test_receiver()
    test_decoder_helpers()
    print("\n" + "=" * 60)
    print(f"  通过 {PASS} 项，失败 {FAIL} 项")
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
