# Intelligent Lighting Control System Pro — Jetson UART 通信协议规范 (v2.3.1)

**应用协议版本** 为 `2.3.1`。下文的 `version` 指二进制帧格式。原版整帧为 v1，支持会话标记的配套固件可协商 v2。参见 [Jetson 客户端](../jetson-nano/README_ZH.md)。
**波特率**：`115200` 8N1（无硬件流控）  
**物理引脚**：
- ESP32-S3 **GPIO 8** (RXD) $\leftarrow$ Jetson Nano **Pin 8** (UART2_TXD / `/dev/ttyTHS1`)
- ESP32-S3 **GPIO 9** (TXD) $\rightarrow$ Jetson Nano **Pin 10** (UART2_RXD / `/dev/ttyTHS1`)
- **GND** $\leftrightarrow$ **Pin 6 / 9 / 14 / 20 / 25 / 30 / 34 / 39** (**必须共地**)

---

## 一、双模流协议架构 (Dual-Mode Stream)

ESP32-S3 接收端 `FrameReceiver` 采用无歧义双模状态机，同一串口线上支持**以换行符分隔的 JSON 文本行**与**固定 16 字节包头的二进制全彩画布数据包**无缝混合交替传输。

```
+-------------------------------------------------------------------------------+
|  JSON 文本模式: {"cmd":"...", ...}\n                                           |
|  二进制模式:   [0x55 0xAA 0x43 0x46] + [12B Header] + [N-Bytes Payload]        |
+-------------------------------------------------------------------------------+
```

---

## 二、二进制画布协议规范 (Binary Canvas Frame)

### 1. 二进制包头结构 (`BinaryHeader`, 16 字节小端序)
```c
#pragma pack(push, 1)
struct BinaryHeader {
    uint8_t  magic[4];       // 0x55, 0xAA, 0x43 ('C'), 0x46 ('F')
    uint8_t  type;           // 0x01: FULL_FRAME, 0x02: CHUNK, 0x03: PIXEL, 0x04: CLEAR
    uint8_t  version;        // 0x01 或 0x02（会话整帧）
    uint16_t frame_seq;      // 16 位循环帧序列号 (0..65535)
    uint16_t payload_len;    // 有效载荷字节数
    uint16_t offset;         // 目标画布字节偏移 (0..767)
    uint16_t flags;          // 标志位
    uint16_t crc16;          // payload 载荷的 CRC16-CCITT 校验码
};
#pragma pack(pop)
```

### 2. 标志位与帧类型
- **Flags**:
  - `0x0001` (`FLAG_COMMIT_NOW`): 请求提交。数据不完整时拒绝提前提交，显示还受手动优先级限制。
  - `0x0002` (`FLAG_AUTO_MODE`): 若无手动控制覆盖，自动将显示模式切为 `PIXEL_CANVAS` (29)。
  - `0x0004` (`FLAG_SKIP_CRC`): 仅 v1 可显式跳过 CRC。v2 始终校验完整载荷。
- **BinaryType**（v2 只支持整帧）
  - `0x01` (`BIN_FULL_FRAME`): v1 的 `payload_len` 为 768，v2 为 804，`offset` 必须为 0，单包直写完整 16×16 RGB888 画面。
  - `0x02` (`BIN_CHUNK_FRAME`): 分块传输，`payload_len <= 384` 且 `offset + payload_len <= 768`。
  - `0x03` (`BIN_SINGLE_PIXEL`): `payload_len == 5`，载荷为 `[x, y, r, g, b]`。
  - `0x04` (`BIN_CLEAR`): `payload_len == 0` 或 `3` (`[r, g, b]`)。

### 3. 会话与回执匹配

客户端发送带独立 `session_id` 和 `owned_canvas: true` 的 `session/start`，根据启动回执选择格式。会话号使用 1 至 35 字节可打印 UTF-8 字符，各次启动不得复用。

