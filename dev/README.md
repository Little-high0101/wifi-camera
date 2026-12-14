# dev/ · 开发与调试工具

| 文件 | 用途 |
|---|---|
| `sim_tablet.py` | **模拟平板**：广播发现 PC → 发 HELLO → 推 H.264 测试流。用于无真机联调。 |
| `legacy/` | 第一版原型脚本，保留备查（已不参与 v1.0.0 构建与分发） |

## sim_tablet.py

```powershell
# 先启动 PC 端（任意一种）
cd pc; python -X utf8 run.py            # GUI
# 或 python -X utf8 run.py --headless

# 另一个终端
python -X utf8 dev\sim_tablet.py --seconds 15
```

选项：

| 参数 | 说明 |
|---|---|
| `--seconds N` | 推流时长（默认 15） |
| `--no-disc` | 跳过发现，直接推给 `--ip`（默认 `127.0.0.1`） |
| `--ip` / `--port` | `--no-disc` 时的目标地址与端口 |
| `--no-hello` | 不发送 HELLO（测试电脑端无设备名时的兜底显示） |

依赖 `ffmpeg`（生成测试用 H.264 流）与 Python 标准库；不需要 PyAV。

## legacy/ 说明

| 文件 | 说明 |
|---|---|
| `wifi_bridge_pc.py` | 原型接收端（JPEG/H.264 预览 + 虚拟摄像头），已被 `pc/` 取代 |
| `pc_decoder.py` / `pc_receiver.py` | 原型预览 / 连通性测试脚本 |
| `tablet_simulator.py` / `h264_test_sender.py` | 原型模拟源（JPEG / H.264） |
| `setup_vcam.py` / `register_unitycapture.py` | 原型环境检查 / 手动注册虚拟摄像头（v1.0.0 已自动注册） |
| `tablet_probe.html` | 平板浏览器连通性探测页（排查局域网） |

旧脚本仍在根目录外的独立目录中，可继续单独运行；正式使用请以 `release/` 与 `pc/` 为准。
