# v1.0.0 发布说明与实测记录

> 从「能跑通的原型」升级为「可供他人使用的产品」的完整改动与验收记录。

---

## 一、相对原型的主要升级

| 维度 | 原型（v0） | v1.0.0 |
|---|---|---|
| 电脑端运行 | 需要 Python + 手动 `pip install` + 脚本 | **单文件 exe**（59 MB），无需 Python |
| 虚拟摄像头 | 需手动运行 `register_unitycapture.py` | **首次启动自动注册**（HKCU，免管理员） |
| 平板连接 | 手动输入 IP | **自动发现**（UDP 47802 广播），点击电脑名即连；保留手动 IP 兜底 |
| 平板 App | 单屏，功能可用但粗糙 | 重做单屏深色 UI：扫描态（状态卡 + 电脑列表）⇄ 推流态（预览 + 状态 + 断开） |
| 包名/应用名 | `com.example.wifibridge` / WiFi 摄像头桥接 | `com.wificam.bridge` / WiFi 摄像头 |
| 签名 | debug 签名 | 发布密钥（已入库，升级需保持一致） |
| 虚拟摄像头空闲表现 | 黑屏/花屏 | 显示「等待平板连接」占位画面 |
| 电脑端内存 | 未知 | 实测 82–106 MB（GUI）、~91 MB（headless，含引导进程） |
| 异常处理 | 少量 | 单实例、推流端重启恢复、缺片超时清扫、错误提示、滚动日志、线程安全退出 |
| 分发物料 | 仅 README | `release/`：exe、APK、使用说明、落地页、第三方许可 |

---

## 二、功能与协议变更

- **新增发现协议（UDP 47802）**：`WBD2 DISCOVER` / `WBD2 PC` / `WBD2 HELLO`，见 `docs/PROTOCOL.md`。
- **视频协议（UDP 47800，`WBR1`）保持不变**：与原型互通，降低回归风险。
- **关键帧补 SPS/PPS**：沿用原型修复（每个 IDR 前补 codec-config）。
- **帧号回绕处理**：大幅回退（>30）判定推流端重启并重置。
- **新增「缺片超时清扫」**：无新包时也会清理等不齐的残帧（原型只在收到后续包时清理）。

---

## 三、开发中发现并修复的问题

### 1. PC 端 `_stop` 覆盖 `Thread._stop`（协作者代码审查发现）

`DiscoveryServer` / `VideoReceiver` 继承 `threading.Thread` 却把 `self._stop` 赋值为 `Event`，
覆盖了 `Thread` 内部方法，导致 `join()`/`is_alive()` 抛 `TypeError`。改为 `_stop_event`，
并把两个线程加入优雅退出流程。

### 2. 缺片帧残留（自测发现）

原型只在收到后续包时检查残缺帧超时；推流中断时残片会滞留。新增 `_sweep()`，
在 `recvfrom` 超时（0.5 s）时清理超过 0.8 s 未凑齐的帧。

### 3. `--windowed` 下 `sys.stderr` 为 `None`

PyInstaller 窗口模式没有控制台，日志的 `StreamHandler` 会报错。已加保护。

### 4. `gui.py` 语法错误导致 PyInstaller 静默排除模块

一次编辑失误把两行合并，PyInstaller 仅在 warn 文件里写
`invalid module named wificam.gui`，运行时才提示
`No module named 'wificam.gui'`。已在 `build_pc.py` 增加构建前 `compileall` 语法检查，
并确认打包无 `wificam` 相关警告。

### 5. 单文件 exe 在工作区（DSH 沙箱）内报「Could not create temporary directory!」

PyInstaller 单文件运行时要把自身解压到 `%TEMP%\_MEI*`。在本机开发环境的工作区目录内启动的 exe
无法创建该目录，弹错并挂起；复制到工作区外（如其他目录或另一磁盘）后完全正常。
经对照实验确认与路径长度、中文、盘符无关，仅与「是否位于该开发工作区」有关，
判断为开发环境沙箱特性，**普通用户下载后放在任意目录不受影响**。

### 6. 鸿蒙平板上推流正常但解码 0 帧（原型阶段，v1.0.0 保留修复）

MediaCodec 只在流开头发一次 codec-config，关键帧不带 SPS/PPS。平板端缓存并补到每个关键帧前。
详见 `README.md` 的「关键设计」与 `docs/PROTOCOL.md` §3.2。

---

## 四、验收记录（在本机实测）

