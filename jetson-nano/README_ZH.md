# Jetson Nano 与 ESP32-S3 串口交互

本目录提供 Python 串口客户端、16×16 画布发送器和手势映射接口。串口使用与当前客户端配套的 ESP32-S3 固件。`vision --simulate` 生成模拟指尖轨迹。真实相机入口提供采集与模型接入位置，接入自己的检测器后可将手势、深度或人脸信号传给 `VisionMapper`。

---

## 一、 硬件接线说明

Jetson Nano J41 40-Pin 扩展排针与 ESP32-S3 连接方式：

| Jetson Nano (J41) | 功能 | ESP32-S3 引脚 | 说明 |
|---|---|---|---|
| **Pin 8 (UART1 TX)** | TXD 发送 | **GPIO 8 (RX)** | Jetson 发送数据至 ESP32 |
| **Pin 10 (UART1 RX)** | RXD 接收 | **GPIO 9 (TX)** | ESP32 回传 ACK/状态至 Jetson |
| **Pin 6 (GND)** | 地线 | **GND** | 必须共地！ |

> [!IMPORTANT]
> 1. 双方通信电平均为 **3.3V TTL**，严禁接 5V！
> 2. 默认波特率为 **115200 bps, 8N1**，无流控。
> 3. Jetson Linux 对应串口设备节点通常为 `/dev/ttyTHS1`。

---

## 二、 Linux 环境准备

### 1. 串口权限设置
在 Jetson Nano 终端中运行：
```bash
# 将当前用户加入 dialout 组以获得免 root 串口权限
sudo usermod -aG dialout $USER

# 若 /dev/ttyTHS1 被 nvgetty 系统服务占用，禁用该服务：
sudo systemctl stop nvgetty
sudo systemctl disable nvgetty
```
修改完成后请**注销并重新登录**（或重启 Jetson）。

### 2. Python 依赖
从压缩包所在位置运行 `unzip jetson-nano.zip`，进入 `jetson-nano` 目录。真实串口需要 pyserial。使用摄像头时还需要适用于该平台的 OpenCV。
```bash
python3 -m pip install pyserial
# 可选（如果有物理摄像头）：
# sudo apt-get install python3-opencv
```

---

## 三、 使用模式

全局参数放在子命令之前，例如 `python3 main.py --port /dev/ttyTHS1 interactive`。交互控制台与演示在会话获确认后运行。退出时只结束本次会话。带编号的停止和心跳须与活动编号一致，旧客户端省略编号的命令保留原语义。

### 1. 交互式调试控制台 (Interactive)
```bash
python3 main.py interactive
```
支持输入以下命令并实时查看 ESP32 回包：
- `ping`：测试双向连通性与时延。
- `status`：查询当前显示模式、亮度、街机游戏与画布状态。
- `caps`：查询 ESP32 固件能力特性集与硬件分辨率（16×16）。
- `mode 1`：切换到红灯（或输入 `mode 17` 切换到桌宠）。
- `b 20`：调整亮度（0-60）。
- `arcade select 33`：选择贪吃蛇游戏。
- `arcade start`：启动游戏。
- `arcade in right`：发送右移手柄按键。
- `pixel 7 7 255 128 0`：在第 (7, 7) 坐标点亮一个橙色像素。
- `clear`：清空画布。

### 2. 动态像素动画演示 (Canvas Demo)
在 Jetson 上实时生成 16×16 动画并推送到 ESP32（模式 29）：
```bash
# 运行波浪动画，默认按 12 FPS 调度二进制帧
python3 main.py canvas --pattern wave --protocol binary

# 运行经典绿黑代码雨 (Matrix Rain)
python3 main.py canvas --pattern matrix --protocol binary

# 运行真实热对流火焰模拟 (Fire)
python3 main.py canvas --pattern fire --protocol binary

# 运行发光弹跳光球 (Ball)
python3 main.py canvas --pattern ball --protocol binary
```

### 3. 模拟指尖轨迹 (Vision Demo)
```bash
# 模拟摄像头输入，保留真实串口
python3 main.py vision --simulate
```

### 4. 自动化连通性诊断自检 (Test)
```bash
python3 main.py test
```
自检先查询 `session_active`，只在空闲时新建诊断会话，完成后关闭。它会发送实际模式、亮度、视觉和画布命令。模式 17 要求执行回执和读回一致，人工优先时报告该项未通过。旧固件若未返回会话状态，请先核对版本。

`python3 -m unittest discover -s tests -v` 在本机测试协议和客户端逻辑。`--simulate-uart` 仅供检查命令流程，不能提供板端回执。`--simulate-uart test` 会明确退出。每帧 RGB 数据为 768 字节，JSON 分块接受 2 至 16 块，默认 2 块。`committed` 表示已提交，`displayed` 才表示回执确认显示。


---

## 四、 组员二次开发指南

组员只需编写 Python 代码即可实现自己的新功能：

### 1. 接入自己的视觉/手势模型
打开 [`vision_mapping.py`](vision_mapping.py)，在 `handle_hand_frame` 或 `handle_gesture` 中接入你的模型推理输出：
```python
# 示例：检测到右手食指在 (x, y)
mapper.handle_hand_frame(visible=True, x=0.5, y=0.5, mode="fingertip")

# 示例：手移出画面或丢失，只需传入 visible=False，系统会自动触发按键安全释放：
mapper.handle_hand_frame(visible=False, mode="arcade")
```

### 2. 编写自己的全新像素动画

`CanvasStreamer.start()` 默认每次生成独立的会话号，迟到的心跳和停止请求不会影响后续会话。显式指定 `session_id` 时，请为不同会话使用不同编号。`send_pixel()` 与 `clear()` 分别检查 `executed` 与 `cleared`。当手动操作优先时，两者均返回 `False`，可通过 `is_overridden` 和 `last_reply` 查看原因。

新客户端和固件在启动回执中确认 `owned_canvas` 后，像素、清屏与分块指令带上会话号。二进制整帧使用版本 2，在 768 字节 RGB 数据前加 36 字节的会话号字段（UTF-8，末尾补零），CRC16 覆盖两部分。固件在更新帧序号前检查会话，过期发送器不能占用新帧号。未协商时保留版本 1。

若启动回执还包含 `tagged_ack: true`，固件在成功和拒绝回执中都回传该请求的 `frame_owner`，客户端按它和 `frame_id` 匹配。旧版或未调用 `start()` 时请使用单发送器。JSON 分块即使 `crc` 为零也要校验。默认每 3 秒发送心跳，超过 15 秒无心跳则会话过期。游戏按键超过 500 ms 无新输入时自动释放，心跳不延长按键状态。完整协议见主仓库 `docs/jetson_uart_protocol_final.md`。

打开 [`canvas_stream.py`](canvas_stream.py)，使用 `streamer.send_binary_frame(colors)`：
```python
from canvas_stream import CanvasStreamer
from uart_transport import JetsonUartTransport

transport = JetsonUartTransport(port="/dev/ttyTHS1")
streamer = CanvasStreamer(transport)
try:
    if not streamer.start(mode_name="canvas"):
        raise RuntimeError("Canvas session not confirmed")
    if not streamer.send_binary_frame([(255, 0, 0)] * 256):
        raise RuntimeError("Canvas frame not committed")
    print("Displayed:", streamer.is_displayed)
finally:
    if streamer.session_id:
        streamer.stop()
    transport.close()
```
