# Phase C：100款软件品质审查与实机准备（2026-11-05）

基线为开发分支 `arcade-100-audit-and-elevation` 的 `7359ec9`。本轮没有增加游戏、合并main、安装APK、刷写硬件或清除真实NVS。以下是阶段性软件证据，不宣称Phase C最终产品验收全部通过。

## 本轮修复

- #080 Tron：接受的新转向、撞击、击败对手接入专属事件；长按与无效反向不重复发音。
- #100 翻牌配对：正常开局使用变化种子；测试显式注入uint32种子。12个种子×3档共36条合法胜局，保持每对恰好两张。
- #060 传送门：三个不同机关房间，独立步数预算和累计进度。#069 Nim：先赢两小局的比赛、可见AI思考阶段和递增石堆。#089 消防：三波火情、用水/补水及喷水节奏。没有用虚假计时等待充当挑战。
- #001 Mario：READY/死亡动画期间暂停保持，死亡动画不再提前宣告最终GameOver，三条生命耗尽才结算；Python公开state/score与真实引擎同步。底层平台物理未重写。
- #010 Stack：C++进度与Python一致，25层达到100%。#054 Sokoban：Python score不再混为moves。
- Pac-Man：C++/Python实际地图BFS覆盖119颗可收集物（含通道）；这是可达性证明，不是完整胜局认证。
- 启动后及每30秒输出内部堆/PSRAM、部分任务栈和音频诊断计数。仅实现诊断，真实数值待设备启动测量。

## 证据范围

100款注册/主机构建；56款成功完整局或目标路径（45款历史认证计数之外，纳入既有#055四阶段记录及本轮10款新增成功证据）；#005与#064新增失败路径但未计入成功认证。其余44款不是自动判为坏游戏，而是仍缺少适合该玩法的玩家成功/生存里程碑证明。
全部100款真实C++/Python渲染开始、游玩、实际结算三种画面，C++加前后缓冲哨兵；未使用强制胜利或伪造结算。图集中的失败画面和18000步探索不等于胜局。六帧idle GIF只是实际更新采样，不是FPS或动画品质测量。
严格跨端输入测试包含原B3的216局，以及本轮额外51局；#100多种子胜局包含在51局内，不重复计数。100款额外同输入探索中，#026/#034/#041/#074使用C rand与Python random，随机初态未对齐，有检查点/分数差异，保留NOT_CERTIFIED；不能据此确认规则有错，也不能声称100款严格一致。
手机输入：100款浏览器选卡/说明/布局检查与Pong、Lander双触点组合键；并非100款实体手机手感通过。55款仅有共享通用音效，已纠正为待补动作音效。所有游戏的实际听音、供电、高分断电恢复、30分钟实机运行和最终品质均未通过。

## 复现

以下命令适用于当前源码。历史表格对应文首提交。请从仓库根目录执行，指定全新的仓库外目录 `$work`，并设置 `IDF_PATH`、`JAVA_HOME` 和项目的 Python 依赖。主机脚本使用 ESP-IDF 的 cJSON 和本机 C++ 编译器。Python 报告使用 Pillow 与 Windows 微软雅黑字体。将运行数据和缓存放在任务目录。

```powershell
$work = Join-Path $env:TEMP ("phase-c-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $work | Out-Null
$env:KURISU_DATA_DIR = "$work/data"
$env:KURISU_CACHE_DIR = "$work/cache"
$env:KURISU_TEST_TMP = "$work/tmp"
$cases = "tests/fixtures/phase_c_input_paths.json"
python -B scripts/test_phase_a_native.py --work-dir "$work/first" --capture-dir "$work/capture1" --phase-c-cases $cases > "$work/first.log"
python -B scripts/audit_arcade_quality.py --output-dir "$work/input" --cpp-captures "$work/capture1" --native-log "$work/first.log"
python -B scripts/test_phase_a_native.py --work-dir "$work/replay" --capture-dir "$work/capture2" --phase-c-cases $cases --phase-c-observations "$work/input/all_100_observation_paths.json" > "$work/replay.log"
python -B scripts/audit_arcade_quality.py --output-dir "$work/report" --cpp-captures "$work/capture2" --native-log "$work/replay.log" --native-comparison "$work/replay/phase-c-comparison.csv"
```

首轮先生成 100 款游戏的输入记录。第二轮原生程序保存输入副本、比较 CSV 和两份文件的 SHA-256。保留三个同名前缀的文件，报告会核对摘要。缺少文件时从原生回放步骤重新执行。`REPLAY_DIFFERENCES` 列出检查点、末状态、分数、生命值或步数的差异。`CAPTURE_TERMINAL_AGREEMENT` 单独描述采图结果。两端随机序列可能不同，差异需要逐项解释。


