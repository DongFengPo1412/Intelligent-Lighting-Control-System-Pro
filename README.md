# Intelligent Lighting Control System — Pro

**November 2026 system records.** The November 5 panel checks and APK 2.0.4 build are earlier milestones. The later acceptance report records selected ESP32-S3, PC and Android checks for lighting, voice and audio, camera interaction, arcade controls and the canvas. Its scope covers the tested versions and excludes Jetson UART. A six-part demo script was added on November 19. [Hardware acceptance record](docs/PRO_FULL_HARDWARE_ACCEPTANCE.md) · [Demo script](docs/PRO_BILIBILI_VIDEO_SCRIPT.md).

**2026-11-05 board-first closure:** firmware `pro-final-46065a9fd1da` was authorized for an App-only update, independently read back, and booted successfully. Before first boot, all Flash outside the approved App sectors matched pre-write checksums. Four USB queries produced one correlated JSON each;40 paired Wi-Fi status/frame reads passed with no retries. The owner confirmed the physical panel remained uniformly deep blue at brightness20. These are limited first-group results, not full-system acceptance. APK2.0.4 is built but **not installed**; phone, games, audio and remaining system acceptance are pending. [Hardware evidence](docs/PRO_BOARD_ACCEPTANCE.md) · [Software closure](docs/PRO_FINAL_CLOSURE.md) · [Asset provenance](docs/PRO_UI_ASSET_AUDIT.md).

**2026-11-05 final Pro software audit:** the system can enter controlled first hardware validation with the [explicitly verified runtime profile](docs/PRO_HARDWARE_READINESS.md). Default local GPU/cuDNN speech still fails; the compatible profile uses CPU ASR and CUDA TTS without cuDNN, with an isolated dependency overlay. Core APK controls and startup health were repaired. This is not hardware/product acceptance or a promise of Mid-level latency. [Requirements](docs/PRO_FINAL_REQUIREMENTS_BASELINE.md) · [51-capability audit](docs/PRO_FINAL_FEATURE_AUDIT.md). Arcade remains100 registered/56 success paths; remaining polish is nonblocking P2.

**2026-11-05 Phase C software review:** 100/100 remain registered; 56 have recorded C++/Python success or survival-goal input paths, while 44 still lack that certification. All 100 have actual title/play/terminal renderer captures (some terminals are losses). Tron sounds, Memory Match shuffle, Portal/Nim/Firefighter challenge structure, Mario lifecycle and score/progress reporting were corrected. 55 games still expose only generic lifecycle sounds; four unseeded cross-backend RNG comparisons need review. No phone/LED/listening or final product certification. [Per-game review](docs/ARCADE_PHASE_C.md) · [Deployment readiness, no flashing performed](docs/ARCADE_PHASE_C_HARDWARE_READINESS.md).

**2026-11-04 Phase B3:** **100/100 target games are now registered in C++ and Python.** The remaining 36 have 216 input-only win/loss rounds across three difficulty tiers, replayed in production C++ with key-state comparisons. All 100 pass basic host lifecycle/bounds and simulated HTTP integration; APK 2.0.0 and ESP-IDF build passed. Physical phone/LED/audio acceptance and final product quality remain pending. [Per-game scope and evidence](docs/ARCADE_PHASE_B3.md). Earlier entries below are historical milestones.

**2026-11-04 Phase B2:** five new targets (035/057/058/081/098) bring the registry to **64/100**. Three-tier input-only full rounds, Mirror Laser's four stages and bounded short-write/priority audio policies have software evidence; physical acceptance remains pending. [Scope](docs/ARCADE_PHASE_B2.md).

**2026-11-04 Phase B1:** fixed-step timing and nonblocking shared sound infrastructure; 017/085/092/095 have three real difficulty tiers and full-round host checks. Registry remains 59; physical/audio acceptance pending. [Details](docs/ARCADE_PHASE_B1.md).

**2026-11-04 handoff / A.1:** 59 target cartridges are software-integrated; 41 remain unregistered. Disposable readback lanes, explicit Pong player selection and safe first-pair retries are implemented. See [scope and acceptance boundaries](docs/ARCADE_HANDOFF_A1.md). Physical tests remain pending.

A local PC voice agent and one ESP32-S3 drive a 16×16 light matrix, a Kurisu pixel pet and matrix games.

[简体中文](README_ZH.md) · **English** · [日本語](README_JA.md)

**2026-11-04 Phase A:** the arcade development branch adds paired Android-to-ESP32 UDP control and restricts PC Web access by default. See [pairing, migration and validation boundaries](docs/PHASE_A_NETWORK.md) before updating clients or enabling LAN access. Physical phone/board acceptance remains pending.

