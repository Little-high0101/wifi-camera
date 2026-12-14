# WiFi 摄像头 · 把闲置平板变成电脑摄像头

> 平板/旧手机 + 同一个 Wi-Fi = 电脑的高清摄像头。
> 适用于外接显示器用户、笔记本摄像头画质差或位置固定的用户、临时缺摄像头的台式机。

![PC 端界面](docs/pc-app-streaming.png)

**v1.0.0** · Windows 10/11 + Android 8.0+/鸿蒙 4.2 · 局域网直连、不上传云端

> 项目地址：<https://github.com/Little-high0101/wifi-camera> ·
> 下载：[Releases](https://github.com/Little-high0101/wifi-camera/releases/latest) ·
> 项目主页（GitHub Pages）：<https://little-high0101.github.io/wifi-camera/>

---

## 一、为什么做这个项目

很多人家里有闲置的平板或旧手机，摄像头比笔记本自带的好得多；而鸿蒙/Android 平板
**不能**直接作为 UVC 摄像头插到电脑上用。这个项目用自研 App + 自研协议把这条路走通：

```
平板摄像头 ──H.264 硬编 720p30──▶ Wi-Fi 局域网（UDP，约 3 Mbps）──▶ 电脑解码 ──▶ Unity Video Capture
                                                                              └─▶ 腾讯会议 / 微信 / 钉钉
```

- **不用买摄像头、不用装驱动、不用管理员权限、不用登录账号**
- 平板打开 App 自动发现电脑，**点一下名字**就连上（也可手动输入 IP 兜底）
- 电脑端是**单个 exe**，不需要 Python 环境；首次运行自动注册虚拟摄像头
- 画面只在本机局域网内传输，不经过任何服务器

---

## 二、直接使用（普通用户）

下载与安装说明见 **[release/README.md](release/README.md)**，或打开项目主页
**<https://little-high0101.github.io/wifi-camera/>**（本地 `index.html`）。
安装包通过 **[GitHub Releases](https://github.com/Little-high0101/wifi-camera/releases/latest)** 分发：

| 物料 | 获取方式 |
|---|---|
| Windows 电脑端（单文件，约 59 MB） | [Releases → WiFiCamera.exe](https://github.com/Little-high0101/wifi-camera/releases/latest) |
| Android 平板端（约 49 KB） | [Releases → WiFiCamera-Android-v1.0.0.apk](https://github.com/Little-high0101/wifi-camera/releases/latest) |
| 使用说明 | [release/README.md](release/README.md) |
| 第三方许可 | [release/THIRD-PARTY-LICENSES.md](release/THIRD-PARTY-LICENSES.md) |
| 项目主页 | <https://little-high0101.github.io/wifi-camera/> |

**三步**：电脑双击 `WiFiCamera.exe` → 平板打开「WiFi 摄像头」点电脑名 → 会议软件摄像头选 `Unity Video Capture`。

---

## 三、仓库结构

```
wifi-bridge/
├── index.html               项目主页（GitHub Pages，部署自仓库根目录）
├── pc-app.png               主页/README 截图
├── release/                 面向用户的分发物（使用说明 / 第三方许可 / 截图；exe 与 apk 随 Releases 发布）
├── pc/                      Windows 端源码
│   ├── wificam/             应用代码（入口/发现/接收/解码/虚拟摄像头/界面）
│   ├── assets/unitycap/     Unity Capture 滤镜 DLL + MIT 许可（打包进 exe）
│   ├── tests/               协议与核心逻辑自测
│   ├── build_pc.py          PyInstaller 单文件打包
│   └── make_icon.py         生成图标
├── android/                 Android 端源码（纯平台组件，无 AndroidX）
│   ├── app/src/main/java/com/wificam/bridge/
│   ├── keystore/            本地发布密钥（不提交；构建时按需生成，见 android/README.md §8）
│   └── README.md            Android 端构建 / 签名 / 权限 / 调试验证清单
├── docs/
│   ├── PROTOCOL.md          v2 协议规范（发现 47802 + 视频 47800）
│   ├── DESIGN.md            产品设计：目标、架构、界面、验收标准
│   └── RELEASE_NOTES.md     v1.0.0 变更与实测记录
├── dev/                     开发调试工具
│   ├── sim_tablet.py        模拟平板（广播发现 + 推流测试图案，无需真机）
│   └── legacy/              第一版原型脚本（保留备查）
└── build_apk.py             Android 手工构建流水线（aapt2 + javac + d8 + apksigner）
```

---

## 四、开发与验证

### 4.1 环境

| 工具 | 位置/版本 | 用途 |
|---|---|---|
| Python 3.12 + `av` / `numpy` / `Pillow` / `pyvirtualcam` / `PyInstaller` | 本机已装 | PC 端运行与打包 |
| JDK 17 | `D:\AndroidJdk17` | 编译 APK |
| Android SDK（platform-34 / build-tools 34.0.0） | `D:\AndroidSdk` | 编译 APK |

> Gradle 在本机 Windows 11 build 26300 上无法初始化（`native-platform.dll` 加载失败），
> 因此 Android 端改用等价手工流水线 `aapt2 → javac → d8 → zipalign → apksigner`，不依赖 Gradle。

### 4.2 PC 端

```powershell
cd pc

# 直接运行（开发模式，需要 Python 环境）
python -X utf8 run.py                # GUI
python -X utf8 run.py --headless     # 无界面（调试）
python -X utf8 run.py --unregister   # 移除虚拟摄像头注册

# 协议 / 核心逻辑自测（28 项）
python -X utf8 tests\test_protocol.py

# 打包单文件 exe → release/WiFiCamera.exe
python -X utf8 build_pc.py
```

### 4.3 Android 端

```powershell
$env:JAVA_HOME = "D:\AndroidJdk17"
$env:ANDROID_HOME = "D:\AndroidSdk"
python -X utf8 build_apk.py          # 输出 release/WiFiCamera-Android-v1.0.0.apk
python -X utf8 build_apk.py --debug  # 调试签名版本
```

构建细节、签名、权限、真机验证清单见 **[android/README.md](android/README.md)**。

### 4.4 无真机联调

```powershell
# 终端 1：启动 PC 端（GUI 或 --headless）
cd pc; python -X utf8 run.py --headless

# 终端 2：模拟平板（自动发现 PC + 推 H.264 测试流）
python -X utf8 dev\sim_tablet.py --seconds 15
```

`sim_tablet.py` 会广播 `WBD2 DISCOVER`、解析电脑回复、发 `WBD2 HELLO`，再按协议推流，
用于验证发现、重组、解码、虚拟摄像头全链路。

---

## 五、关键设计

| 主题 | 决策 | 理由 |
|---|---|---|
| 视频编码 | MediaCodec 硬编 H.264 720p30 | 3 Mbps（JPEG 需 8.3 Mbps），Surface 零拷贝，平板 CPU 占用低 |
| 传输 | 自研 UDP 分片（≤1200B/包），不重传 | 实时优先：宁可丢帧不堆积延迟；接收端只保留最新帧 |
| 关键帧 | 每个 IDR 前补 SPS/PPS | MediaCodec 默认只发一次 codec-config，晚加入/丢包就永远无法解码 |
| 虚拟摄像头 | Unity Capture（DirectShow, MIT） | 可注册到 HKCU 免管理员；消费端请求 720p 时滤镜自动缩放 |
| 发现 | UDP 47802 广播 + 单播回复 | 免输 IP；不依赖 mDNS/Bonjour；广播失败有手动 IP 兜底 |
| PC 运行时 | Python + PyAV + pyvirtualcam，PyInstaller 单文件 | 免 Python 环境；不引入 OpenCV（省磁盘与内存） |
| 内存 | 单帧缓存 + 有界队列 + 按需预览 + 占位画面 | 实测常驻约 80–110 MB |
| 界面 | 两端各一屏、深色、一个主操作 | 见 `docs/DESIGN.md` |

协议细节见 [docs/PROTOCOL.md](docs/PROTOCOL.md)，完整设计与验收见 [docs/DESIGN.md](docs/DESIGN.md)。

---

## 六、v1.0.0 验证结果

| 项目 | 结果 |
|---|---|
| 网络（同一 WiFi、无需开热点） | 平板与电脑同网段可直连（早前实测 ICMP/TCP/UDP 全通） |
| 协议自测 | **28 / 28 通过**（base64url、发现应答、畸形包、分片重组、乱序、迟到、重启、短会话恢复、缺片超时、SPS 检测、缩放） |
| 模拟平板端到端（exe） | 发现成功 → HELLO 名称正确 → **30 fps / 3.0 Mbps / 丢 0**，解码 348+ 帧 |
| 虚拟摄像头 | ffmpeg 抓帧 10/12 有效、200 万彩色像素（测试图案） |
| 平板真机（前代构建） | 30 fps / 3.6 Mbps / 零丢包 / 解码 3–5 ms；腾讯会议实测出画面 |
| PC 端内存 | GUI 空闲 82 MB、推流中 ~106 MB；headless ~91 MB（含引导进程 10 MB） |
| PC 端启动耗时 | 约 2.4 秒（单文件解压 + 初始化） |
| 占位画面 | 未连接时虚拟摄像头显示「等待平板连接」，非黑屏 |
| 推流端重启 | 帧号回退自动重置，3 秒无画面回到等待 |
| 单实例 | 第二个实例检测到互斥量后退出（日志「已有实例在运行」） |
| APK | 49.2 KB，`com.wificam.bridge` v1.0.0，v2+v3 签名、zipalign 通过 |
| 独立代码审查 | 高 1 / 中 7 / 低 9 项意见，已修复高、中及主要低风险项（见 RELEASE_NOTES §七） |

详见 [docs/RELEASE_NOTES.md](docs/RELEASE_NOTES.md)。

---

## 七、已知限制与后续

**已知限制（v1.0.0）**
- 只传画面，不传音频（麦克风仍用电脑自带的）
- 同一时间一台电脑连接一台平板
- 画面为局域网明文传输，建议在可信网络使用
- 未购买代码签名证书：exe 首次运行可能被 SmartScreen 提示（「更多信息 → 仍要运行」）
- 本机开发环境（DSH 沙箱）下直接运行工作区内的 exe 会报「Could not create temporary directory!」，
  属于沙箱对工作区进程的限制；**复制到工作区外（如 `D:\Tools\`）即可正常运行**，普通用户不受影响

**路线图**
- v1.1：音频回传（平板麦克风 → 电脑，Opus/UDP）
- v1.1：虚拟摄像头画面镜像 / 分辨率等偏好设置
- v1.2：丢包自适应码率；多平板同时推流
- 可选：开机自启

---

## 八、许可

- 本项目代码：[MIT License](LICENSE)（Copyright (c) 2026 Little-high0101）
- 虚拟摄像头：[Unity Capture](https://github.com/schellingb/UnityCapture)（MIT，Copyright (c) 2018 Bernhard Schelling；基于 UnityCam，Copyright (c) 2016 MHD Yamen Saraiji）——
  完整文本见 `pc/assets/unitycap/LICENSE-UnityCapture.txt`
- PC 端运行时依赖（FFmpeg/PyAV、NumPy、Pillow、pyvirtualcam、PyInstaller、Tcl/Tk）许可见
  [release/THIRD-PARTY-LICENSES.md](release/THIRD-PARTY-LICENSES.md)
