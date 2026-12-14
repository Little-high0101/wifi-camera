"""H.264 解码（PyAV / libavcodec）与缩放。"""

from __future__ import annotations

import logging

import av
import numpy as np

log = logging.getLogger("wificam.decoder")


class H264Decoder:
    """解码 Annex-B H.264 访问单元。

    平板端在每个关键帧前都补了 SPS/PPS；这里一见到完整的 SPS+PPS 就重建解码上下文，
    因此中途加入、丢包或推流端重启后，都能在一个关键帧（≤2 秒）内恢复。

    兼容性：极少数编码器的关键帧只内联 SPS、PPS 只在 codec-config 里。
    这里会缓存最近见过的 SPS/PPS：遇到只含 SPS 的关键帧时，把缓存中的 PPS 补上再解码，
    避免"每个关键帧都 reset 掉 PPS → 永远解不出画面"。
    """

    def __init__(self) -> None:
        self._codec = av.CodecContext.create("h264", "r")
        self.frames = 0
        self.resets = 0
        self._cached_sps: bytes | None = None
        self._cached_pps: bytes | None = None

    @staticmethod
    def _scan_nals(au: bytes):
        """遍历 Annex-B NAL，返回 [(start, end, nal_type), ...]。"""
        n = len(au)
        starts = []
        i = 0
        while i < n - 3:
            if au[i] == 0 and au[i + 1] == 0:
                if au[i + 2] == 1:
                    starts.append((i, 3))
                    i += 3
                    continue
                if au[i + 2] == 0 and i + 3 < n and au[i + 3] == 1:
                    starts.append((i, 4))
                    i += 4
                    continue
            i += 1
        out = []
        for k, (pos, sc) in enumerate(starts):
            end = starts[k + 1][0] if k + 1 < len(starts) else n
            hdr = pos + sc
            if hdr < n:
                out.append((pos, end, au[hdr] & 0x1F))
        return out

    @classmethod
    def _contains_nal(cls, au: bytes, ntype: int) -> bool:
        return any(t == ntype for (_s, _e, t) in cls._scan_nals(au))

    @staticmethod
    def _contains_sps(au: bytes) -> bool:
        return H264Decoder._contains_nal(au, 7)

    @staticmethod
    def _extract_param_sets(au: bytes):
        """返回 (sps_bytes, pps_bytes)，各自为拼好的 Annex-B 数据或 None。"""
        sps = bytearray()
        pps = bytearray()
        for start, end, ntype in H264Decoder._scan_nals(au):
            if ntype == 7:
                sps += au[start:end]
            elif ntype == 8:
                pps += au[start:end]
        return (bytes(sps) or None, bytes(pps) or None)

    def reset(self) -> None:
        self._codec = av.CodecContext.create("h264", "r")
        self.resets += 1

    def decode(self, au: bytes) -> np.ndarray | None:
        """返回 BGR ndarray（平板原始 1280×720），或 None（还在等参数集/关键帧）。"""
        sps, pps = self._extract_param_sets(au)
        if sps is not None:
            self._cached_sps = sps
        if pps is not None:
            self._cached_pps = pps

        data = au
        if sps is not None:
            if pps is not None:
                # 完整参数集（正常情况）：从干净状态开始
                self.reset()
            elif self._cached_pps is not None:
                # 关键帧只带 SPS：补上缓存的 PPS 与 SPS，再从干净状态开始
                data = (self._cached_sps or b"") + self._cached_pps + au
                self.reset()
            else:
                # 从未见过 PPS，暂时无法解码；等 PPS 到达
                self.reset()
                return None

        out = None
        try:
            for pkt in self._codec.parse(data):
                try:
                    for frame in self._codec.decode(pkt):
                        out = frame.to_ndarray(format="bgr24")
                        self.frames += 1
                except av.error.InvalidDataError:
                    continue
        except Exception as e:  # noqa: BLE001
            log.debug("解码异常（已忽略）: %s", e)
            return None
        return out


def resize_bgr(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    """用 libswscale 缩放/转换（C 实现，约 10ms/帧 720p→1080p）。"""
    if frame.shape[1] == width and frame.shape[0] == height:
        return frame
    vf = av.VideoFrame.from_ndarray(frame, format="bgr24")
    return vf.reformat(width=width, height=height, format="bgr24").to_ndarray(format="bgr24")


def make_placeholder(width: int, height: int, title: str, subtitle: str) -> np.ndarray:
    """生成“等待连接”占位画面（BGR），避免虚拟摄像头被选中时显示花屏/黑屏。"""
    import io

    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (width, height), (11, 18, 32))
    draw = ImageDraw.Draw(img)

    def load_font(size: int):
        for name in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arial.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except Exception:  # noqa: BLE001
                continue
        return ImageFont.load_default()

    f_title = load_font(56)
    f_sub = load_font(30)
    f_small = load_font(24)

    def center_text(y: int, text: str, font, fill) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((width - w) // 2, y), text, font=font, fill=fill)

    # 摄像头图标（简单几何）
    cx, cy = width // 2, height // 2 - 140
    draw.rounded_rectangle([cx - 90, cy - 56, cx + 90, cy + 56], radius=22,
                           fill=(30, 41, 59), outline=(59, 130, 246), width=6)
    draw.ellipse([cx - 36, cy - 36, cx + 36, cy + 36], fill=(15, 23, 42),
                 outline=(59, 130, 246), width=5)
    draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=(34, 197, 94))

    center_text(cy + 110, title, f_title, (226, 232, 240))
    center_text(cy + 190, subtitle, f_sub, (148, 163, 184))
    center_text(height - 90, "WiFi 摄像头", f_small, (71, 85, 105))

    buf = io.BytesIO()
    img.save(buf, format="BMP")
    buf.seek(0)
    pil = Image.open(buf).convert("RGB")
    rgb = np.asarray(pil)
    return np.ascontiguousarray(rgb[:, :, ::-1])
