# 第三方许可证（Third-Party Licenses）

本项目（WiFi 摄像头）在分发时包含或链接了以下第三方组件。此处列出名称、用途、许可协议与版权归属。
完整许可文本可从各项目主页获取；Unity Capture 的完整 MIT 文本随程序附带。

---

## 1. Unity Capture（随包分发）

- 文件：`UnityCaptureFilter32.dll`、`UnityCaptureFilter64.dll`（位于 `pc/assets/unitycap/`，运行时释放到
  `%LOCALAPPDATA%\WiFiCamera\UnityCapture\`）
- 用途：DirectShow 虚拟摄像头滤镜（设备名 `Unity Video Capture`）
- 许可：**MIT License**
- 版权：Copyright (c) 2018 Bernhard Schelling；基于 UnityCam，Copyright (c) 2016 MHD Yamen Saraiji
- 项目：https://github.com/schellingb/UnityCapture
- 完整文本见同目录 `LICENSE-UnityCapture.txt`

---

## 2. PC 端打包的运行时组件

以下组件被 PyInstaller 打包进 `WiFiCamera.exe`（动态链接 / 随附二进制），按其各自许可分发：

| 组件 | 用途 | 许可 | 主页 |
|---|---|---|---|
| **FFmpeg / libavcodec**（经 PyAV 捆绑） | H.264 解码 | LGPL-2.1-or-later（动态链接） | https://ffmpeg.org/ · https://github.com/PyAV-Org/PyAV |
| **PyAV** | Python 的 FFmpeg 绑定 | BSD-3-Clause | https://github.com/PyAV-Org/PyAV |
| **NumPy** | 帧数据数组 | BSD-3-Clause | https://numpy.org/ |
| **Pillow** | 图像缩放 / 预览 / 占位图 | MIT-CMU (HPND) | https://python-pillow.org/ |
| **pyvirtualcam** | 向虚拟摄像头送帧 | MIT | https://github.com/letmaik/pyvirtualcam |
| **PyInstaller**（打包工具） | 生成单文件 exe（Bootloader 有例外条款） | GPL-2.0 with bootloader exception | https://pyinstaller.org/ |
| **Tcl / Tk**（Python 自带） | 图形界面 | BSD-style | https://www.tcl.tk/ |

> LGPL 说明：FFmpeg 以动态库形式随 exe 分发，用户可自行替换兼容版本的 FFmpeg 动态库；
> FFmpeg 源码可从 https://ffmpeg.org/download.html 获取。我们未修改 FFmpeg。
> PyInstaller 的引导程序（bootloader）适用其例外条款，打包产物不受 GPL 传染。

---

## 3. Android 端

Android 应用仅使用 Android 平台自带 API（Camera2、MediaCodec、DatagramSocket、平台控件），
**未引入任何第三方库**。APK 使用发布密钥自行签名。

---

## 4. 协议与设计

设备发现与视频传输协议为本项目原创（见 `docs/PROTOCOL.md`），
受项目自身许可约束。H.264 标准由 ITU-T / ISO 定义，本项目仅实现其码流封装与传输。

---

*最后更新：v1.0.0*