## 构建和实机边界

ESP-IDF 5.5.4真实构建，16MB双6MiB OTA分区未改。APK 2.0.1(13)已构建并v2/v3签名验证；未安装。运行内存、栈余量、输入到LED延迟、音频DMA实际断续尚无物理数据。详见[首次部署准备](ARCADE_PHASE_C_HARDWARE_READINESS.md)。

最终Python发现2183项：2182通过、1项条件跳过（可选WASM产物未提供）；JS通信16项通过；C++原B3的216局与额外51局通过，含生产音频忙碌/短写/抢占策略和JVM UDP回环；100款HTTP生命周期、WebSocket限流与Chromium目录/组合键检查通过。交互回归28项、语义规划7项另行通过，未与上述发现集混算。

一次并行构建下音乐调度测试测得203ms超过原200ms阈值；失败日志保留，未改音乐代码或降低断言。停止并行构建后，7项音乐测试和2183项全套均复核通过。该计时波动不据此断言已定位生产故障或已证明音乐性能无风险。

ESP-IDF生成BIN为1196672字节（0x124280），6MiB App分区剩5094784字节（约81%）；静态DIRAM为225463/341760字节（65.97%）。这是链接与分区数据，不是运行时剩余堆。APK打包14个网页资产与当前源文件逐字节一致。

三款短局已增加结构，但仍不应宣称真人挑战性通过：最短合法脚本中#060三房间35 tick（约0.58秒逻辑时长）、#069比赛271 tick（约4.52秒）、#089三波火情125–128 tick（约2.08–2.13秒）。脚本每步可立即给出正确输入，不包含人类思考与触控；后续仍需关卡多样性、手感与真人难度评价，不能用“路径变长”代替好玩。

## 100款独立验收表

成功路径：W=双端成功完整局/目标输入；L=仅有失败路径；—=尚未认证。D3=三档输入验证；D?=支持但尚未完整认证；Std=当前标准档。A=有专属事件源码、未听音；G=仅通用音效。所有100款注册/主机构建通过、三状态真实渲染有记录、物理/最终品质未认证。详细字段在根目录game_acceptance.csv。

