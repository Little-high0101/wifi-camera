"""虚拟摄像头：Unity Capture 的自动注册与输出。

Unity Capture 是 DirectShow 滤镜，注册到 HKCU（当前用户）即可，不需要管理员。
滤镜固定输出 1920×1080@30fps（BGR），消费端若请求其他分辨率（如 720p）会自动缩放。
"""

from __future__ import annotations

import filecmp
import logging
import shutil
import winreg
from pathlib import Path

from .paths import bundled_unitycap_dir, unitycap_install_dir

log = logging.getLogger("wificam.vcam")

VIDEO_INPUT_CATEGORY = "{860BB310-5D01-11d0-BD3B-00A0C911CE86}"

DEVICES = [
    {
        "clsid": "{5C2CD55C-92AD-4999-8666-912BD3E70010}",
        "props": "{5C2CD55C-92AD-4999-8666-912BD3E70011}",
        "dll": "UnityCaptureFilter64.dll",
        "name": "Unity Video Capture",
        "bits": 64,
    },
    {
        "clsid": "{5C2CD55C-92AD-4999-8666-912BD3E70020}",
        "props": "{5C2CD55C-92AD-4999-8666-912BD3E70021}",
        "dll": "UnityCaptureFilter32.dll",
        "name": "Unity Video Capture",
        "bits": 32,
    },
]

VCAM_WIDTH = 1920
VCAM_HEIGHT = 1080
VCAM_FPS = 30


def _reg_write(path: str, name: str | None, value, vtype=winreg.REG_SZ) -> None:
    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE)
    try:
        winreg.SetValueEx(key, name, 0, vtype, value)
    finally:
        winreg.CloseKey(key)


def _copy_if_needed(src: Path, dst: Path) -> None:
    if not dst.exists() or not filecmp.cmp(src, dst, shallow=False):
        shutil.copy2(src, dst)
        log.info("已释放虚拟摄像头组件: %s", dst.name)


def ensure_registered() -> tuple[bool, str]:
    """确保 Unity Capture 已在当前用户下注册；返回 (ok, 说明)。"""
    src_dir = bundled_unitycap_dir()
    if not (src_dir / "UnityCaptureFilter64.dll").exists():
        return False, f"虚拟摄像头组件缺失（{src_dir}）"

    dst_dir = unitycap_install_dir()
    for d in DEVICES:
        src = src_dir / d["dll"]
        if not src.exists():
            return False, f"虚拟摄像头组件缺失: {d['dll']}"
        dst = dst_dir / d["dll"]
        try:
            _copy_if_needed(src, dst)
        except OSError as e:
            # 旧 DLL 被会议软件占用时无法覆盖：若已有文件则继续使用，否则报错
            if not dst.exists():
                return False, f"释放虚拟摄像头组件失败：{e}"
            log.warning("更新 %s 失败，继续使用已有文件：%s", d["dll"], e)

    try:
        for d in DEVICES:
            dll_path = str(dst_dir / d["dll"])
            clsid = d["clsid"]

            # 1) COM 服务器
            _reg_write(rf"Software\Classes\CLSID\{clsid}", None, d["name"])
            _reg_write(rf"Software\Classes\CLSID\{clsid}\InprocServer32", None, dll_path)
            _reg_write(rf"Software\Classes\CLSID\{clsid}\InprocServer32",
                       "ThreadingModel", "Both")

            # 2) 属性页
            _reg_write(rf"Software\Classes\CLSID\{d['props']}", None,
                       d["name"] + " Configuration")
            _reg_write(rf"Software\Classes\CLSID\{d['props']}\InprocServer32", None, dll_path)
            _reg_write(rf"Software\Classes\CLSID\{d['props']}\InprocServer32",
                       "ThreadingModel", "Both")

            # 3) 注册到「视频输入设备」类别，供会议软件枚举
            inst = rf"Software\Classes\CLSID\{VIDEO_INPUT_CATEGORY}\Instance\{clsid}"
            _reg_write(inst, None, d["name"])
            _reg_write(inst, "CLSID", clsid)
            _reg_write(inst, "FriendlyName", d["name"])
            # 与官方注册脚本一致：部分设备枚举器要求存在 DevicePath
            _reg_write(inst, "DevicePath", "foo:bar")
    except OSError as e:
        return False, f"虚拟摄像头注册失败: {e}"

    log.info("虚拟摄像头已注册（%s）", dst_dir)
    return True, "Unity Video Capture"


def unregister() -> int:
    """移除当前用户下的注册（用于卸载/排障）。返回失败项数量（0 表示全部成功）。"""
    errors = 0
    for d in DEVICES:
        for path in (
            rf"Software\Classes\CLSID\{d['clsid']}\InprocServer32",
            rf"Software\Classes\CLSID\{d['clsid']}",
            rf"Software\Classes\CLSID\{d['props']}\InprocServer32",
            rf"Software\Classes\CLSID\{d['props']}",
            rf"Software\Classes\CLSID\{VIDEO_INPUT_CATEGORY}\Instance\{d['clsid']}",
        ):
            try:
                # 注意参数顺序：DeleteKeyEx(key, sub_key, access, reserved)
                winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER, path,
                                   winreg.KEY_WOW64_64KEY, 0)
            except FileNotFoundError:
                pass
            except OSError as e:
                errors += 1
                log.warning("删除注册表项失败 %s: %s", path, e)
    return errors


class VirtualCam:
    """pyvirtualcam 封装。"""

    def __init__(self, width: int = VCAM_WIDTH, height: int = VCAM_HEIGHT,
                 fps: int = VCAM_FPS) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self._cam = None
        self.device = "Unity Video Capture"

    def open(self) -> str:
        import pyvirtualcam

        errors = []
        # 优先指定 unitycapture，失败再自动选择
        for backend in ("unitycapture", None):
            try:
                self._cam = pyvirtualcam.Camera(
                    width=self.width,
                    height=self.height,
                    fps=self.fps,
                    fmt=pyvirtualcam.PixelFormat.BGR,
                    backend=backend,
                    print_fps=False,
                )
                self.device = self._cam.device
                log.info("虚拟摄像头已启动: %s (backend=%s)", self.device, self._cam.backend)
                return self.device
            except Exception as e:  # noqa: BLE001 - pyvirtualcam 抛出多种异常
                errors.append(f"{backend or 'auto'}: {e}")
        raise RuntimeError("；".join(errors))

    def send(self, bgr) -> None:
        if self._cam is not None:
            self._cam.send(bgr)

    def close(self) -> None:
        cam, self._cam = self._cam, None
        if cam is not None:
            try:
                cam.close()
            except Exception:  # noqa: BLE001
                pass