**2026-10-25: one responsive Amadeus interface now serves desktop and mobile.** `/` contains Overview, Lights, Music, Interaction and Settings; `/pro.html` redirects to it. Android packages the same web source. [UI details and validation limits](docs/UNIFIED_WEB.md) · [APK build](android-app/README.md).

**2026-10-24: source and offline checks are supplemented by limited board records; full-system hardware acceptance remains incomplete.** The [current implementation and deployment guide](docs/PRO_FEATURES.en.md) maps all 18 historical requirements to code and explicitly records differences.

## Current implementation

| Area | Implementation |
| --- | --- |
| Firmware | Native RMT DMA, single 16×16 panel addressing (straight rows on the currently measured panel; serpentine optional), shared display lock, completed PWM frame snapshots and optional gamma. |
| Voice and agent | The ESP32-S3 sets a 200 ms timeout for I²S microphone reads. The PC detects wake words, transcribes speech with Whisper or optionally SenseVoice, validates control plans and generates bilingual replies with Ollama and GPT-SoVITS. Removing the wake word preserves a final question mark, so `助手，下一首？` does not skip a track. Continuous turns end on timeout or an explicit farewell. Questions about ending the conversation, negated farewells and `退出游戏` keep it open. |
| Memory | Persistent SQLite facts, preferences, conversation and chunked reference documents; deletable RAG with lexical vectors or a configured local embedding model. |
| Vision | Shared input from a PC camera or Android front camera, fingertip tracking, pinch/throw physics, calibrated gaze, approximate head pose, presence/fatigue/smile cues and pet life states. Each session starts with a clear preview, no face sample and a fresh gesture timer. Stopping or backgrounding the page cancels pending phone capture requests. Stop PC capture before switching to a phone. PC requests carry a tab identifier and an operation number. Only an explicit start can open or take over capture. A mode change requires a live capture owned by that tab. Phone sessions show “Waiting for first frame” and expire after 30 seconds without a valid frame. The same tab can stop its capture after a lost reply or reload when session storage is available. A stop cannot claim another tab’s session. Late preview frames are discarded. LBPH enrollment replaces the model and name map together. A global stop cancels queued starts and mode changes, including those awaiting board acknowledgement. Each start response and access token refer to the same session. When another session takes over, the old phone page releases its camera and its Stop button leaves the new session running. Pending frames are checked again before switching modes. If a mode change goes unconfirmed, the controller checks the board before resuming vision control. When the user returns, the controller makes up to three attempts to restore the pet after an automatic switch to ambient lighting. Manually selected ambient lighting stays on. |
| Local music | Search the PC library by web or voice. Numbered choices such as `播放第 2 首` remain valid across automatic track changes. Pause, resume, seek, skip, shuffle or repeat songs while the board plays audio and displays a halo or spectrum driven by 16 frequency bands. Text chat keeps the current track playing on repeated resume requests, phrases such as `不要暂停播放音乐` or `暂停一下？`, option changes and failed searches. Sequential playback follows the displayed search order. A spoken request for an artist’s songs starts at the first match. Turning off shuffle keeps the current song in that order. Library selections and temporary web uploads share a playback lock. Chat distinguishes playback requests from board confirmation. Before advancing automatically, the player checks four counters against their starting values. Busy status reads have bounded retries, including the final USB check. The web app reports a failed automatic track change separately, preserving the previous track’s result. Pausing, stopping, skipping, seeking or interrupting with a wake word cancels the old stream. Wi-Fi PCM waits for a stop acknowledgement and checks that every received sample is accounted for, including when resuming an interrupted transfer. If a song starts while the first speech segment is being synthesized, the pending reply is discarded. Uploads play once, even after a seek or resume with repeat enabled. Manual playback changes the lights only after the playback thread starts. Auto-advance and repeat leave the display unchanged, including a countdown started from a directly connected phone. The web selector shows the current music effect and locks during pause. When playback ends, stops or cannot advance, the pet returns only if the player still controls the display. A later manual selection takes priority. Failed starts preserve the queue and previous position. A failed Wi-Fi connection on resume leaves the track paused at the same point. No SD card required. [Guide](docs/LOCAL_MUSIC.en.md). |
| Interaction | Existing effects and games, worldline digits, countdown completion signal, pixel canvas, MIR wave field, ambient mode, gesture/gaze games and bounded manual/adaptive difficulty. Selecting a cartridge on the board cancels the countdown and pauses incompatible vision control, including when selected from the web UI. Start Snake (#033) or Tetris (#041) before enabling gesture or gaze control in the web UI. The controls attach to the current game, and the Interaction page sends heartbeats while in the foreground. Before resuming, the page checks the board’s display mode and cartridge. When the PC detects a countdown started by a phone connected directly to the board, fingertip and sandbox modes pause automatic switching. Stopping a timer or exiting a game preserves any newer display mode. |
| Protocols and UI | UDP ACK control; bidirectional Wi-Fi PCM by default, USB audio for diagnostics; MCP HTTP/WS and a separate XiaoZhi v1 Opus adapter; pixel editor, PWM-driven WebGL preview and configurable Android host/DNS-SD discovery. |
| Offline preview | The preview runs the C++ engines compiled to WASM. After a clean shutdown, restarting the service selects a fresh controller. `KURISU_SIMULATE=1` keeps it in preview mode even without `--simulate`. |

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

The PC accepts direct modes 0–31 except 18 and 25. Mode 25 requires a duration. Both `倒计时1.5分钟` and `打开1.5分钟倒计时` set a 90-second timer. `打开30%的亮度` sets brightness to 18/60. Durations, percentages and numbered LEDs, effects or songs are kept separate from game IDs. Requests such as `打开第33个灯珠` prompt clarification. Firmware text commands accept only complete integer arguments. New modes 26–31 are fingertip, sandbox, worldline, canvas, music fluid and ambient. The PC routes 19 and 21 to cartridges 33 and 41. Arcade sessions use mode 32 internally. The [101-cartridge catalog](docs/ARCADE_101_MICROLIGHT_INTEGRATION.md) assigns #101 to MicroLight. SpyHunter uses that number only in the separate Python registry. Ending a request with `取消`, `取消一下` or `算了` cancels the launch. A trailing `等一下` prompts a fresh request before launch. The accepted idle pet palette and user pixel overrides are retained.

## Run and validation

Install `pc-agent-vision/requirements-pro.txt`; voice/model resources require their documented separate setup. For a device-free preview, set external task cache/data paths as described in the guide, then run:

```powershell
python -B pc-agent-vision/web_server.py --simulate --no-audio --port 8086
```

Open `http://127.0.0.1:8086/`. Preview binds to loopback by default unless you specify `--host`. It skips hardware discovery, sensor capture, audio output and model warmup, including manual retries. Chat makes no model or weather requests. Browser dictation stays off in preview and until the regular service is confirmed online. Build the WASM engine and set `KURISU_RENDERER_WASM` for animated previews. Otherwise only static samples are available.

On a trusted hotspot, discovery, status and basic controls work without a code. Remote PC camera access and administrative actions require [explicit pairing](docs/PHASE_A_NETWORK.md#pc-web-mcp-and-websocket-access). Status responses never include the admin token. Phone camera permissions apply only to the originating device and session. When another page requests a switch to the PC camera, the service checks the mode, reads the first frame and waits for any required board acknowledgement before releasing the phone stream.

For a manual PC connection, enter the server address in Android and pair in the web interface when prompted. Direct UDP control allows time for queuing, initial discovery and retries. After an action times out, the client requests status without repeating the action. A manual Android search uses UDP and system service discovery, with up to eight retries after the initial attempt. Selecting a PC or board manually or leaving the foreground invalidates earlier results.

Voice startup runs in the background. The service waits for the readiness sound and checks that the capture, recognition and watchdog threads are live before listening for a wake word. In the default half-duplex mode, a web takeover keeps the microphone paused until the overlapping turns finish.

The Wi-Fi demo launcher enables voice interruption by default. A wake word with a command gets one greeting. Saying goodbye after an interruption ends the conversation. Music playback suspends regular listening, even when playback starts just as a reply ends. `KURISU_MUSIC_WAKE=0` also disables music wake in full duplex.

Web and voice input share a conversation. A confirmed voice interruption cancels lighting commands still waiting for the display lock. Playback checks the request after decoding and before taking over the display, so a superseded request cannot replace a newer effect. A superseded web request returns HTTP 409. An explicit goodbye from either channel ends continuous listening until the next wake word. Farewells are separate from device acknowledgements, and a late decision cannot close a newer turn. Clearing memory prevents late replies from repopulating chat history. Model errors and timings are reported per turn.

In preview, chat, mode selection and the game menu share one simulation loop. Game shortcuts apply only in the game area of the **互动** (Interaction) tab. Leaving play pauses the game. Select Resume to restore controls and the source indicator. A service restart or a switch between preview and regular mode clears the old controls and frame. When keyboard and touch controls share a direction, the last release clears it. The legacy single-key route clears unconfirmed input on failure. Both views distinguish a loss from a win. Both layouts use the game guide for the action buttons and their accessible names. In 074, Down or B brakes. In 038, A is the only action button shown and places a bomb.

Each selection identifies a new round, even for the same game. Switching games or confirming an exit invalidates pending starts and frames from the previous round. A simulated start requires a simulated selection. An unconfirmed exit preserves the last known board state. If the board rejects a switch from preview, the simulation continues.

Game 1 can restart from the victory screen. Game 9 adds five percentage points per point scored, and Game 33 reaches 100% at 64 segments. Both indicators stop at 100%. Snake food and Tetris soft drops and line clears update the high score in RAM. The board saves pending records at pause, round end or cartridge change. Game 101 reports current health. The gamepad builds torches or bridges over water. The simulator ignores floating-point drift on a return to the starting tile when counting biome visits. See the [win conditions](docs/ARCADE_101_MICROLIGHT_INTEGRATION.md).

Static preview tests run separately from WASM frame tests. The [display tests](tests/test_display_engines.py) use local timer and random-number stubs with `ESP_PLATFORM` defined.

The [game guide](scripts/test_arcade_game_guides.cjs), [HTTP](scripts/test_phase_a_http.py) and [browser](scripts/test_arcade_browser.cjs) checks cover all 101 games in the [current registry](pc-agent-vision/arcade/registered_games.json). The [Phase C audit](scripts/audit_arcade_quality.py) covers its original 100 games. Opening frames and later gameplay samples have separate filenames. The audit checks each native capture against its CSV entry.

Project validation includes a complete ESP-IDF build, Python runtime/protocol and voice regressions, real C++ engine tests, real Opus encode/decode, browser simulation checks and Android compilation/signature verification. **Those offline checks involved no device operation. Later board receipts and audio-sample checks are documented separately and do not establish full-system acceptance.** Historical APKs contain the web assets bundled at build time. To use the current interface offline, [rebuild the APK](android-app/README.md). Keep new builds, logs, caches and local models out of commits.

Phone capture requires a front camera. Android notifies the page when it stops that session. The page shows when it is waiting for fresh frames. After a PC stream ends, reopen it once the previous worker exits. If switching to a phone fails, the original page can still change PC interaction modes. On shutdown the service stops capture, playback and library scanning, then waits for workers before closing the controller and memory store. Android rechecks the session before writing each frame. The page distinguishes a refused PC camera start, cancellation of a pending request and a confirmed stop.

[Jetson UART](jetson-nano/README_ZH.md) diagnostics use an idle session and verify mode readback. Streams get distinct IDs by default. When manual control blocks a write, `mode_overridden` is set. The client checks `executed` for pixels and `cleared` for clears. With `owned_canvas` and `tagged_ack` negotiated, binary frames and replies are matched by session and frame number. Use one sender with older versions. JSON chunks validate even a zero CRC16. Heartbeats do not extend the 500 ms key release timeout.

The [Phase C replay](docs/ARCADE_PHASE_C.md) compares checkpoints, final state, score, lives and step count against one saved input trace. In the firmware and Python simulator, 026 shares four projectile slots between the player and opponents. In 034, patrols turn at cell centers and retain the remaining travel distance through the tunnel. Both versions round tunnel coordinates the same way, resume movement on the tick after a lost life and accept A/B to start or restart.

## Design differences and attribution

The original SRS is not implemented verbatim: Pro still uses PC wake detection rather than native board WakeNet; countdown uses a pixel progress display rather than granular physics; music is converted to 16 kHz mono; WebGL is a visual approximation rather than a calibrated optical twin. Duplex/AEC, gaze/expression heuristics, DDA and discovery need later physical validation. No new zero-CPU, stable-60-FPS, latency or recognition-accuracy result is claimed.

Maintained by **Chaoran Liu / 刘超然**. The teammate-provided fingertip module is now integrated. Third-party frameworks, pretrained models and character assets retain their original ownership/licensing; integration is not original model training. There is no repository-wide LICENSE file.

[Current guide](docs/PRO_FEATURES.en.md) · [Fingertip integration](INTEGRATION.md) · [Historical audio baseline](docs/VOICE_CONTROL_RECOVERY.md) · [Historical panel acceptance](docs/MATRIX_16X16_VALIDATION.md)

2026-10-24 delivery enables IPv4 reassembly for full-canvas commands and PCM TCP_NODELAY, warms the model before automatic listening, and stores generated wake keywords in the task cache. See [limited board records](docs/hardware-checks-20261023.en.md) and [current deployment requirements](docs/PRO_FEATURES.en.md); full-system acceptance remains incomplete.
