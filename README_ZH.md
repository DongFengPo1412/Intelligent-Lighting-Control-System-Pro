# Intelligent Lighting Control System — Pro

**2026 年 11 月系统验证记录。** 11 月 5 日的灯板检查与 APK 2.0.4 构建属于早期里程碑。后续报告记录了 ESP32-S3、PC 与 Android 上的部分灯效、语音音频、相机互动、街机控制和画布实测。结果适用于报告中的版本和设备，Jetson UART 不在验收范围内。11 月 19 日补充了六章演示脚本。[实机验收记录](docs/PRO_FULL_HARDWARE_ACCEPTANCE.md) · [演示脚本](docs/PRO_BILIBILI_VIDEO_SCRIPT.md)。

**2026-11-11 Pro v2.3.1 固件里程碑：**
该版本的生产固件已完成当次软件审计、烧录与 SHA-256 回读校验。后续版本及硬件验证范围见上方记录。
[全系统终审报告](docs/PRO_MASTER_FINAL_AUDIT.md) · [缺陷闭环报告](docs/PRO_MASTER_DEFECT_CLOSURE.md) · [51项主验收矩阵](docs/PRO_MASTER_ACCEPTANCE_MATRIX.csv) · [性能与时序报告](docs/PRO_MASTER_PERFORMANCE_REPORT.md) · [UI/UX审计](docs/PRO_MASTER_UI_UX_AUDIT.md) · [正式发布清册](docs/PRO_MASTER_RELEASE.md) · [组员交接指南](docs/PRO_MASTER_HANDOFF.md)。

**2026-11-05 整机软件收尾审计：** 采用[明确验证的兼容运行配置](docs/PRO_HARDWARE_READINESS.md)后，可进入经授权的首次受控上板验证。默认本机GPU/cuDNN语音仍有失败；兼容配置为CPU ASR、禁用cuDNN的CUDA TTS及隔离依赖覆盖。已修复APK基础灯控断链与启动假健康。不是实机/最终品质验收，不承诺中阶延迟。[最终需求](docs/PRO_FINAL_REQUIREMENTS_BASELINE.md) · [51项审计](docs/PRO_FINAL_FEATURE_AUDIT.md)。小游戏保持100注册/56成功路径，其余非阻断品质项列P2。

**2026-11-05 Phase C 软件审查：** 保持100/100注册；56款已有C++/Python成功完整局或生存目标输入证据，44款仍待补齐。100款均已导出开始/游玩/实际结算画面，部分结算为失败，不能据此认定通关。已修复Tron音效、翻牌随机性、传送门/Nim/消防挑战结构、Mario生命周期及计分/进度问题。55款仍只有通用生命周期音效；4款跨端随机源尚未统一认证。真实手机、LED、听音与最终产品品质均未验收。[逐款记录](docs/ARCADE_PHASE_C.md) · [部署准备，未刷写](docs/ARCADE_PHASE_C_HARDWARE_READINESS.md)。

**2026-11-04 Phase B3：100/100 正式目标已完成 C++/Python 软件注册。** 新增36款通过三档共216条仅按键胜负回放及生产C++关键状态对照；全部100款通过基础主机生命周期/边界与模拟HTTP集成，固件和2.0.0 APK构建通过。手机、LED、听音、延迟及最终精品品质仍待验。[逐款范围与证据](docs/ARCADE_PHASE_B3.md)。下方数字为历史阶段记录。

**2026-11-04 Phase B2：** 新增035/057/058/081/098，注册 **64/100**；完成五款三档完整局、镜面激光四关和音效短写/抢占策略的软件验证。实机、听音及延迟仍待验。[范围与证据](docs/ARCADE_PHASE_B2.md)。

**2026-11-04 Phase B1：** 新增固定步长与非阻塞共享音效，017/085/092/095 接通三档实际难度并通过完整局主机验证；注册数仍为59，实机和听音待验。[说明](docs/ARCADE_PHASE_B1.md)。

**2026-11-04 接续开发 / A.1：** 已接入 59 款目标卡带，其余 41 款未注册；新增独立回读通道、Pong 玩家模式命令及首次配对安全重试。[实现与验收边界](docs/ARCADE_HANDOFF_A1.md)。尚未进行手机、灯板及音效实机验收。

PC 本地语音智能体与单颗 ESP32-S3 协同的灯板、红莉栖桌宠和点阵游戏平台。

**简体中文** · [English](README.md) · [日本語](README_JA.md)