|ID|游戏|成功路径|难度|音效|跨端随机探索|
|---|---|---|---|---|---|
|001|超级马里奥（Super Mario Bros.）——已实现|—|Std|G|观察路径一致|
|002|涂鸦跳跃（Doodle Jump）|—|Std|G|观察路径一致|
|003|Celeste式空中冲刺|—|Std|G|观察路径一致|
|004|VVVVVV重力翻转|—|Std|G|观察路径一致|
|005|Lode Runner挖洞夺金|L|Std|G|观察路径一致|
|006|Bubble Bobble泡泡捕敌|—|Std|G|观察路径一致|
|007|Downwell向下射击|W|D3|A|观察路径一致|
|008|Jump King蓄力跳跃|W|D3|A|观察路径一致|
|009|飞翔小鸟（Flappy Bird 16）|—|Std|G|观察路径一致|
|010|堆叠大师（Stack Master）|—|Std|G|观察路径一致|
|011|Chrome恐龙跑酷|W|D3|A|观察路径一致|
|012|Knife Hit旋盘投刀|W|D3|A|观察路径一致|
|013|摆锤投球|W|D3|A|观察路径一致|
|014|轨道跃迁|—|Std|G|观察路径一致|
|015|Simon闪灯记忆|W|Std|G|观察路径一致|
|016|打地鼠|—|Std|G|观察路径一致|
|017|四轨节奏|W|D3|A|观察路径一致|
|018|红灯绿灯|—|Std|G|观察路径一致|
|019|猜球杯|W|Std|G|观察路径一致|
|020|双人乒乓（Pong 1972）|—|Std|G|观察路径一致|
|021|经典打砖块（Breakout 1976）|—|Std|G|观察路径一致|
|022|迷你弹珠台|—|Std|G|观察路径一致|
|023|空气曲棍球|W|D3|A|观察路径一致|
|024|Peggle弹珠撞靶|W|D3|A|观察路径一致|
|025|滚珠平衡迷宫|W|D3|A|观察路径一致|
|026|太空侵略者（Space Invaders 1978）|—|Std|G|待统一种子|
|027|Asteroids小行星|—|Std|G|观察路径一致|
|028|Missile Command导弹指挥官|—|Std|G|观察路径一致|
|029|Centipede蜈蚣|—|Std|G|观察路径一致|
|030|Duck Hunt打鸭子|—|Std|G|观察路径一致|
|031|Robotron双向射击|—|Std|G|观察路径一致|
|032|Defender横向防卫|W|D3|A|观察路径一致|
|033|贪吃蛇——已实现|—|Std|G|观察路径一致|
|034|吃豆人（Pac-Man 1980）|—|Std|G|待统一种子|
|035|Boulder Dash落石夺宝|W|D3|A|观察路径一致|
|036|Dig Dug地下充气战|W|D3|A|观察路径一致|
|037|Q*bert染色跳格|W|D3|A|观察路径一致|
|038|炸弹人（Bomberman 1983）|—|Std|G|观察路径一致|
|039|迷雾探索迷宫|W|D3|A|观察路径一致|
|040|镜像双人迷宫|W|Std|G|观察路径一致|
|041|俄罗斯方块——已实现|—|Std|G|待统一种子|
|042|Puyo Puyo彩球连锁|—|Std|G|观察路径一致|
|043|2048|—|Std|G|观察路径一致|
|044|Bejeweled宝石迷阵|—|Std|G|观察路径一致|
|045|SameGame|W|Std|G|观察路径一致|
|046|合成大西瓜 Suika|W|D3|A|观察路径一致|
|047|Blockudoku|W|D3|A|观察路径一致|
|048|Triple Town三合镇|W|D3|A|观察路径一致|
|049|Lights Out灭灯|W|D3|A|观察路径一致|
|050|四色迷你数独|W|D3|A|观察路径一致|
|051|Flow Free连线|W|Std|G|观察路径一致|
|052|管道旋转接水|W|Std|G|观察路径一致|
|053|汉诺塔|W|Std|G|观察路径一致|
|054|推箱子（Sokoban 1982）|W|Std|G|观察路径一致|
|055|镜面激光|W|D?|A|观察路径一致|
|056|数字华容道|W|D3|A|观察路径一致|
|057|Rush Hour堵车|W|D3|A|观察路径一致|
|058|编程机器人|W|D3|A|观察路径一致|
|059|Cut the Rope割绳子|W|D3|A|观察路径一致|
|060|传送门谜题|W|D3|A|观察路径一致|
|061|四子棋 Connect Four|W|D3|A|观察路径一致|
|062|黑白棋 Reversi|W|Std|G|观察路径一致|
|063|五子棋 Gomoku|—|Std|G|观察路径一致|
|064|西洋跳棋 Checkers|L|Std|G|观察路径一致|
|065|Dots and Boxes点格棋|—|Std|G|观察路径一致|
|066|Battleship海战棋|W|Std|G|观察路径一致|
|067|Quoridor围墙棋|—|Std|G|观察路径一致|
|068|Mastermind颜色密码|W|D3|A|观察路径一致|
|069|Nim取石子|W|D3|A|观察路径一致|
|070|Flood-It连通染色|W|D3|A|观察路径一致|
|071|Peg Solitaire单人孔明棋|W|D3|A|观察路径一致|
|072|Hex连通棋|—|Std|G|观察路径一致|
|073|Ludo飞行棋|—|Std|G|观察路径一致|
|074|变道赛车（Highway Racer 1979）|—|Std|G|待统一种子|
|075|滑雪绕旗|—|Std|G|观察路径一致|
|076|迷你高尔夫|—|Std|G|观察路径一致|
|077|保龄球|W|D3|A|观察路径一致|
|078|棒球击打|W|D3|A|观察路径一致|
|079|足球点球|W|D3|A|观察路径一致|
|080|Tron光线摩托|W|D3|A|观察路径一致|
|081|Qix圈地|W|D3|A|观察路径一致|
|082|坦克抛物线对轰|W|D3|A|观察路径一致|
|083|路径塔防|—|Std|G|观察路径一致|
|084|节点征服|—|Std|G|观察路径一致|
|085|Lemmings旅鼠拯救|W|D3|A|观察路径一致|
|086|小农场|—|Std|G|观察路径一致|
|087|交通灯管理|—|Std|G|观察路径一致|
|088|机场降落引导|—|Std|G|观察路径一致|
|089|消防灭火|W|D3|A|观察路径一致|
|090|传送带工厂|W|D3|A|观察路径一致|
|091|电线迷宫|W|D3|A|观察路径一致|
|092|水果忍者 Fruit Ninja|W|D3|A|观察路径一致|
|093|Hole.io黑洞吞噬|—|Std|G|观察路径一致|
|094|钩爪摆荡|—|Std|G|观察路径一致|
|095|Super Hexagon|W|D3|G|观察路径一致|
|096|冰面滑行迷宫|W|D3|A|观察路径一致|
|097|青蛙过河（Frogger 1981）|—|Std|G|观察路径一致|
|098|Lunar Lander月球着陆|W|D3|A|观察路径一致|
|099|怪奇旅伴式自动攻击生存|W|D3|A|观察路径一致|
|100|Memory Match翻牌配对|W|D3|A|观察路径一致|
