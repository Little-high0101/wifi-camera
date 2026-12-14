#!/usr/bin/env python3
"""
WiFi 桥接连通性验证 - 笔记本端接收器
====================================
用途：验证华为平板（鸿蒙4.2）能否通过局域网把 UDP 数据送到笔记本。
同时监听 TCP，方便平板端做端口探测。

用法：
    python pc_receiver.py

然后在平板上运行配套的探测工具（或浏览器/App），观察本窗口输出。
"""

import socket
import threading
import time
import sys

UDP_PORT = 47800
TCP_PORT = 47801

# ── 统计 ──────────────────────────────────────────────
stats = {"packets": 0, "bytes": 0, "first_src": None, "last_time": None}
lock = threading.Lock()


def udp_listener():
    """监听 UDP 数据包，统计来自平板的流量。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.settimeout(1.0)
    print(f"[UDP] 正在监听 0.0.0.0:{UDP_PORT} ...")
    while True:
        try:
            data, addr = sock.recvfrom(65535)
            with lock:
                stats["packets"] += 1
                stats["bytes"] += len(data)
                stats["first_src"] = addr
                stats["last_time"] = time.time()
            preview = data[:60].decode("utf-8", errors="replace")
            print(f"[UDP] ← {addr[0]}:{addr[1]}  {len(data)} 字节  | {preview}")
            # 回一个 ACK，证明双向可达
            sock.sendto(b"ACK_FROM_PC", addr)
        except socket.timeout:
            continue
        except OSError as e:
            print(f"[UDP] 错误: {e}")
            break


def tcp_listener():
    """监听 TCP，用于端口可达性探测。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", TCP_PORT))
    srv.listen(5)
    print(f"[TCP] 正在监听 0.0.0.0:{TCP_PORT} ...")
    while True:
        try:
            conn, addr = srv.accept()
            print(f"[TCP] ← 连接来自 {addr[0]}:{addr[1]}")
            try:
                conn.settimeout(3)
                msg = conn.recv(1024)
                if msg:
                    print(f"[TCP]    收到: {msg[:100]!r}")
                conn.sendall(b"TCP_OK_FROM_PC\n")
            except Exception as e:
                print(f"[TCP]    会话异常: {e}")
            finally:
                conn.close()
        except OSError as e:
            print(f"[TCP] 错误: {e}")
            break


def reporter():
    """每 5 秒打印一次汇总。"""
    last = (0, 0)
    while True:
        time.sleep(5)
        with lock:
            cur = (stats["packets"], stats["bytes"])
            src = stats["first_src"]
        if cur != last:
            print(f"\n━━━ 汇总：共 {cur[0]} 包 / {cur[1]} 字节，来源 {src} ━━━\n")
            last = cur


def show_local_ips():
    print("\n本机可能被平板访问到的地址：")
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            print(f"   → {info[4][0]}")
    except Exception:
        pass
    # 更可靠：通过连一个外部地址拿到本机出网 IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("100.72.140.102", 9))  # 不真正发包
        print(f"   → {s.getsockname()[0]}  （对平板方向的实际出口地址）")
        s.close()
    except Exception:
        pass
    print()


if __name__ == "__main__":
    print("=" * 60)
    print("  WiFi 桥接 · 笔记本端连通性接收器")
    print("=" * 60)
    show_local_ips()
    print(f"请确保 Windows 防火墙已放行 UDP {UDP_PORT} / TCP {TCP_PORT}")
    print("（本脚本会自动尝试添加防火墙规则，需要管理员权限）\n")
    if sys.platform == "win32":
        import subprocess
        for proto, port in (("UDP", UDP_PORT), ("TCP", TCP_PORT)):
            subprocess.run(
                ["netsh", "advfirewall", "firewall", "add", "rule",
                 f"name=WiFiBridge-{proto}-{port}", "dir=in", "action=allow",
                 f"protocol={proto}", f"localport={port}"],
                capture_output=True,
            )
        print("防火墙规则已配置。\n")

    threading.Thread(target=udp_listener, daemon=True).start()
    threading.Thread(target=tcp_listener, daemon=True).start()
    threading.Thread(target=reporter, daemon=True).start()

    print("按 Ctrl+C 退出\n")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n已退出。")