**2026-10-25：Web 与手机界面已统一为「Amadeus 光影实验室」。** 从 `/` 进入概览、灯光、音乐、互动和设置；旧 `/pro.html` 自动跳转。Android 直接打包同一份前端源码。[界面与验证范围](docs/UNIFIED_WEB.md) · [APK 构建](android-app/README.md)。

**2026-10-24：高阶功能已有代码、离线验证和部分板卡通信记录，全功能实机验收尚未完成。** [完整实现、18项需求差异与部署接口](docs/PRO_FEATURES.md)是当前说明；早期技术审计和实机记录保留为历史依据，不代表本轮新增功能的实测结果。

## 当前功能

| 模块 | 实现 |
| --- | --- |
| 灯板底座 | ESP-IDF RMT DMA、单块16×16映射（当前实测板每行同向，蛇形可选）、显示状态锁、完成帧PWM快照、可选Gamma。 |
| 语音与语义 | ESP32-S3 以 200 ms 的超时参数读取 I²S 麦克风。PC 端检测唤醒词，默认用 Whisper 识别语音，也可选 SenseVoice。系统校验控制计划，由 Ollama 生成角色对话、GPT-SoVITS 合成中日语音。去掉唤醒词时保留句末问号，识别为“助手，下一首？”时不会切歌。空闲超时或明确告别后退出连续对话。询问是否结束、否定结束指令或说“退出游戏”时仍保持唤醒。 |
| 长期记忆 | SQLite持久偏好与对话、资料分块、可删除的RAG；默认词汇检索，可配置本地embedding模型。 |
| 具身交互 | PC 摄像头与 Android 前置摄像头共用视觉处理入口，支持指尖追踪、捏合抓投／重力／碰撞波纹、校准视线、近似头姿、离席／疲劳／微笑提示与桌宠昼夜状态。新会话清空预览、人脸样本与手势计时。停止或切到后台会取消待处理的手机采集请求。切到手机前须先停止 PC 采集。PC 请求携带标签页标识和操作序号。只有明确启用才能开始或接管采集，切模仅对本页仍在采集的会话生效。手机会话先显示“等待首帧”，30 秒内未收到有效首帧会自动结束。在标签页存储可用时，丢失响应或刷新后仍可停止本页采集，停止操作不会接管其他页面的会话。预览丢弃迟到的旧帧。LBPH 登记成功后同时更新模型和姓名映射。全局停止会取消排队中或等待板端回执的启动与切换请求。启动响应与访问令牌绑定到同一会话。手机会话被替换后，原页面释放本机摄像头，停止操作不会中断新会话。切换显示前复核帧所属会话。切换未获确认时，先回读板端模式再决定是否恢复联动。桌宠在离席时自动切到环境微光，用户回来后最多尝试恢复 3 次。手动选择的环境微光会保留。 |
| 显示与游戏 | 原有灯效、表情、蛇与方块；数字世界线、计时结束提示、像素画布、MIR流体、环境微光、体感游戏、手动／自适应难度。板端选卡成功后会取消倒计时，并暂停不兼容的视觉联动，网页选卡也遵循同一规则。在网页上使用手势或视线控制前，先启动贪吃蛇（#033）或俄罗斯方块（#041）。体感控制沿用当前对局，互动页在前台时持续发送心跳。网页在恢复游戏前核对板端显示模式和卡带。电脑检测到手机直连开启的倒计时后，指尖和光球模式会暂停自动切换。停止倒计时或退出游戏时保留后来选定的显示模式。 |
| 协议与客户端 | UDP 命令回执、默认双向 Wi-Fi PCM、诊断用 USB 音频、MCP HTTP/WS、小智v1 Opus适配；像素编辑、PWM回读WebGL预览、Android服务器配置与局域网发现。 |
| 本地曲库 | 网页／语音点歌、歌名和歌手检索、暂停／继续、进度跳转、切歌、随机与循环；电脑解码后由板载扬声器播放，16 个频带驱动音乐光环或频谱，无需 SD 卡。自动切歌后仍可按原候选编号选歌，例如“播放第 2 首”。文字聊天中重复要求继续播放、使用“不要暂停播放音乐”“暂停一下？”等句式、更改播放选项或点歌未命中时，当前曲目继续播放。顺序播放按搜索结果排列，语音点播歌手合集从首项开始，退出随机时从当前曲目接续。曲库选歌与网页临时上传共用播放锁。聊天区分播放请求与板端确认。自动切歌前核对播放前后的四项计数，网页占用状态通道时限时重试，包括 USB 播放后的回读。自动切歌失败时，网页单独提示，保留上一首的播放结果。暂停、停止、切歌、跳转或语音唤醒打断时取消原曲传输。Wi-Fi PCM 确认板端停止且旧样本处理完毕后再发送新音频，传输中断后续播也执行同样的检查。若首段语音合成期间有曲目开始播放，尚未发送的旧语音回复会被丢弃。临时音频只播放一次，开启循环后跳转或续播也不例外。手动播放时，播放线程启动后才切换灯效。自动切歌和循环播放沿用当前显示，保留手机直连开启的倒计时。网页同步当前音乐灯效，暂停时锁定选择框。曲终、停止或自动切歌失败后，仅在播放器仍控制灯板时恢复桌宠，保留用户后来手动切换的模式。启动失败时保留原队列和续播位置。续播时若 Wi-Fi 连接失败，曲目仍停在原暂停点。[使用说明](docs/LOCAL_MUSIC.md)。 |
| 无硬件预览 | 模拟服务可运行由 C++ 源码编译的 WASM 引擎。正常关闭后重启会重新创建控制器。设置 `KURISU_SIMULATE=1` 时，即使省略 `--simulate` 也进入预览模式。 |

