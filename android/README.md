# Android 端 · WiFi 摄像头 v1.0.0

把闲置平板 / 旧手机变成电脑的高清摄像头：相机画面在平板本地硬编码为 H.264，
通过局域网 UDP 发给电脑端（`pc/`），注册成虚拟摄像头供微信 / 腾讯会议 / 钉钉使用。
**不走云、不上传画面、无需输入 IP（自动发现，保留手动 IP 兜底）。**

- 应用名：**WiFi 摄像头**
- 包名：`com.wificam.bridge`（旧版 `com.example.wifibridge` 已废弃，两版可共存，建议卸载旧版）
- 版本：`1.0.0`（versionCode `1`）
- 最低 / 目标 API：26（Android 8.0）/ 34（Android 14）
- 纯平台组件（无 AndroidX / Material AAR），APK ≈ 49 KB

## 一、产物与安装

```
release/WiFiCamera-Android-v1.0.0.apk   发布签名 APK（v2 + v3 签名；minSdk 26 无需 v1；约 49 KB）
```

```powershell
# 方式 1：adb 安装
D:\AndroidSdk\platform-tools\adb.exe install -r "release\WiFiCamera-Android-v1.0.0.apk"

# 方式 2：把 APK 传到平板，点击安装
# 需在「设置 → 安全 → 更多安全设置 → 安装外部来源应用」中允许文件管理器安装
```

首次打开会一次申请 **相机** + **通知** 权限：

- 相机：必需，否则无法采集画面；
- 通知（Android 13+）：可选，用于显示「推流中」常驻通知（前台服务）；拒绝也能推流，只是看不到状态通知。

若使用华为 / 鸿蒙平板，建议把应用电池策略设为**不受限制**（设置 → 应用 → WiFi 摄像头 → 电池 → 不受限制），
否则切到微信 / 会议软件后可能被系统冻结相机。

## 二、使用流程

1. 电脑端先启动「WiFi 摄像头」（`pc/`，PC ≥ 1.0.0），确保与平板在**同一 WiFi**；
2. 平板打开「WiFi 摄像头」→ 自动搜索同一 WiFi 下的电脑（约 1 秒出结果，最多扫 10 秒）；
3. 点一下电脑名称 → 立即开始推流（无需输入 IP）；点「手动输入 IP」可兜底；
4. 推流中保持亮屏；点「断开连接」、按返回键、或在通知栏点「断开」结束推流；
5. 电脑端把会议软件摄像头选成 `Unity Video Capture`。

> 兜底：搜不到电脑时在「手动输入 IP」填电脑的局域网 IP（例如 `192.168.1.100`），点「连接」。
> 常见原因：不在同一 WiFi、路由器开了 AP 隔离、电脑防火墙拦截、PC 端未启动。
> 手机开热点给电脑用也是可行的：此时广播可能不通，请用「手动输入 IP」（电脑在热点网段的 IP）。

## 三、界面（单屏深色）

- **扫描态**：标题 + 状态卡（「正在寻找电脑…」/「发现 N 台电脑」/「未找到电脑」/「推流失败」）+ 电脑列表（点击即连）+「重新搜索」+「手动输入 IP」；
- **推流态**：预览 Surface + 状态（「● 推流中」「已连接 我的电脑 · 30fps」+ 已发送统计）+「断开连接」；
- 返回键 = 断开并回到扫描态；从最近任务划掉 App 会自动停止推流（`stopWithTask`）；
- 切到其他 App 时前台服务继续推流；回到 App 后预览 Surface 会自动重新挂到采集会话（不中断推流，`CameraStreamer.updatePreviewSurface`）；
- 屏幕常亮（`FLAG_KEEP_SCREEN_ON`），熄屏会暂停采集；权限申请、失败原因均为中文提示。

## 四、架构

```
Camera2 (1280x720 @30fps)
    ↓ Surface 零拷贝
MediaCodec 硬编 H.264 (3 Mbps VBR, 2s 关键帧, Annex-B)
    ↓ 每个 IDR 前补 SPS/PPS（CameraStreamer 内修复）
UDP 分片发送 (47800, ≤1200 字节/包, 20 字节 WBR1 头)

发现：UDP 47802  WBD2 DISCOVER（广播，1s 重发，≤10s）⇄ WBD2 PC（单播回复）
推流开始：UDP 47802  单播一次 WBD2 HELLO <平板名>
```

