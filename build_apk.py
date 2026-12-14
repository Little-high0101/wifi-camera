#!/usr/bin/env python3
"""
Android APK 手工构建（不依赖 Gradle）
=====================================
用 aapt2 + javac + d8 + zipalign + apksigner 直接产出可安装的 APK。

背景：Gradle 8.7 在 Windows 11 build 26300 上无法初始化 native services
（native-platform.dll 加载失败），因此改用这套等价的手工流水线。

用法：
    python build_apk.py            # 发布构建：发布密钥签名 → release/WiFiCamera-Android-v1.0.0.apk
    python build_apk.py --debug    # 调试构建：沿用 android/build/debug.keystore → android/build/app-debug.apk

环境变量（脚本会自动探测）：
    JAVA_HOME    默认 D:\\AndroidJdk17
    ANDROID_HOME 默认 D:\\AndroidSdk

发布密钥（生成一次后复用，升级必须用同一个密钥，请备份）：
    android/keystore/wificam-release.jks
    alias    : wificam
    storepass: wificam2026
    keypass  : wificam2026
    （PKCS12 密钥库要求 keypass 与 storepass 相同；密码是公开约定，仅用于本地自签名分发）

产物：
    发布：release/WiFiCamera-Android-v1.0.0.apk
    调试：android/build/app-debug.apk
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import io
import zipfile
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent
ANDROID_SRC = ROOT / "android"
APP = ANDROID_SRC / "app"
BUILD = ANDROID_SRC / "build"
RELEASE_DIR = ROOT / "release"
KEYS_DIR = ANDROID_SRC / "keystore"

# ── 应用标识（与 AndroidManifest.xml / android/README.md 保持一致）──
APP_PACKAGE = "com.wificam.bridge"
APP_LABEL = "WiFi 摄像头"
VERSION_CODE = "1"
VERSION_NAME = "1.0.0"
RELEASE_APK_NAME = f"WiFiCamera-Android-v{VERSION_NAME}.apk"

# ── 发布签名（生成一次后复用；不要提交到公开仓库）──
RELEASE_KS = KEYS_DIR / "wificam-release.jks"
RELEASE_KS_PASS = "wificam2026"
RELEASE_KS_ALIAS = "wificam"
RELEASE_DNAME = "CN=WiFi Camera, OU=WiFiCam, O=WiFiCam, L=Shanghai, C=CN"

# ── 调试签名（沿用旧行为；已有的 android/build/debug.keystore 会被保留）──
DEBUG_KS = BUILD / "debug.keystore"
DEBUG_KS_PASS = "androiddebug"
DEBUG_KS_ALIAS = "androiddebugkey"
DEBUG_DNAME = "CN=WiFi Bridge, OU=Dev, O=Local, L=Shanghai, C=CN"

BUILD_TOOLS_VER = "34.0.0"
MIN_SDK = "26"
TARGET_SDK = "34"

EXPECTED_DEX_CLASSES = [
    "Lcom/wificam/bridge/Discovery;",
    "Lcom/wificam/bridge/MainActivity;",
    "Lcom/wificam/bridge/StreamingService;",
    "Lcom/wificam/bridge/CameraStreamer;",
    "Lcom/wificam/bridge/UdpVideoSender;",
]
EXPECTED_PERMISSIONS = [
    "android.permission.INTERNET",
    "android.permission.ACCESS_NETWORK_STATE",
    "android.permission.ACCESS_WIFI_STATE",
    "android.permission.CHANGE_WIFI_MULTICAST_STATE",
    "android.permission.CAMERA",
    "android.permission.FOREGROUND_SERVICE",
    "android.permission.FOREGROUND_SERVICE_CAMERA",
    "android.permission.POST_NOTIFICATIONS",
]


def detect_java_home() -> Path:
    for cand in (os.environ.get("JAVA_HOME"), r"D:\AndroidJdk17"):
        if cand and (Path(cand) / "bin" / "javac.exe").exists():
            return Path(cand)
    return Path(os.environ.get("JAVA_HOME", r"D:\AndroidJdk17"))


def detect_android_home() -> Path:
    for cand in (os.environ.get("ANDROID_HOME"), r"D:\AndroidSdk"):
        if cand and (Path(cand) / "build-tools").exists():
            return Path(cand)
    return Path(os.environ.get("ANDROID_HOME", r"D:\AndroidSdk"))


JAVA_HOME = detect_java_home()
ANDROID_HOME = detect_android_home()


def find_build_tools() -> Path:
    bt = ANDROID_HOME / "build-tools" / BUILD_TOOLS_VER
    if not bt.exists():
        # 退而求其次，找任意版本
        base = ANDROID_HOME / "build-tools"
        if base.exists():
            for d in sorted(base.iterdir(), reverse=True):
                if (d / "aapt2.exe").exists():
                    return d
        raise SystemExit(f"找不到 build-tools：{bt}")
    return bt


def run(cmd, desc, cwd=None, check=True):
    print(f"▸ {desc}")
    r = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=tool_env(),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"  ❌ 失败 (exit {r.returncode})")
        if r.stdout:
            print("  stdout:", r.stdout[-3000:])
        if r.stderr:
            print("  stderr:", r.stderr[-3000:])
        if check:
            raise SystemExit(1)
        return None
    if r.stdout and r.stdout.strip():
        for line in r.stdout.strip().splitlines()[:8]:
            print(f"    {line}")
    return r


def run_capture(cmd, cwd=None):
    """执行并返回 CompletedProcess（不打印），用于需要解析输出的自检步骤。"""
    return subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=tool_env(),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def tool_env() -> dict:
    """子进程环境：把探测到的 JAVA_HOME / ANDROID_HOME 传给 d8.bat 等工具。"""
    env = os.environ.copy()
    env["JAVA_HOME"] = str(JAVA_HOME)
    env["ANDROID_HOME"] = str(ANDROID_HOME)
    env["ANDROID_SDK_ROOT"] = str(ANDROID_HOME)
    return env


def collect_java_sources() -> list[Path]:
    src = APP / "src" / "main" / "java"
    return sorted(src.rglob("*.java"))


def clean_build_dir_keep_debug_keystore():
    """清理构建中间产物；保留 android/build/debug.keystore 不被覆盖/删除。"""
    if BUILD.exists():
        for d in ("res", "gen", "classes", "dex", "apk"):
            p = BUILD / d
            if p.exists():
                shutil.rmtree(p)
        for f in ("res.zip", "classes.txt", "app-debug.apk", "app-debug.apk.idsig"):
            p = BUILD / f
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
    for d in ("res", "gen", "classes", "dex", "apk"):
        (BUILD / d).mkdir(parents=True, exist_ok=True)


def ensure_keystore(keytool: Path, ks_path: Path, alias: str, password: str,
                    dname: str, desc: str) -> None:
    if ks_path.exists():
        print(f"▸ 复用已有签名密钥：{ks_path}")
        return
    ks_path.parent.mkdir(parents=True, exist_ok=True)
    run([keytool, "-genkeypair", "-noprompt",
         "-keystore", ks_path, "-storetype", "PKCS12",
         "-storepass", password, "-keypass", password,
         "-alias", alias,
         "-keyalg", "RSA", "-keysize", "2048", "-sigalg", "SHA256withRSA",
         "-validity", "10000",
         "-dname", dname],
        desc)


def check_manifest() -> None:
    manifest = APP / "src" / "main" / "AndroidManifest.xml"
    text = manifest.read_text(encoding="utf-8")
    m = re.search(r'package="([^"]+)"', text)
    if not m or m.group(1) != APP_PACKAGE:
        raise SystemExit(
            f"AndroidManifest.xml 的 package 应为 {APP_PACKAGE}，实际为 {m.group(1) if m else '缺失'}")
    if not (APP / "src" / "main" / "res" / "layout" / "activity_main.xml").exists():
        raise SystemExit("缺少 activity_main.xml")


def verify_build(bt: Path, apk: Path, debug: bool) -> None:
    """构建后自检：签名、zipalign、badging（包名/版本/权限/入口）、dex 内容。"""
    print("\n" + "=" * 68)
    print("  自检")
    print("=" * 68)

    # 1) 签名校验
    sig = run_capture([bt / "apksigner.bat", "verify", "--verbose", "--print-certs", apk])
    if sig.returncode != 0:
        print("  ❌ apksigner verify 失败")
        print(sig.stdout[-2000:])
        print(sig.stderr[-2000:])
        raise SystemExit(1)
    sig_out = sig.stdout + "\n" + sig.stderr
    verified = [ln.strip() for ln in sig_out.splitlines()
                if ln.strip().startswith("Verified using")]
    cert = [ln.strip() for ln in sig_out.splitlines()
            if "certificate DN" in ln or "certificate SHA-256" in ln]
    print("  ✅ apksigner verify 通过")
    for ln in verified:
        print(f"     {ln}")
    for ln in cert[:2]:
        print(f"     {ln}")
    if not any("v2" in ln for ln in verified):
        raise SystemExit("  ❌ 缺少 v2 签名（Android 7.0+ 需要）")

    # 2) zipalign 校验
    za = run_capture([bt / "zipalign.exe", "-c", "4", apk])
    if za.returncode != 0:
        print("  ❌ zipalign 校验失败")
        print((za.stdout + za.stderr)[-1500:])
        raise SystemExit(1)
    print("  ✅ zipalign 4 字节对齐通过")

    # 3) APK 结构 + dex 内容
    with zipfile.ZipFile(apk) as z:
        names = set(z.namelist())
        for need in ("AndroidManifest.xml", "resources.arsc", "classes.dex"):
            if need not in names:
                raise SystemExit(f"  ❌ APK 缺少 {need}")
        dex = z.read("classes.dex")
    dex_text = dex.decode("latin-1")
    missing = [c for c in EXPECTED_DEX_CLASSES if c not in dex_text]
    if missing:
        raise SystemExit(f"  ❌ classes.dex 缺少类：{missing}")
    if "Lcom/example/wifibridge/" in dex_text:
        raise SystemExit("  ❌ classes.dex 仍包含旧包名 com.example.wifibridge")
    if "WBD2 DISCOVER " not in dex_text or "WBD2 HELLO " not in dex_text:
        raise SystemExit("  ❌ classes.dex 中缺少 WBD2 发现协议常量")
    print(f"  ✅ classes.dex（{len(dex) // 1024} KB）：{len(EXPECTED_DEX_CLASSES)} 个新包类齐全，"
          "含 WBD2 DISCOVER / HELLO，无旧包名残留")

    # 4) aapt2 dump badging（用相对路径，规避 aapt2 对中文绝对路径输入的问题）
    rel_apk = os.path.relpath(apk, ANDROID_SRC)
    badging = run_capture([bt / "aapt2.exe", "dump", "badging", rel_apk], cwd=ANDROID_SRC)
    if badging.returncode != 0:
        print("  ❌ aapt2 dump badging 失败")
        print((badging.stdout + badging.stderr)[-2000:])
        raise SystemExit(1)
    out = badging.stdout
    pkg_line = next((ln for ln in out.splitlines() if ln.startswith("package:")), "")
    launch_line = next((ln for ln in out.splitlines() if ln.startswith("launchable-activity:")), "")
    sdk_line = next((ln for ln in out.splitlines() if ln.startswith("sdkVersion:")), "")
    target_line = next((ln for ln in out.splitlines() if ln.startswith("targetSdkVersion:")), "")
    label_line = next((ln for ln in out.splitlines() if ln.startswith("application-label:")), "")
    perms = [ln.split("name='", 1)[1].split("'", 1)[0]
             for ln in out.splitlines() if ln.startswith("uses-permission:")]

    errors = []
    if f"name='{APP_PACKAGE}'" not in pkg_line:
        errors.append(f"包名错误：{pkg_line}")
    if f"versionName='{VERSION_NAME}'" not in pkg_line:
        errors.append(f"versionName 错误：{pkg_line}")
    if f"versionCode='{VERSION_CODE}'" not in pkg_line:
        errors.append(f"versionCode 错误：{pkg_line}")
    if "name='com.wificam.bridge.MainActivity'" not in launch_line:
        errors.append(f"launchable-activity 错误：{launch_line}")
    if f"sdkVersion:'{MIN_SDK}'" not in sdk_line:
        errors.append(f"minSdk 错误：{sdk_line}")
    if f"targetSdkVersion:'{TARGET_SDK}'" not in target_line:
        errors.append(f"targetSdk 错误：{target_line}")
    for p in EXPECTED_PERMISSIONS:
        if p not in perms:
            errors.append(f"缺少权限：{p}")
    if "com.example.wifibridge" in out:
        errors.append("badging 中仍出现旧包名 com.example.wifibridge")
    if f"application-label:'{APP_LABEL}'" not in out:
        errors.append(f"应用名不是「{APP_LABEL}」：{label_line}")
    if errors:
        print("  ❌ badging 自检失败：")
        for e in errors:
            print(f"     - {e}")
        raise SystemExit(1)

    print(f"  ✅ badging: {pkg_line.strip()}")
    if label_line:
        print(f"     {label_line.strip()}")
    print(f"     {launch_line.strip()}")
    print(f"     {sdk_line.strip()} / {target_line.strip()}")
    print(f"     权限（{len(perms)} 项）：" + ", ".join(p.rsplit(".", 1)[-1] for p in perms))
    if debug:
        print("  ℹ 当前为调试签名构建（--debug）；发布构建请直接运行 python build_apk.py")


def main():
    parser = argparse.ArgumentParser(description="WiFi 摄像头 Android APK 手工构建")
    parser.add_argument("--debug", action="store_true",
                        help="使用调试密钥构建 debug APK（默认构建发布签名 APK）")
    args = parser.parse_args()
    debug = args.debug

    print("=" * 68)
    print("  Android APK 手工构建（aapt2 + javac + d8 + apksigner）")
    print(f"  模式：{'调试 (--debug)' if debug else '发布'} · "
          f"{APP_PACKAGE} {VERSION_NAME} ({VERSION_CODE})")
    print("=" * 68)

    bt = find_build_tools()
    android_jar = ANDROID_HOME / "platforms" / "android-34" / "android.jar"
    java_exe = JAVA_HOME / "bin" / "javac.exe"
    keytool = JAVA_HOME / "bin" / "keytool.exe"

    for p, name in [(bt, "build-tools"), (android_jar, "android.jar"),
                    (java_exe, "javac"), (keytool, "keytool")]:
        if not p.exists():
            raise SystemExit(f"缺少 {name}: {p}")
    print(f"build-tools : {bt}")
    print(f"android.jar : {android_jar}")
    print(f"JDK         : {JAVA_HOME}\n")

    check_manifest()
    clean_build_dir_keep_debug_keystore()

    manifest = APP / "src" / "main" / "AndroidManifest.xml"

    # aapt2 无法正确处理含中文的绝对路径输入 → 以 app 目录为 cwd，输入/输出都用相对路径
    # ── 1. aapt2 compile ──
    res_zip = BUILD / "res.zip"
    run([bt / "aapt2.exe", "compile", "--dir", "src/main/res", "-o", "../build/res.zip"],
        "aapt2 compile 资源", cwd=APP)

    # ── 2. aapt2 link（同时生成 R.java；版本号以本脚本为准）──
    unsigned = BUILD / "apk" / "app-unsigned.apk"
    run([bt / "aapt2.exe", "link",
         "-o", "../build/apk/app-unsigned.apk",
         "-I", android_jar,
         "--manifest", "src/main/AndroidManifest.xml",
         "--java", "../build/gen",
         "--min-sdk-version", MIN_SDK,
         "--target-sdk-version", TARGET_SDK,
         "--version-code", VERSION_CODE,
         "--version-name", VERSION_NAME,
         "--auto-add-overlay",
         "../build/res.zip"],
        "aapt2 link 生成 base APK + R.java", cwd=APP)

    # ── 3. javac ──
    sources = collect_java_sources() + list((BUILD / "gen").rglob("*.java"))
    if not sources:
        raise SystemExit("没有找到 Java 源文件")
    print(f"▸ javac 编译 {len(sources)} 个源文件")
    classes = BUILD / "classes"
    # 注意：不能用 @argfile —— JDK17 用 GBK 解码 UTF-8 的 argfile，
    # 中文路径会乱码。直接作为命令行参数传递（Windows 宽字符命令行保真）。
    # 也不能用 -bootclasspath android.jar：android.jar 里没有 LambdaMetafactory，
    # lambda 会编译失败。用 JDK 平台类 + android.jar 作为 classpath，d8 负责脱糖。
    run([java_exe, "-encoding", "UTF-8", "-source", "8", "-target", "8",
         "-classpath", android_jar,
         "-d", classes] + sources,
        "javac 编译")

    # ── 4. d8 → classes.dex ──
    class_files = sorted(classes.rglob("*.class"))
    if not class_files:
        raise SystemExit("javac 没有产出 class 文件")
    dex_dir = BUILD / "dex"
    d8 = bt / "d8.bat"
    if not d8.exists():
        d8 = bt / "d8"
    # 同上：避免 @argfile 的中文编码问题，直接传参
    run([d8, "--lib", android_jar, "--min-api", MIN_SDK,
         "--output", dex_dir] + class_files,
        f"d8 转换 {len(class_files)} 个 class → dex")

    # ── 5. 把 classes.dex 塞进 APK ──
    dex_file = dex_dir / "classes.dex"
    if not dex_file.exists():
        raise SystemExit("d8 未生成 classes.dex")
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(dex_file, "classes.dex")
    print(f"▸ 已写入 classes.dex ({dex_file.stat().st_size // 1024} KB)")

    # ── 6. zipalign ──
    aligned = BUILD / "apk" / "app-aligned.apk"
    run([bt / "zipalign.exe", "-f", "4", unsigned, aligned], "zipalign 对齐")

    # ── 7. 签名密钥（发布密钥只生成一次，之后复用）──
    if debug:
        ensure_keystore(keytool, DEBUG_KS, DEBUG_KS_ALIAS, DEBUG_KS_PASS,
                        DEBUG_DNAME, "准备调试签名密钥（保留已有 debug.keystore）")
        ks_path, ks_alias, ks_pass = DEBUG_KS, DEBUG_KS_ALIAS, DEBUG_KS_PASS
    else:
        ensure_keystore(keytool, RELEASE_KS, RELEASE_KS_ALIAS, RELEASE_KS_PASS,
                        RELEASE_DNAME, "准备发布签名密钥（首次生成，之后复用）")
        ks_path, ks_alias, ks_pass = RELEASE_KS, RELEASE_KS_ALIAS, RELEASE_KS_PASS

    # ── 8. apksigner 签名 ──
    if debug:
        final_apk = BUILD / "app-debug.apk"
    else:
        RELEASE_DIR.mkdir(parents=True, exist_ok=True)
        final_apk = RELEASE_DIR / RELEASE_APK_NAME
    if final_apk.exists():
        try:
            final_apk.unlink()
        except OSError:
            pass
    run([bt / "apksigner.bat", "sign",
         "--ks", ks_path, "--ks-pass", f"pass:{ks_pass}",
         "--key-pass", f"pass:{ks_pass}", "--ks-key-alias", ks_alias,
         "--v4-signing-enabled", "false",
         "--out", final_apk, aligned],
        "apksigner 签名")

    # ── 9. 自检 ──
    verify_build(bt, final_apk, debug)

    size_kb = final_apk.stat().st_size / 1024
    print()
    print("=" * 68)
    print("  ✅ 构建成功")
    print(f"     APK   : {final_apk}")
    print(f"     大小  : {size_kb:.1f} KB")
    print(f"     包名  : {APP_PACKAGE}    版本: {VERSION_NAME} ({VERSION_CODE})")
    print(f"     签名  : {'调试密钥（android/build/debug.keystore）' if debug else '发布密钥（' + str(RELEASE_KS) + '）'}")
    print("=" * 68)
    print("\n安装到平板：")
    print(f'  "{ANDROID_HOME / "platform-tools" / "adb.exe"}" install -r "{final_apk}"')
    print("或把 APK 拷到平板点击安装（需允许未知来源）。")


if __name__ == "__main__":
    main()