```mermaid
flowchart LR
    Input[Board microphone] -->|Wi-Fi PCM by default| Voice[PC KWS / ASR]
    Voice --> Agent[Validated plans / persona / persistent memory]
    Camera[PC or Android front camera] --> Vision[Shared visual input and arbitration]
    Web[Web / Android / MCP] --> Agent
    Agent -->|UDP command and ACK| S3[One ESP32-S3]
    Vision -->|UDP command and ACK| S3
    Agent --> TTS[Character speech synthesis]
    TTS -->|Wi-Fi PCM by default| S3
    Music[Local library or uploaded file] --> MIR[PC decoding and MIR]
    MIR --> S3
    S3 --> Matrix[16x16 WS2812B / games / pet]
    S3 --> Speaker[I2S speaker]
    S3 -->|Completed frame| Preview[WebGL preview]
```

PC 可直接选择 0–31 中除 18 和 25 以外的模式。模式 25 需要指定时长。“倒计时1.5分钟”和“打开1.5分钟倒计时”均为 90 秒。“打开30%的亮度”对应 18/60。时长、百分比、灯珠、灯效和歌曲的编号与游戏编号分开解析。遇到“打开第33个灯珠”等指令会追问，不会启动游戏。固件文本命令要求整数参数完整匹配。26–31分别为指尖、光球、世界线、画布、音乐流体和环境微光。PC 将 19 和 21 分别转到 33 号和 41 号卡带。街机会话内部使用模式 32，[101 款卡带](docs/ARCADE_101_MICROLIGHT_INTEGRATION.md)中的第 101 款为 MicroLight，独立的 Python 注册表中同号的 SpyHunter 仅用于该套实现。游戏请求末尾说“取消”“取消一下”或“算了”会撤回启动操作。末尾说“等一下”时暂不启动，需重新指定游戏。桌宠原待机配色及用户指定局部覆盖保留。

## 运行与验证

