# Jetson Nano 组员交接指南

本文沿用 v2.3.1 的接线和分工。以下命令对应当前 [客户端](../jetson-nano/README_ZH.md) 和配套固件，使用 [交付包](../jetson-nano.zip) 时从空目录解压。旧固件若未返回 `session_active`，设备自检将无法确认空闲状态。

---

## 一、物理接线指南 (40-Pin Header $\leftrightarrow$ ESP32-S3)

Jetson Nano J41 40-Pin 接线端子采用 3.3V TTL 电平，请使用 3 根母对母杜邦线连接：

| Jetson Nano (J41 端子) | 引脚功能 | 对应设备节点 | ESP32-S3 开发板引脚 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| **Pin 8** | UART2_TXD | `/dev/ttyTHS1` | **GPIO 8** (RXD) | Jetson 发送数据至 ESP32 |
| **Pin 10** | UART2_RXD | `/dev/ttyTHS1` | **GPIO 9** (TXD) | Jetson 接收 ESP32 回执与状态 |
| **Pin 6 / 9 / 14 / 20 / 39** | GND | - | **GND** | **双方必须共地** |

> [!IMPORTANT]
> 1. 电平标准：3.3V TTL，波特率 `115200`，数据位 8，停止位 1，无奇偶校验 (8N1)，无硬件流控。
> 2. 请确保 Jetson Nano 用户具有串口权限：`sudo usermod -aG dialout $USER`（执行后需重新登录生效）。

---

## 二、工程目录结构与依赖安装

解压 `jetson-nano.zip` 后的目录结构：

```text
jetson-nano/
├── config.json              # 默认配置文件（串口波特率、摄像头参数、手势映射）
├── protocol.py              # 通信协议序列化库（含二进制包打包与 CRC16）
├── uart_transport.py        # 串口读线程及 ACK 匹配
├── canvas_stream.py         # 16×16 全彩画布推流器（支持 768 字节 RGB 负载）
├── camera_adapter.py        # 摄像头接入适配层（支持 CSI / USB 摄像头）
├── vision_mapping.py        # 视觉坐标/手势事件映射器（按键边沿检测与离手释放）
├── main.py                  # 统一命令行交互与演示入口
├── README_ZH.md             # 快速参考说明
└── tests/
    └── test_jetson_nano.py  # 客户端自测试套件
```

### 快速初始化环境：
```bash
# 1. 解压交付包
unzip jetson-nano.zip
cd jetson-nano

# 2. 创建 Python 虚拟环境
python3 -m venv venv
source venv/bin/activate

# 3. 安装依赖
python3 -m pip install pyserial
```

---

## 三、快速开始与联调验证

### 1. 运行自检套件
```bash
python3 -m unittest discover -s tests -v
```
此步骤检查本地客户端。串口空闲时可执行 `python3 main.py --port /dev/ttyTHS1 test` 核对 12 项设备响应。全局参数放在子命令之前。

### 2. 交互式命令行控制台
```bash
python3 main.py --port /dev/ttyTHS1 interactive
```
进入控制台后可直接输入指令：
- `ping`：验证双向串口连通性（返回 `{"status":"ok","pong":true}`）。
- `status`：查看 ESP32 当前运行状态与模式。
- `mode 29`：将点阵屏切入自由画布模式。
- `track 0.5 0.5`：发送手势跟随光标（处于屏幕正中央）。

### 3. 运行 16×16 全彩自由画布推流演示
```bash
# 运行极速二进制色彩波纹动画 (12 FPS)
python3 main.py --port /dev/ttyTHS1 canvas --pattern wave --protocol binary --fps 12

# 运行黑客帝国数字雨动画
python3 main.py --port /dev/ttyTHS1 canvas --pattern matrix --protocol binary --fps 12

# 运行壁炉火焰模拟
python3 main.py --port /dev/ttyTHS1 canvas --pattern fire --protocol binary --fps 12
```

---

## 四、组员 AI 视觉算法模型接入位置

`python3 main.py vision --simulate` 生成指尖轨迹，仍通过实际串口发送。`run_vision_demo` 的相机分支预留了推理位置。将自身模型的归一化坐标交给现有 `mapper`，在离手时传入 `visible=False`。

```python
# 在已获得检测结果的循环中调用
mapper.handle_hand_frame(visible=visible, x=x, y=y, pinch=is_pinch, mode="fingertip")
```

---

## 五、常见问题与排除方法

| 现象 | 可能原因 | 解决方法 |
| :--- | :--- | :--- |
| `PermissionError: [Errno 13] Permission denied: '/dev/ttyTHS1'` | Linux 用户未加入 `dialout` 用户组 | 执行 `sudo usermod -aG dialout $USER` 并注销重登。 |
| 发送指令后超时无响应 (`timeout`) | 1. 杜邦线未接对；<br>2. 双方未共地；<br>3. 端口占用。 | 检查 Pin 8 (TX) 接 ESP32 GPIO 8 (RX)，Pin 10 (RX) 接 ESP32 GPIO 9 (TX)，并确保 GND 紧密相连。 |
| 动画正常推送但屏幕显示用户模式 (`displayed: false`) | 手机 App 或 PC 端正在手动操作控制灯板 | 手机 App 释放控制或切回普通灯效后，Jetson 画面将自动恢复呈现。 |
| 运行程序报错 `Failed to open hardware camera` | 未插入摄像头或相机索引错误 | 若无实体摄像头需体验功能，请使用 `python3 main.py vision --simulate`。 |

