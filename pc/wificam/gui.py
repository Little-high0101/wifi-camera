"""简洁的深色界面（tkinter）。"""

from __future__ import annotations

import tkinter as tk

from PIL import Image, ImageTk

from .paths import icon_path
from .state import STATUS_RECEIVING, STATUS_WAITING
from .version import APP_NAME, VERSION

BG = "#0B1220"
CARD = "#0F1A2E"
PREVIEW_BG = "#050A14"
FG = "#E2E8F0"
MUTED = "#94A3B8"
DIM = "#475569"
ACCENT = "#60A5FA"
OK = "#22C55E"
WARN = "#F59E0B"
ERR = "#EF4444"

FONT_FAMILY = "Microsoft YaHei UI"
PREVIEW_W, PREVIEW_H = 672, 378


class BridgeGUI:
    def __init__(self, app) -> None:
        self.app = app
        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.configure(bg=BG)
        self.root.geometry("720x640")
        self.root.minsize(720, 640)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._photo = None
        self._last_seq = -1
        self._last_frame = None

        self._set_icon()
        self._build()
        self.root.after(33, self._tick)

    # ── 构建界面 ──
    def _set_icon(self) -> None:
        try:
            p = icon_path()
            if p.exists():
                self._icon = tk.PhotoImage(file=str(p))
                self.root.iconphoto(True, self._icon)
        except Exception:  # noqa: BLE001
            pass

    def _build(self) -> None:
        # 顶部：标题 + 状态
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=24, pady=(22, 0))

        tk.Label(header, text=APP_NAME, bg=BG, fg=FG,
                 font=(FONT_FAMILY, 17, "bold")).pack(side="left")

        self.lbl_status = tk.Label(header, text="● 等待连接", bg=BG, fg=WARN,
                                   font=(FONT_FAMILY, 11))
        self.lbl_status.pack(side="right", pady=(6, 0))

        # 提示行
        self.lbl_hint = tk.Label(
            self.root,
            text="在平板上打开「WiFi 摄像头」并点本机名称；搜不到请检查同一 WiFi 与防火墙",
            bg=BG, fg=MUTED, font=(FONT_FAMILY, 10), anchor="w",
        )
        self.lbl_hint.pack(fill="x", padx=24, pady=(4, 14))

        # 预览区
        holder = tk.Frame(self.root, bg=PREVIEW_BG, width=PREVIEW_W,
                          height=PREVIEW_H)
        holder.pack_propagate(False)
        holder.pack(padx=24)
        self.lbl_preview = tk.Label(
            holder, text="等待平板画面…", bg=PREVIEW_BG, fg=DIM,
            font=(FONT_FAMILY, 12),
        )
        self.lbl_preview.pack(fill="both", expand=True)
        self._holder = holder

        # 信息区
        meta = tk.Frame(self.root, bg=BG)
        meta.pack(fill="x", padx=24, pady=(14, 0))

        self.lbl_camera = tk.Label(
            meta, text=f"会议软件摄像头请选：{self.app.state.vcam_device}",
            bg=BG, fg=ACCENT, font=(FONT_FAMILY, 10), anchor="w",
        )
        self.lbl_camera.pack(fill="x")

        self.lbl_stats = tk.Label(
            meta, text="尚未收到画面", bg=BG, fg=MUTED,
            font=(FONT_FAMILY, 10), anchor="w",
        )
        self.lbl_stats.pack(fill="x", pady=(2, 0))

        # 底部操作
        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=24, pady=(12, 0))

        self.var_preview = tk.BooleanVar(value=bool(self.app.preview))
        self.chk_preview = tk.Checkbutton(
            footer, text="显示预览", variable=self.var_preview,
            command=self._on_preview_toggle,
            bg=BG, fg=MUTED, activebackground=BG, activeforeground=FG,
            selectcolor=CARD, highlightthickness=0, bd=0,
            font=(FONT_FAMILY, 10),
        )
        self.chk_preview.pack(side="left")

        tk.Button(
            footer, text="退出", command=self._on_close,
            bg="#1E293B", fg=FG, activebackground="#334155", activeforeground=FG,
            relief="flat", bd=0, padx=18, pady=6, cursor="hand2",
            font=(FONT_FAMILY, 10),
        ).pack(side="right")

        tk.Label(
            self.root,
            text=f"画面仅在本机局域网传输，不上传云端  ·  v{VERSION}",
            bg=BG, fg=DIM, font=(FONT_FAMILY, 9), anchor="w",
        ).pack(fill="x", padx=24, pady=(14, 12))

    # ── 事件 ──
    def _on_preview_toggle(self) -> None:
        self.app.preview = bool(self.var_preview.get())
        if not self.app.preview:
            self._photo = None
            self.lbl_preview.configure(image="", text="预览已关闭（省内存）")
            self._last_seq = -1
        else:
            self._last_seq = -1

    def _on_close(self) -> None:
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass

    # ── 刷新 ──
    def _tick(self) -> None:
        try:
            snap = self.app.state.snapshot()
            self._render(snap)
        except Exception:  # noqa: BLE001 - 界面刷新失败不应退出
            pass
        try:
            self.root.after(33, self._tick)
        except Exception:  # noqa: BLE001
            pass

    def _render(self, snap: dict) -> None:
        status = snap["status"]
        vcam_ok = snap["vcam_ok"]
        error = snap["error"]

        # 状态徽标
        if error:
            self.lbl_status.configure(text="● 需要注意", fg=ERR)
        elif status == STATUS_RECEIVING:
            self.lbl_status.configure(text="● 正在接收", fg=OK)
        else:
            self.lbl_status.configure(text="● 等待连接", fg=WARN)

        # 提示行
        if error:
            hint = error
            self.lbl_hint.configure(text=hint, fg=ERR)
        elif status == STATUS_RECEIVING:
            dev = snap["device_name"] or snap["source_ip"]
            self.lbl_hint.configure(text=f"已连接：{dev}", fg=OK)
        else:
            self.lbl_hint.configure(
                text="在平板上打开「WiFi 摄像头」并点本机名称；搜不到请检查同一 WiFi 与防火墙",
                fg=MUTED,
            )

        # 摄像头提示
        if vcam_ok:
            self.lbl_camera.configure(
                text=f"会议软件摄像头请选：{snap['vcam_device']}", fg=ACCENT)
        else:
            self.lbl_camera.configure(text="虚拟摄像头不可用（仅预览）", fg=ERR)

        # 统计行
        if status == STATUS_RECEIVING:
            self.lbl_stats.configure(
                text=(f"{snap['fps']:.0f} fps · {snap['mbps']:.1f} Mbps · "
                      f"已解码 {snap['frames']} 帧 · 丢帧 {snap['dropped']}"),
                fg=MUTED,
            )
        elif error:
            self.lbl_stats.configure(text="请查看上方提示", fg=MUTED)
        else:
            self.lbl_stats.configure(text="尚未收到画面", fg=MUTED)

        # 预览
        if not self.var_preview.get():
            return
        if status == STATUS_RECEIVING and snap["preview_seq"] != self._last_seq:
            frame = snap["preview_bgr"]
            if frame is not None:
                self._last_seq = snap["preview_seq"]
                self._show_frame(frame)
        elif status == STATUS_WAITING and self._last_seq != -2:
            # 回到等待：显示占位文字
            self._last_seq = -2
            self._photo = None
            self.lbl_preview.configure(image="", text="等待平板画面…")

    def _show_frame(self, bgr) -> None:
        try:
            h, w = bgr.shape[:2]
            img = Image.frombuffer("RGB", (w, h), bgr, "raw", "BGR", 0, 1)
            img = img.resize((PREVIEW_W, PREVIEW_H), Image.BILINEAR)
            self._photo = ImageTk.PhotoImage(img)
            self.lbl_preview.configure(image=self._photo, text="")
        except Exception:  # noqa: BLE001
            pass

    def run(self) -> None:
        self.root.mainloop()
