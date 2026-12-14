#!/usr/bin/env python3
"""
Unity Capture 用户级注册（不需要管理员权限）
=============================================
把 Unity Video Capture 这个 DirectShow 虚拟摄像头注册到 HKCU
（当前用户），而不是 HKLM（全机器）。

Windows 的 COM / DirectShow 查找顺序是 HKCU 优先于 HKLM，
所以用户级注册对本用户运行的所有程序都有效——包括微信、腾讯会议。

CLSID（来自 UnityCapture 源码）：
  64 位: {5C2CD55C-92AD-4999-8666-912BD3E70010}
  32 位: {5C2CD55C-92AD-4999-8666-912BD3E70020}
  属性页: {...0011} / {...0021}

用法：
    python register_unitycapture.py            # 注册
    python register_unitycapture.py --check    # 只检查
    python register_unitycapture.py --uninstall
"""

import argparse
import os
import shutil
import sys
import io
import winreg
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass

VIDEO_INPUT_CATEGORY = "{860BB310-5D01-11D0-BD3B-00A0C911CE86}"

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

INSTALL_DIR = Path(os.environ["LOCALAPPDATA"]) / "WiFiBridge" / "UnityCapture"


def find_source_dlls() -> Path | None:
    """找 UnityCapture 的 Install 目录。"""
    here = Path(__file__).parent
    candidates = [
        here / "_unitycap" / "UnityCapture-master" / "Install",
        here / "UnityCapture" / "Install",
        here / "unitycap" / "Install",
    ]
    for c in candidates:
        if (c / "UnityCaptureFilter64.dll").exists():
            return c
    return None


def install_dlls(src: Path) -> bool:
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    ok = True
    for d in DEVICES:
        s = src / d["dll"]
        if not s.exists():
            print(f"  ⚠ 缺少 {d['dll']}")
            ok = False
            continue
        shutil.copy2(s, INSTALL_DIR / d["dll"])
        print(f"  复制 {d['dll']} → {INSTALL_DIR}")
    return ok


def reg_write(path: str, name: str | None, value, vtype=winreg.REG_SZ):
    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE)
    try:
        winreg.SetValueEx(key, name, 0, vtype, value)
    finally:
        winreg.CloseKey(key)


def register() -> bool:
    print("=" * 62)
    print("  Unity Capture 用户级注册（免管理员）")
    print("=" * 62)

    src = find_source_dlls()
    if src is None:
        print("❌ 找不到 UnityCapture 的 Install 目录")
        print("   请先下载：https://gh-proxy.com/https://github.com/schellingb/UnityCapture/archive/refs/heads/master.zip")
        return False

    if not install_dlls(src):
        return False

    print("\n写入注册表 (HKCU)…")
    for d in DEVICES:
        dll_path = str(INSTALL_DIR / d["dll"])
        clsid = d["clsid"]

        # 1. COM 服务器注册
        reg_write(rf"Software\Classes\CLSID\{clsid}", None, d["name"])
        reg_write(rf"Software\Classes\CLSID\{clsid}\InprocServer32", None, dll_path)
        reg_write(rf"Software\Classes\CLSID\{clsid}\InprocServer32", "ThreadingModel", "Both")

        # 2. 属性页（可选，但和官方一致）
        reg_write(rf"Software\Classes\CLSID\{d['props']}", None, d["name"] + " Configuration")
        reg_write(rf"Software\Classes\CLSID\{d['props']}\InprocServer32", None, dll_path)
        reg_write(rf"Software\Classes\CLSID\{d['props']}\InprocServer32", "ThreadingModel", "Both")

        # 3. 注册到「视频输入设备」类别，这样应用才能枚举到
        inst = rf"Software\Classes\CLSID\{VIDEO_INPUT_CATEGORY}\Instance\{clsid}"
        reg_write(inst, None, d["name"])
        reg_write(inst, "CLSID", clsid)
        reg_write(inst, "FriendlyName", d["name"])

        print(f"  ✅ {d['bits']} 位: {d['name']}  ({clsid})")

    print("\n注册完成（当前用户）。")
    print("提示：微信/腾讯会议需要重启才能枚举到新摄像头。")
    return True


def unregister():
    print("正在移除用户级注册…")
    for d in DEVICES:
        for path in (
            rf"Software\Classes\CLSID\{d['clsid']}\InprocServer32",
            rf"Software\Classes\CLSID\{d['clsid']}",
            rf"Software\Classes\CLSID\{d['props']}\InprocServer32",
            rf"Software\Classes\CLSID\{d['props']}",
            rf"Software\Classes\CLSID\{VIDEO_INPUT_CATEGORY}\Instance\{d['clsid']}",
        ):
            try:
                winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER, path, 0,
                                   winreg.KEY_WRITE)
                print(f"  已删除 {path}")
            except FileNotFoundError:
                pass
            except Exception as e:
                print(f"  ⚠ {path}: {e}")
    print("完成。")


def check():
    print("=" * 62)
    print("  检查 Unity Capture 注册状态")
    print("=" * 62)
    for d in DEVICES:
        path = rf"Software\Classes\CLSID\{d['clsid']}\InprocServer32"
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
            try:
                dll, _ = winreg.QueryValueEx(k, None)
            finally:
                winreg.CloseKey(k)
            exists = os.path.exists(dll)
            print(f"  {'✅' if exists else '⚠'} {d['bits']} 位 → {dll} "
                  f"{'(文件存在)' if exists else '(文件缺失!)'}")
        except FileNotFoundError:
            print(f"  ❌ {d['bits']} 位: 未注册")

    # 枚举视频输入设备
    print("\n当前用户可见的视频输入设备：")
    try:
        base = rf"Software\Classes\CLSID\{VIDEO_INPUT_CATEGORY}\Instance"
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base)
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(k, i)
            except OSError:
                break
            try:
                sk = winreg.OpenKey(k, sub)
                try:
                    friendly, _ = winreg.QueryValueEx(sk, "FriendlyName")
                    print(f"  • {friendly}  ({sub})")
                except FileNotFoundError:
                    print(f"  • (无名称)  ({sub})")
                finally:
                    winreg.CloseKey(sk)
            except Exception:
                pass
            i += 1
        winreg.CloseKey(k)
        if i == 0:
            print("  （无）")
    except FileNotFoundError:
        print("  （没有用户级设备注册）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    a = ap.parse_args()
    if a.check:
        check()
    elif a.uninstall:
        unregister()
    else:
        ok = register()
        print()
        check()
        sys.exit(0 if ok else 1)
