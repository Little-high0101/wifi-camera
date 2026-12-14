"""设备发现：应答平板的 UDP 广播查询（端口 47802）。

协议见 docs/PROTOCOL.md：
    平板 → 广播  WBD2 DISCOVER <reqId>\\n
    电脑 → 单播  WBD2 PC <reqId> <nameB64> <videoPort> 2\\n
    平板 → 单播  WBD2 HELLO <nameB64>\\n
"""

from __future__ import annotations

import base64
import logging
import re
import socket
import sys
import threading

from .paths import is_frozen  # noqa: F401  (保持与包内约定一致)

log = logging.getLogger("wificam.discovery")

DISCOVERY_PORT = 47802
PROTO_VERSION = "2"
REQ_RE = re.compile(r"^[0-9a-f]{8}$")
MAX_PACKET = 512


def b64url_encode(text: str) -> str:
    raw = text.encode("utf-8", errors="replace")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> str | None:
    try:
        pad = "=" * (-len(text) % 4)
        raw = base64.urlsafe_b64decode(text + pad)
        out = raw.decode("utf-8", errors="replace")
        return out[:64] if out else None
    except Exception:  # noqa: BLE001
        return None


class DiscoveryServer(threading.Thread):
    """无状态应答器：收到 DISCOVER 立即回复；收到 HELLO 回调通知。"""

    def __init__(self, name_getter, video_port: int = 47800,
                 on_hello=None, port: int = DISCOVERY_PORT) -> None:
        super().__init__(name="Discovery", daemon=True)
        self._name_getter = name_getter
        self.video_port = video_port
        self._on_hello = on_hello
        self.port = port
        # 注意：不能叫 _stop —— threading.Thread 内部有 _stop() 方法，
        # 用同名实例属性会覆盖它，导致 join()/is_alive() 抛 TypeError。
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self.queries = 0
        self.hellos = 0
        self.bound = threading.Event()
        self.bind_error: str | None = None

    def run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Windows 上 SO_REUSEADDR 会让重复绑定"成功"却收不到包，故不启用
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", self.port))
        except OSError as e:
            self.bind_error = f"发现端口 {self.port} 监听失败（可能被其它程序占用）"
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
        log.info("发现服务已启动（UDP %s）", self.port)

        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(MAX_PACKET)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle(data, addr, sock)
            except Exception as e:  # noqa: BLE001 - 单个坏包不得影响服务
                log.warning("处理发现包失败: %s", e)

        try:
            sock.close()
        except OSError:
            pass
        self._sock = None

    def _handle(self, data: bytes, addr, sock: socket.socket) -> None:
        text = data.decode("utf-8", errors="replace").strip()
        parts = text.split()
        if len(parts) < 2 or parts[0] != "WBD2":
            return

        cmd = parts[1]
        if cmd == "DISCOVER" and len(parts) == 3 and REQ_RE.match(parts[2]):
            req = parts[2]
            name_b64 = b64url_encode(self._name_getter())
            reply = f"WBD2 PC {req} {name_b64} {self.video_port} {PROTO_VERSION}\n"
            try:
                sock.sendto(reply.encode("ascii"), addr)
            except OSError as e:
                log.warning("回复发现请求失败: %s", e)
                return
            self.queries += 1
            log.debug("回复发现请求 %s → %s:%s", req, addr[0], addr[1])
        elif cmd == "HELLO" and len(parts) == 3:
            name = b64url_decode(parts[2]) or "平板"
            self.hellos += 1
            log.info("收到 HELLO：%s (%s)", name, addr[0])
            if self._on_hello is not None:
                try:
                    self._on_hello(name, addr[0])
                except Exception as e:  # noqa: BLE001
                    log.warning("HELLO 回调失败: %s", e)

    def stop(self) -> None:
        self._stop_event.set()