- 安装控制／Web／视觉依赖：`python -m pip install -r pc-agent-vision/requirements-pro.txt`。ASR、KWS、角色语音和Ollama模型需按[当前部署说明](docs/PRO_FEATURES.md#服务模型与数据)另行准备。
- 只看模拟控制台：`python -B pc-agent-vision/web_server.py --simulate --no-audio --port 8086`，打开 `http://127.0.0.1:8086/`。按[预览步骤](docs/PRO_FEATURES.md#完全离线的预览)设置仓库外缓存。默认只监听本机，`--host` 可显式指定地址。模拟模式不探测或采集设备、不发声，聊天不请求模型或天气服务，重试预热也不会启动模型。模拟模式下或尚未确认常规服务在线时，浏览器听写保持关闭。
- 真实动画模拟另需构建WASM引擎并设置 `KURISU_RENDERER_WASM`；未配置时只有有限静态样例。完整硬件服务仍用同一入口，启动可能连接设备和发声，本轮没有启动该路径。

受信热点上的服务发现、状态查询和基础控制无需输入配对码。远程启用电脑摄像头和管理操作需要[显式配对](docs/PHASE_A_NETWORK.md#pc-web-mcp-and-websocket-access)。状态接口不分发管理员令牌。手机视觉权限仅限当前设备和会话。另一页面请求用电脑摄像头接管时，服务先校验模式、取得首帧并等待必要的板端确认。接管失败时原手机会话继续运行。

模拟时，聊天、模式切换和游戏菜单共用一个游戏循环。游戏快捷键仅在**互动**页的游戏区生效。切到后台会暂停对局，返回后点击继续即可恢复控制和来源显示。服务重启或切换运行模式时，页面清除旧手柄和画面。

每次选卡都有独立的局次编号。换卡、重选同款或确认退出后，上一局的启动请求和画面不再生效。模拟启动须先选中模拟卡带。灯板未确认退出时保留上次确认的状态，切到灯板失败时保留当前模拟局。

静态预览与 WASM 动画帧分别测试。[显示引擎测试](tests/test_display_engines.py) 定义 `ESP_PLATFORM`，使用本地计时器和随机数替代函数。

[玩法说明](scripts/test_arcade_game_guides.cjs)、[HTTP](scripts/test_phase_a_http.py) 和[浏览器检查](scripts/test_arcade_browser.cjs)覆盖[当前注册表](pc-agent-vision/arcade/registered_games.json)中的 101 款游戏。[Phase C 质量报告](scripts/audit_arcade_quality.py)仍按当时的 100 款核对。开局帧与后续游玩帧分开保存，报告逐条核对 C++ 采样文件与 CSV 记录。

项目验证包含ESP-IDF完整编译、Python协议／服务／语音回归、真实C++引擎离线执行、真实Opus编解码、浏览器模拟控制台检查、Android编译及签名核验。**上述离线验证未包含实机操作；后续板卡回执与音频样本检查单独记录，不代表全功能验收。** 仓库保留的历史 APK 内置打包时的网页。离线使用当前界面请[重新构建 APK](android-app/README.md)。新增构建产物、日志、缓存和本地模型不提交。

手机前摄不可用时取消采集，不自动改用后摄。Android 即使停止预览出错也会尝试释放相机。服务退出时分别停止采集、播放与曲库扫描，等待使用共享资源的工作线程退出后再关闭控制器与记忆库。

[Jetson 串口](jetson-nano/README_ZH.md)自检占用空闲会话并回读模式。每次启动默认生成独立会话号。手动优先时，`mode_overridden` 表示写入受阻，点绘和清屏分别检查 `executed` 与 `cleared`。协商 `owned_canvas` 和 `tagged_ack` 后，二进制整帧与回执均按会话号和帧号区分。旧版使用单发送器。JSON 分块校验包括 CRC16 为零的情况。心跳不延长按键的 500 ms 释放期限。

[Phase C 回放](docs/ARCADE_PHASE_C.md)基于同一批输入，逐项比较检查点、末状态、分数、生命值与步数。在固件与 Python 模拟器中，026 的敌我双方共用四个弹槽，034 的巡逻角色在到达格心时转向，穿过隧道时保留剩余步长。两端在隧道边界采用相同的取整规则，损失生命后从下一步恢复移动，均支持 A/B 启动与重开。

## 原设计差异与归属

[18项历史SRS](docs/HIGH_STAGE_SYSTEM_SPEC_18.md)中的原生板端WakeNet、物理砂粒、原音乐规格无损与物理光照仿真没有按原样实现。当前采用PC唤醒、像素进度计时、16kHz单声道音乐和WebGL可视化；小智适配入口与Pro的PCM入口相互独立。全双工／AEC、视线／情绪启发式及DDA需要后续实机调试。没有零CPU、稳定60FPS、端到端时延或识别准确率的新测量结论。

项目由 **刘超然 / Chaoran Liu** 维护；组员指尖模块已接入正式工程。ESP-IDF、Qwen、Whisper、Sherpa ONNX、GPT-SoVITS、MediaPipe、PyAV及角色素材分别按来源归属；集成不等于自训练或原创模型。仓库没有独立LICENSE，各依赖、图像、语音和权重遵循各自许可。

[当前实现与部署](docs/PRO_FEATURES.md) · [指尖接入](INTEGRATION.md) · [历史音频恢复](docs/VOICE_CONTROL_RECOVERY.md) · [历史面板验收](docs/MATRIX_16X16_VALIDATION.md) · [开发流程](docs/DEVELOPMENT_WORKFLOW.md)

2026-10-24 交付：补齐整帧画布所需的IPv4分片重组，启用PCM TCP_NODELAY，加入自动监听前的模型预热，并将生成唤醒词移至专用缓存。[部分板卡验证记录](docs/hardware-checks-20261023.zh-CN.md)与[当前部署要求](docs/PRO_FEATURES.md)分别说明既有实测范围及升级配置；未完成全功能验收。