- **前台服务**：`StreamingService`（`foregroundServiceType="camera"`）持有采集与发送，切到其他 App 时不被冻结；
- **SPS/PPS 修复**：`MediaCodec` 只在流开头输出一次 codec-config，`CameraStreamer` 会缓存 SPS/PPS 并在每个关键帧前补上，接收端晚加入或丢包后仍可解码；开始推流时立即请求同步帧；
- **帧号**：每次开始推流从 0 重新计数（推流端重启后 PC 端按协议自动复位）。

## 五、源码

```
android/app/src/main/
├── AndroidManifest.xml                 包名/权限/单 Activity/前台服务
├── java/com/wificam/bridge/
│   ├── Discovery.java                  WBD2 发现：广播 DISCOVER、解析 PC 回复、HELLO（纯 Java，可 JVM 自测）
│   ├── MainActivity.java               单屏 UI：扫描态 ⇄ 推流态、权限、电脑列表、手动 IP、会话管理
│   ├── CameraStreamer.java             Camera2 + MediaCodec 硬编 + AVCC→Annex-B + SPS/PPS 修复
│   ├── UdpVideoSender.java             WBR1 视频分片发送（UDP 47800）
│   └── StreamingService.java           前台服务、通知、HELLO、失败处理
└── res/
    ├── layout/activity_main.xml        单屏（扫描态 + 推流态两个容器）
    ├── layout/item_computer.xml        电脑列表项（点击整行连接）
    ├── drawable/                       深色卡片/输入框/按钮/状态胶囊/通知图标/启动图标
    └── values/                         colors / strings / themes
```

## 六、协议

完整规范见 [`../docs/PROTOCOL.md`](../docs/PROTOCOL.md)，PC 端参考实现在 `../pc/wificam/`。

### 6.1 设备发现（UDP 47802，UTF-8 单行文本，`\n` 结尾，≤512 字节）

```
平板 → 广播   WBD2 DISCOVER <reqId>\n
电脑 → 单播   WBD2 PC <reqId> <nameB64> <videoPort> <proto>\n
平板 → 单播   WBD2 HELLO <nameB64>\n
```

实现要点（`Discovery.java`）：

- `reqId` 为 8 位小写十六进制随机串；每次扫描一个，回复必须回显同一个 `reqId` 且 `proto == "2"`；
- DISCOVER 同时发往 `255.255.255.255:47802` 和本机各在线网卡的广播地址（去重）；每 1 秒重发，最多 10 秒；
- 扫描期间**持续广播**（支持发现同一局域网内多台电脑），发现的电脑实时回调给界面；用户点击电脑后 `stopScan()` 立即停止；
- 按回复的**源 IP** 作为电脑地址并去重（同一 IP 再次回复时刷新名称，界面只保留一条）；
- `nameB64` 为 UTF-8 的 base64url（无填充）；解码兼容带 `=` 填充与标准 base64 字母表；空名称回退为「电脑 <IP>」；
- 未知 / 畸形 / 超长 / 非法端口 / 非法 base64 的报文全部静默忽略，不崩溃；
- 点击电脑后向该 IP 的 `videoPort`（默认 47800）推流，并向该 IP 的 47802 单播一次 HELLO（平板名取 `Build.MODEL`，失败忽略）。

### 6.2 视频流（UDP 47800，小端）

```
偏移  长度  字段
0     4     MAGIC "WBR1"
4     4     frameNo      uint32 LE
8     2     chunkIdx     uint16 LE
10    2     chunkTotal   uint16 LE
12    8     timestamp    double LE (Unix 秒)
20    N     payload      H.264 Annex-B 访问单元分片（≤1200 字节/包）
```

与 PC 端 v1.0.0 完全兼容（视频层与 v1 兼容，发现 / HELLO 为 v2 新增）。

## 七、构建（手工流水线）

**不要用 Gradle** —— 本机 Gradle 8.7 在 Windows 11 build 26300 上无法初始化（`native-platform.dll` 加载失败）。
使用仓库根目录的 `build_apk.py`（aapt2 + javac + d8 + zipalign + apksigner）：

```powershell
cd wifi-bridge
python -X utf8 build_apk.py            # 发布构建 → release/WiFiCamera-Android-v1.0.0.apk
python -X utf8 build_apk.py --debug    # 调试构建 → android/build/app-debug.apk（复用旧 debug.keystore）
```

