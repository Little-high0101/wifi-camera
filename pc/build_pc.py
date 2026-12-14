#!/usr/bin/env python3
"""构建 PC 端单文件 exe（PyInstaller）。

用法：
    python pc/build_pc.py

产物：
    pc/dist/WiFiCamera.exe
    release/WiFiCamera.exe        （复制一份，便于分发）

说明：
- 用 --onefile + --windowed，用户侧无需 Python、无控制台窗口；
- 资源目录 pc/assets 打包为 exe 内的 assets/（运行时通过 sys._MEIPASS 访问）；
- av / numpy / PIL / tkinter 由 PyInstaller 及其 hooks 自动收集；
- 不打包 OpenCV（省体积与内存）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PC_DIR = Path(__file__).resolve().parent
ROOT = PC_DIR.parent
ASSETS = PC_DIR / "assets"
ICON = ASSETS / "wificam.ico"
BUILD_DIR = PC_DIR / "build_pyinstaller"
DIST_DIR = PC_DIR / "dist"
RELEASE_DIR = ROOT / "release"


def main() -> int:
    if not (ASSETS / "unitycap" / "UnityCaptureFilter64.dll").exists():
        print("❌ 缺少 pc/assets/unitycap/UnityCaptureFilter*.dll")
        return 1
    if not ICON.exists():
        print("提示：生成图标…")
        subprocess.run([sys.executable, str(PC_DIR / "make_icon.py")], check=True)

    # 先做编译检查：语法错误会让 PyInstaller 静默排除模块（表现为 "invalid module"）
    print("▸ 语法检查…")
    chk = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", str(PC_DIR / "wificam"), str(PC_DIR / "run.py")],
        capture_output=True, text=True,
    )
    if chk.returncode != 0:
        print("❌ 语法检查失败：\n" + (chk.stderr or chk.stdout))
        return 1

    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", "WiFiCamera",
        "--distpath", str(DIST_DIR),
        "--workpath", str(BUILD_DIR),
        "--specpath", str(BUILD_DIR),
        "--paths", str(PC_DIR),
        "--add-data", f"{ASSETS};assets",
        "--icon", str(ICON),
        "--hidden-import", "wificam.gui",
        "--exclude-module", "cv2",
        "--exclude-module", "matplotlib",
        "--exclude-module", "scipy",
        "--exclude-module", "pandas",
        "--exclude-module", "IPython",
        "--exclude-module", "pytest",
        "--exclude-module", "tkinter.test",
        "--exclude-module", "unittest",
        "--log-level", "WARN",
        str(PC_DIR / "run.py"),
    ]
    print("▸ 开始构建（首次约 1–3 分钟）…\n")
    r = subprocess.run(cmd)
    if r.returncode != 0:
        print("❌ 构建失败")
        return r.returncode

    exe = DIST_DIR / "WiFiCamera.exe"
    if not exe.exists():
        print("❌ 未找到产物", exe)
        return 1

    RELEASE_DIR.mkdir(exist_ok=True)
    shutil.copy2(exe, RELEASE_DIR / "WiFiCamera.exe")

    size_mb = exe.stat().st_size / 1024 / 1024
    print(f"\n✅ 构建成功")
    print(f"   {exe}  ({size_mb:.1f} MB)")
    print(f"   已复制到 {RELEASE_DIR / 'WiFiCamera.exe'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