### 4.1 PC 端协议自测

```
python pc/tests/test_protocol.py   →   通过 28 项，失败 0 项
  覆盖：base64url 往返/非法输入、DISCOVER 回复格式与 reqId、
        畸形包忽略、HELLO、发现线程 join、分片乱序重组、
        迟到帧、帧号回退重启、HELLO 重置/空闲回退短会话恢复、缺片超时丢弃、
        线程 join、SPS 识别、720p→1080p 缩放
```

### 4.2 打包 exe 端到端（工作区外副本）

```
启动耗时：约 2.4 s（首行日志 19:49:23.771，启动 19:49:21.344）
发现：模拟平板发现「我的电脑」(局域网 IP / 127.0.0.1)
HELLO：收到「模拟平板」
接收：30.0 fps · 3.0 Mbps · 丢帧 0 · 迟到 0 · 解码 348 帧（12 s）
虚拟摄像头：ffmpeg 抓 12 帧，有效 10 帧，200 万彩色像素
内存：headless 91 MB（+ 引导进程 10.4 MB）；GUI 空闲 82.5 MB、推流 106 MB
单实例：第二实例日志「已有实例在运行」并退出
占位画面：空闲抓帧均值 21.7（非黑）
推流端重启：日志「检测到推流端重启（帧号回退），已重置重组状态」，随后恢复 30 fps
```

### 4.3 GUI 截图验证

`docs/pc-app-streaming.png`（736×679）：
- 背景色匹配 193,174 像素（深色主题正常渲染）
- 预览区彩色像素 252,460（正在显示推流画面）

### 4.4 Android 端（静态自检，真机待验）

```
APK：release/WiFiCamera-Android-v1.0.0.apk
大小 49.2 KB（含发现逻辑、相机能力回退与深色 UI 资源）
包名 com.wificam.bridge / versionName 1.0.0 / versionCode 1
minSdk 26 / targetSdk 34 / application-label「WiFi 摄像头」
签名：v2 + v3 通过（v1 未启用；minSdk 26 无需 v1）（发布密钥 SHA-256 9ff98dfb…412a4）
zipalign 通过
dex 含 Discovery/MainActivity/StreamingService/CameraStreamer/UdpVideoSender
    及 WBD2 DISCOVER / WBD2 PC / WBD2 HELLO / WBR1
发现协议：协作者用真实 UDP 与 PC 端 DiscoveryServer 本机联调 7 组通过
```

---

## 五、已知问题与待验证

1. **v1.0.0 Android APK 未在真机验证**（本机无设备/模拟器）：
   UI 实际渲染、首次权限弹窗、相机预览挂接、前台服务保活、鸿蒙电池策略、
   应用图标显示等，需真机冒烟（清单见 `android/README.md` §11）。
   视频链路与发现协议沿用已验证实现，风险可控。
2. **音频**：v1.0.0 不传输声音。
3. **代码签名**：exe 未购买证书，SmartScreen 可能提示；APK 为自签名，需允许未知来源。
4. **局域网明文**：协议未加密。
5. **工作区内 exe 启动失败**：见上文问题 5，仅影响本机开发环境。
6. **局域网发现依赖广播**：部分路由器/校园网 AP 隔离会拦截，需用「手动输入 IP」兜底。

---

## 六、升级与兼容

- 原型（`com.example.wifibridge`）与本版（`com.wificam.bridge`）包名不同，可并存安装；
  建议卸载旧版。
- 视频协议 `WBR1` 未变：旧接收端可接收新 APK 的视频流（但不支持新发现协议）。
- 发布密钥 `android/keystore/wificam-release.jks`（别名 `wificam`，口令见 `build_apk.py`；密钥库本身不随仓库分发）：
  **后续版本升级必须使用同一密钥**，否则无法覆盖安装。维护者请本地备份该密钥库。

---

## 七、独立代码审查与修复

发布前做了一次只读独立审查（PC 端 + Android 端 + 文档），共提出高 1 / 中 7 / 低 9 项。
以下为已修复项；未修项在末尾列出。

### 已修复