脚本会自动探测 `JAVA_HOME`（默认 `D:\AndroidJdk17`）与 `ANDROID_HOME`（默认 `D:\AndroidSdk`），
并把它们传给 `d8.bat` 等子进程（无需事先 `set` 环境变量）。需要 build-tools 34.0.0、android-34 平台、JDK 17。

流水线与自检：

```
aapt2 compile → aapt2 link (--version-code/--version-name) → javac → d8
→ 写入 classes.dex → zipalign → apksigner → 自检
```

`build_apk.py` 构建后自动自检（任一失败则构建失败）：

1. `apksigner verify --verbose --print-certs`：v2 / v3 签名与证书；
2. `zipalign -c 4`：4 字节对齐；
3. APK 结构 + `classes.dex`：含 `Discovery/MainActivity/StreamingService/CameraStreamer/UdpVideoSender`，含 `WBD2 DISCOVER/HELLO`，无 `com.example.wifibridge` 残留；
4. `aapt2 dump badging`：包名 `com.wificam.bridge`、versionName `1.0.0`、versionCode `1`、minSdk 26 / targetSdk 34、8 项权限、launchable-activity `com.wificam.bridge.MainActivity`、应用名「WiFi 摄像头」。

已知构建坑（脚本已规避）：

- `aapt2` 对含中文的绝对路径输入不可靠 → 以 `android/app` 为 cwd，输入/输出用相对路径；
- `javac` 不能用 `@argfile`（JDK17 按 GBK 解码 UTF-8 argfile，中文路径乱码）；
- 不能用 `-bootclasspath android.jar`（缺 `LambdaMetafactory`，lambda 编译失败），用 `-classpath android.jar` + JDK 平台类，由 d8 脱糖；
- 清除 `android/build` 中间产物时单独保留 `debug.keystore`，不会覆盖旧调试密钥。

## 八、签名

### 8.1 发布密钥（生成一次后复用，升级必须用同一密钥）

| 项 | 值 |
|---|---|
| 密钥库 | `android/keystore/wificam-release.jks`（PKCS12，**不随仓库提交**） |
| 别名 alias | `wificam` |
| 口令 | 见 `build_apk.py` 中 `RELEASE_KS_PASS`（本地自签名约定，非机密；密钥库本身才需要保密） |
| 算法 / 有效期 | RSA 2048 / SHA256withRSA，10000 天 |
| 证书 DN | `CN=WiFi Camera, OU=WiFiCam, O=WiFiCam, L=Shanghai, C=CN` |

- 首次执行 `python build_apk.py` 若缺少密钥库会自动生成；之后一直复用（脚本不会覆盖已有密钥库）；
- **维护者请本地备份 `android/keystore/wificam-release.jks`**：丢失后新包无法覆盖安装旧版本（签名不一致），只能卸载重装；
- 密钥库已由 `.gitignore` 排除，**请勿提交到公开仓库**；其他人自行构建会生成自己的密钥，签名不同，无法覆盖安装官方发布的 APK；
- APK 为自签名，安装需允许未知来源；Windows 端 exe 未购买代码签名证书，首次运行可能触发 SmartScreen。

### 8.2 调试密钥

`android/build/debug.keystore`（alias `androiddebugkey` / 密码 `androiddebug`）为调试密钥；
`--debug` 构建会复用它（缺失时才重新生成）。调试签名 APK 仅用于开发，不要用于分发。

## 九、权限

| 权限 | 类型 | 用途 |
|---|---|---|
| `CAMERA` | 运行时（必需） | 采集画面 |
| `POST_NOTIFICATIONS` | 运行时（Android 13+，可选） | 推流状态常驻通知 |
| `INTERNET` | 普通 | UDP 视频 + 发现 |
| `ACCESS_NETWORK_STATE` / `ACCESS_WIFI_STATE` | 普通 | 枚举网卡广播地址 / 网络状态 |
| `CHANGE_WIFI_MULTICAST_STATE` | 普通 | 局域网广播兼容性预留（不获取 MulticastLock） |
| `FOREGROUND_SERVICE` / `FOREGROUND_SERVICE_CAMERA` | 普通 | 前台服务保活相机 |

未申请存储、位置、麦克风权限；无后台联网上报（所有流量仅局域网 UDP）。

## 十、常见问题