| 启动回执 | 二进制整帧载荷，不含 16 字节包头 | 回执匹配 |
| --- | --- | --- |
| 未确认 `owned_canvas` | v1，768 字节 RGB | 仅按帧号，限单发送器 |
| 仅确认 `owned_canvas` | v2，36 字节会话字段加 768 字节 RGB | 旧版仅按帧号，限单发送器 |
| 同时确认 `owned_canvas` 和 `tagged_ack` | v2，804 字节 | `frame_owner` 和 `frame_id` 联合匹配 |

v2 的会话字段在末尾补零至 36 字节。CRC16-CCITT 覆盖会话字段和 RGB。收到完整的 v2 请求后，成功和拒绝回执均使用请求所带的 36 字节字段生成 `frame_owner`（72 个小写十六进制字符），即使旧会话已经失效也不替换为当前 ID。`received_bytes` 只统计 RGB 部分。帧头不完整或超时时可能没有可匹配的回执。更换发送器时，使用同时支持两项确认的固件和客户端。

JSON 点绘、清屏和分块继续使用 `session_id` 与 `req_id`。提供 `crc` 时必须是 0–65535 的整数，零也要校验。旧调用省略字段时保留原行为。

### 4. ESP32 应答回执 (ACK)

以下为 v1 整帧回执示例。

```json
{
  "status": "ok",
  "type": "bin_frame",
  "frame_id": 42,
  "committed": true,
  "displayed": true,
  "received_bytes": 768,
  "mode_overridden": false
}
```
- `committed`: 画面数据是否成功装配入画布内存。
- `displayed`: 固件是否确认已提交到当前显示模式（仅在 `committed && !mode_overridden && mode == 29` 时为 true）。
- `mode_overridden`: 用户是否在手机 App / PC Web 端锁定了人工控制模式。

---

## 三、会话生命周期与心跳机制

为了确保多进程重启、调试连接及断线恢复的健壮性，协议引入了完整的四态会话状态机：

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> ACTIVE : {"cmd":"session","action":"start"}
    ACTIVE --> ACTIVE : {"cmd":"session","action":"heartbeat"} (每 3 秒)
    ACTIVE --> EXPIRED : 超过 15 秒无会话心跳
    ACTIVE --> STOPPED : {"cmd":"session","action":"stop"}
    EXPIRED --> ACTIVE : {"cmd":"session","action":"start"}
    STOPPED --> ACTIVE : {"cmd":"session","action":"start"}
```

1. **会话启动 (`action: "start"`)**:
   - `initial_seq`: 可指定初始帧序号（默认 0），ESP32 会重置序列接收状态，接纳新程序的首帧画面。
   - `mode`: 可请求切入模式（如 `"canvas"` 即 29，`"fingertip"` 即 26）。
   - 若用户正在手机端手动操作，Jetson 启动会话不会暴力抢占屏幕。
2. **周期心跳 (`action: "heartbeat"`)**:
   - 客户端默认每 3 秒发送 `ping` 或 `heartbeat`。普通输入不会续期会话。超过 500 ms 没有新的有效按键输入时，串口看门狗释放长按键，心跳不刷新按键时间。
3. **会话停止 (`action: "stop"`)**:
   - 释放所有按住的游戏按键，清空脏画布缓冲。
   - 仅当 Jetson 持有画布、当前为模式 29 且无手动覆盖时，才回退到彩虹波纹模式。
   - 停止后拒绝旧帧。根据当前状态与归属，客户端可能收到 `session_stopped`、`session_expired` 或 `invalid_session_id`。

---

## 四、多端控制权仲裁规则

1. **用户人工控制优先**：
   - 手机 APK、PC Web、USB 控制台的指令带有用户身份标识，触发 `manual_override = true`。
   - 人工覆盖期间，Jetson 发送的自动模式切换与画布显示均被安全静默（回执中 `mode_overridden = true`，`displayed = false`），保护用户体验不被打扰。
2. **Jetson 自治运行不自锁**：
   - Jetson 通过 UART 发起的模式切换不会置位 `manual_override`，避免将自己后续的画布流锁死。
3. **显式控制权释放**：
   - 用户停止手动操作后，可通过接口或超时释放人工覆盖，Jetson 画面自动恢复正常呈现。