| 级别 | 问题 | 修复 |
|---|---|---|
| 高 | `--unregister` 的 `winreg.DeleteKeyEx` 参数顺序错误 → 删除全部失败却报成功 | 改为 `DeleteKeyEx(HKCU, path, KEY_WOW64_64KEY, 0)`；返回失败数并据实提示；同时清理释放的 DLL 目录；文档改为「先 `--unregister` 再删 exe」 |
| 中 | Android 推流中切后台：预览 Surface 销毁但采集会话仍引用它 → 可能停流 | `surfaceDestroyed` 调用 `updatePreviewSurface(null)`，`CameraStreamer` 支持 null → 重建「仅编码」会话；回前台再挂回预览 |
| 中 | 相机 `openCamera` 过程中取消/断开 → `CameraDevice` 泄漏、摄像头被占死 | `onOpened` 先判 `running`，已停止则立即 `device.close()` |
| 中 | 硬编码 AF 模式与 30fps 范围，部分机型不支持 → 请求被拒、静默 0 帧 | 读取 `CONTROL_AF_AVAILABLE_MODES` / `CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES` 做回退；注册 `CaptureCallback`，连续失败 30 次提示错误 |
| 中 | 端口 47800/47802 绑定失败仅在日志里，界面永远「等待连接」 | 线程暴露 `bound`/`bind_error`；`start()` 等待并写入界面错误提示；Windows 不再使用 `SO_REUSEADDR`（避免冲突绑定假成功） |
| 中 | 短会话重启（上次帧号只到 0..29，新会话从 0 起）首帧被当迟到丢弃 | HELLO 触发 `reset_stream()`；空闲 >1.5s 后帧号回退、来源 IP 变化也视为新会话 |
| 中 | 关键帧只带 SPS 不带 PPS 时，两端共同导致永久 0 帧 | Android 关键帧缺 SPS 或 PPS 任一即补完整缓存；PC 解码器缓存 SPS/PPS，遇到 SPS-only 关键帧补上缓存 PPS 再重置 |
| 中 | 防火墙指引只提「专用网络」，Wi-Fi 为「公用网络」时全链路不通 | 文档/落地页改为「专用与公用网络都勾选」，并补充将 Wi-Fi 设为专用网络的步骤 |
| 低 | 视频头时间戳用 `presentationTimeUs` 而非 Unix 秒 | 改为 `System.currentTimeMillis()/1000.0` |
| 低 | 文档称「v1+v2+v3 签名」，实测 v1=false | 统一改为 v2+v3（minSdk 26 无需 v1） |
| 低 | `DESIGN.md` 路径/产物名与实际不符、`release/性能记录.md` 不存在 | 已对齐实际结构与产物 |
| 低 | 换平板时可能沿用旧设备名 | 只信任当前 IP 对应的 HELLO 名称，否则显示 IP |
| 低 | AVCC/Annex-B 判定边界（首 NAL 长度 256–511 可能误判） | 3 字节起始码歧义时按「能否完整按 AVCC 消费」判定 |
| 低 | 旧 DLL 被会议软件占用时覆盖失败导致启动中断 | 捕获复制异常：已有可用文件则继续使用，否则友好报错 |
| 低 | 单实例互斥量实现细节（未设 restype / 未 CloseHandle） | 保持现状（实测可用），记录为后续优化 |
| 低 | 矢量图标作启动图标，部分 OEM 桌面可能不显示 | 保留；已列入真机验证清单（可后续补 mipmap PNG） |
| 低 | 使用说明无反馈入口 | 补充「附日志反馈给分享者」 |

### 新增自测

- 协议自测 26 → **28 项**：新增「HELLO 重置后短会话恢复」「空闲后帧号回退可恢复」。
- 真机/模拟复测：见下节（打包 exe 重新验收）。

### 修复后复测（最终产物）

```
协议自测                 → 28/28 通过
--unregister             → HKCU 注册项清空、DLL 目录清理、exit 0；再次启动自动恢复注册
端口冲突（占用 47802）    → 界面错误状态：发现端口 47802 监听失败（可能被其它程序占用）
exe 正常链路（工作区外）  → 12 秒推流：30.0 fps / 3.0 Mbps / 丢 0 / HELLO 触发重置 1 次 /
                            解码 156 帧；虚拟摄像头抓帧 10 帧有效 8 帧
GUI exe                  → 窗口标题「WiFi 摄像头」正常，空闲 82 MB + 引导进程 10 MB
APK                      → 49.2 KB，v2+v3 签名、zipalign、badging 校验通过
```

### 仍待真机确认

- M1（切后台重建会话）、M3（AF/FPS 能力回退与采集失败回调）、矢量图标显示，
  均需在真实 Android/鸿蒙设备上验证（`android/README.md` 第 11 节清单）。