**Q1：一直显示「未找到电脑」？**
- 确认平板与电脑连的是**同一个 WiFi**（不是访客网络 / 不同频段被隔离）；
- 确认电脑端「WiFi 摄像头」已启动且未被 Windows 防火墙拦截（首次运行需允许「专用网络」）；
- 路由器若开启 **AP 隔离 / 客户端隔离**，设备间广播和单播都不通，请关闭或改用手机热点 + 手动 IP；
- 点「重新搜索」；仍不行就用「手动输入 IP」：在电脑上 `ipconfig` 查 IPv4 地址（如 `192.168.1.100`）填入后点「连接」。

**Q2：点电脑后提示「推流失败」？**
- 相机被其他应用占用：关掉正在用相机的 App（微信视频、相机等）后重试；
- 相机权限未授予：系统设置 → 应用 → WiFi 摄像头 → 权限 → 相机 → 允许；
- 电脑端未启动或 IP 不可达：推流是 UDP，不会立刻报错，但电脑端收不到画面；请检查网络与 IP；
- 提示「无法启动前台服务」：确认相机权限已授予；Android 14 需要 `FOREGROUND_SERVICE_CAMERA`（APK 已声明）。

**Q3：连接成功但预览黑屏 / 电脑端无画面？**
- 确认平板保持亮屏，且系统未冻结应用（鸿蒙：电池 → 不受限制）；
- 检查通知栏常驻通知是否仍在（被系统停止时通知会消失）；
- 电脑端防火墙是否放行 UDP 47800 / 47802；
- 若刚切过后台或网络切换，点「断开连接」再重连一次。

**Q4：切到微信 / 会议软件后画面卡住或黑屏？**
- 保持亮屏；把电池策略设为「不受限制」；不要划掉通知栏的「推流中」常驻通知；返回 App 确认仍在「推流中」。

**Q5：安装失败？**
- 确认已允许未知来源安装；若平板上有旧版 `com.example.wifibridge`（WiFi 摄像头桥接），新旧包名不同可共存，建议先卸载旧版避免混淆；
- 同包名覆盖安装需签名一致：请使用同一份 `android/keystore/wificam-release.jks` 构建的新包；
- 最低 Android 8.0；鸿蒙 4.2 可直接安装。

**Q6：怎么断开？**
- 推流态点「断开连接」、按返回键、或在通知栏点「断开」；从最近任务划掉 App 也会停止推流。

**Q7：会不会上传画面 / 需要联网？**
- 不会。仅局域网 UDP 明文传输，无云端、无统计、无账号。公共 WiFi 下可能被嗅探，建议家庭 / 可信网络使用。

## 十一、调试与自测

- 协议自测：`Discovery.java` 为纯 Java 实现（不依赖 `android.*`），可直接用 JDK 编译，配合 `pc/wificam/discovery.py` 的 `DiscoveryServer` 做本机广播联调（`DISCOVER → PC 回复 → 解析/去重`、`HELLO`、畸形报文忽略、1 秒重发、超时、`stopScan`）；
- 真机验证清单（本机无 Android 设备 / 模拟器，以下需在真机确认）：
  - [ ] 首次启动权限弹窗（相机 + 通知）与拒绝后的提示；
  - [ ] 自动发现电脑并在约 1 秒内列出，点击后 2 秒内出预览、PC 端出画面；
  - [ ] 手动 IP 连接、断开重连、返回键断开、通知栏断开、划掉任务栏停止；
  - [ ] 切到微信 / 会议软件后画面持续；灭屏恢复；鸿蒙电池策略；
  - [ ] 不同 WiFi / 防火墙 / AP 隔离场景的错误提示；
  - [ ] 连续运行 30 分钟稳定性与内存。

## 十二、本期范围与已知限制

- 不含语音 / 音频回传、多平板同时推流、录制（见 `docs/DESIGN.md` 路线图）；
- 发现基于 UDP 广播：部分路由器 AP 隔离、企业网或手机热点场景可能收不到广播，此时用「手动输入 IP」；
- 目标设备以平板为主（横屏单屏）；小屏手机横屏时扫描态列表区域会较紧凑；
- APK 体积约 45 KB（设计预估 ≈25 KB，实际因新增发现逻辑与深色 UI 资源略有增加，仍属轻量）；
- 真机 UI 渲染、Camera2 兼容性与前台服务行为尚未在本机实测（无设备/模拟器），仅完成编译、协议联调与 APK 静态自检。
