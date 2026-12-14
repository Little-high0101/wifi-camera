#!/usr/bin/env python3
"""
WiFi 桥接 · 一键安装/检查环境
==============================
检查并指导安装虚拟摄像头所需的组件。

用法：
    python setup_vcam.py          # 检查环境
    python setup_vcam.py --install-obs   # 自动安装 OBS（提供虚拟摄像头）
"""

import subprocess
import sys
import shutil
import io
from pathlib import Path

# Windows 控制台默认 GBK，强制 UTF-8 避免 emoji/中文乱码
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass


def run(cmd, check=False):
    return subprocess.run(cmd, capture_output=True, text=True, shell=isinstance(cmd, str))

def has(cmd):
    return shutil.which(cmd) is not None

def check():
    print("=" * 64)
    print("  WiFi 桥接 · 环境检查")
    print("=" * 64)
    results = []

    # Python 包
    for mod, pkg in [("cv2", "opencv-python"), ("numpy", "numpy"), ("PIL", "pillow")]:
        try:
            __import__(mod)
            results.append((f"Python {pkg}", "OK", ""))
        except ImportError:
            results.append((f"Python {pkg}", "缺失", f"pip install {pkg}"))

    # ffmpeg
    if has("ffmpeg"):
        r = run(["ffmpeg", "-version"])
        ver = r.stdout.split("\n")[0] if r.stdout else ""
        results.append(("ffmpeg", "OK", ver[:50]))
    else:
        results.append(("ffmpeg", "缺失", "winget install Gyan.FFmpeg"))

    # OBS
    obs_paths = [
        Path(r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"),
        Path(r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe"),
    ]
    obs_found = next((p for p in obs_paths if p.exists()), None)
    if obs_found:
        results.append(("OBS Studio", "OK", str(obs_found)))
    else:
        results.append(("OBS Studio", "缺失（虚拟摄像头需要）", "winget install OBSProject.OBSStudio"))

    # 已注册的虚拟摄像头
    vcam_keys = []
    for root in [r"HKLM\SOFTWARE\Classes\CLSID"]:
        r = run(["reg", "query", root, "/s", "/f", "Virtual Camera", "/k"])
        if "Virtual Camera" in (r.stdout or ""):
            vcam_keys.append("Virtual Camera 类已注册")

    print()
    for name, status, hint in results:
        mark = "✅" if status == "OK" else "❌"
        print(f"  {mark} {name:24s} {status}")
        if hint:
            print(f"       → {hint}")
    print()

    missing = [r[0] for r in results if r[1] != "OK"]
    if not missing:
        print("🎉 环境完备，可以直接运行：")
        print("     python pc_decoder.py --mode preview --h264")
    else:
        print(f"需要处理: {', '.join(missing)}")
        if "OBS Studio" in missing:
            print("\n安装 OBS 后，用它提供虚拟摄像头：")
            print("  1. OBS → 来源 → 窗口捕获 → 选择 pc_decoder.py 的预览窗口")
            print("  2. 右下角「启动虚拟摄像头」")
            print("  3. 微信/腾讯会议 → 摄像头 → OBS Virtual Camera")
    return results


def install_obs():
    print("正在通过 winget 安装 OBS Studio…")
    r = subprocess.run(
        ["winget", "install", "--id", "OBSProject.OBSStudio",
         "-e", "--accept-package-agreements", "--accept-source-agreements"],
        text=True)
    if r.returncode == 0:
        print("\n✅ OBS 安装完成。重启 OBS 后虚拟摄像头即可用。")
    else:
        print("\n❌ 安装失败，请手动下载：https://obsproject.com/")


if __name__ == "__main__":
    if "--install-obs" in sys.argv:
        install_obs()
    else:
        check()
