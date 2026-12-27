# Intelligent Lighting Control System Pro — Jetson 组员独立开发与交接手册

**文档编号**：HANDOFF-20261111-PRO-MASTER  
**原交接基线** Pro v2.3.1<br>
**交接对象**：Jetson Nano 视觉与端侧算法开发组员  

---

## 一、系统分工

ESP32-S3 执行灯板渲染、画布接收和游戏逻辑。PC 处理语音和网页交互。Jetson 通过 UART 发送命令和画面，视觉模型由组员接入。下面的例子对应[当前客户端](../jetson-nano/README_ZH.md)与配套固件，原交接版本的历史记录另存。

## 二、 物理硬件引脚连接指南

Jetson Nano J41 40-Pin 排针与 ESP32-S3 之间的连接极其简单，只需 3 根杜邦线：

```
Jetson Nano (J41)                       ESP32-S3-N16R8 开发板
+-----------------------+               +-----------------------+
| Pin 8  (UART1 TXD)    | ------------> | GPIO 8 (UART RX)      |
| Pin 10 (UART1 RXD)    | <------------ | GPIO 9 (UART TX)      |
| Pin 6  (GND 地线)     | ============= | GND   (公共地)        |
+-----------------------+               +-----------------------+
```

> [!CAUTION]
> **切记务必共地 (Pin 6 连接 ESP32 GND)**！如果不接公共地线，两块开发板的地电位不同将导致串口误码率激增甚至无法识别帧头。

---

## 三、 Jetson 端快速上手与环境初始化

### 1. 解压交付包
从仓库根目录拷贝 `jetson-nano.zip` 至 Jetson Nano Linux 桌面或工作目录并解压：
```bash
unzip jetson-nano.zip
cd jetson-nano
```

### 2. 串口免 Root 权限与系统服务排查
```bash
# 加入 dialout 用户组
sudo usermod -aG dialout $USER

# 禁用占用 /dev/ttyTHS1 的默认串口终端服务
sudo systemctl stop nvgetty
sudo systemctl disable nvgetty
```
修改完成后**注销并重新登录**。

### 3. 安装依赖
```bash
python3 -m pip install pyserial
```

---

## 四、 组员核心任务与 Python 开发接口

组员在 Jetson 上的全部工作均被封装在纯 Python 层，无需触碰底层 C/C++。

### 1. 推送原创 16×16 像素动画（无需重烧 ESP32！）
组员可以使用 `canvas_stream.py` 中的 `CanvasStreamer` 发送 16×16 RGB 数据。

```python
import time
from uart_transport import UartTransport
from canvas_stream import CanvasStreamer

# 1. 建立串口连接并开启会话 (自动完成心跳守护与序列号同步)
transport = UartTransport(port="/dev/ttyTHS1", baudrate=115200)
streamer = CanvasStreamer(transport)
if not streamer.start(mode_name="canvas"):
    transport.close()
    raise RuntimeError("Canvas session not confirmed")

# 2. 连续推送 16×16 RGB 像素画面 (768 字节)
try:
    while True:
        # 组员在此处自行生成 256 颗 RGB 像素 (768 字节的 bytes 对象)
        rgb_data = bytes([255, 0, 0] * 256) # 示例：全屏纯红
        
        # 以 12 FPS 流水线模式推送
        if not streamer.send_full_frame(rgb_data, auto_mode=True):
            break
        time.sleep(1.0 / 12)
finally:
    streamer.stop()  # 仅在当前画布属于 Jetson 且没有人工覆盖时切回彩虹波
    transport.close()
```

### 2. 接入真实视觉模型（摄像头与 MediaPipe/YOLO）
`run_vision_demo` 提供摄像头帧与模型接入点。`vision --simulate` 生成模拟轨迹。可在真实模型返回归一化坐标后调用 `mapper.handle_hand_frame`，或使用 `CommandBuilder.track(x, y, visible=True)` 构造命令并通过 `transport.send_line` 发送。

---

## 五、 常见问题与联调排障

| 异常现象 | 可能原因 | 解决办法 |
| :--- | :--- | :--- |
| 发送指令后串口超时无应答 (`timeout`) | 1. 串口引脚反接；<br>2. 双方未共地；<br>3. `nvgetty` 占用了端口。 | 检查 Pin 8 接 GPIO 8，Pin 10 接 GPIO 9，Pin 6 接 GND；确认已执行 `sudo systemctl stop nvgetty`。 |
| 动画正常推送但灯板不显示画面 (`displayed: false`) | 手机 App 或 PC 端正在手动操作控制灯板（人工独占锁激活） | 手机端释放手动操作或切回自动灯效后，Jetson 画面将自动恢复呈现。 |
| `stale_frame_id` | 复用了旧序号 | 先确认会话建立，再按序发送。退出时停止本次会话。 |
| 无法打开摄像头 | 相机路径或索引不匹配 | 核对设备或运行 `python3 main.py vision --simulate` 测试模拟输入。 |

