# Intelligent Lighting Control System — Pro

**2026年11月のシステム検証記録。** 11月5日のパネル確認とAPK 2.0.4のビルドは初期の記録です。後続の報告書では、ESP32-S3・PC・Androidでの照明、音声、カメラ連携、ゲーム操作、ピクセルキャンバスの確認結果を記録しています。対象は報告書に記載したバージョンと機器で、Jetson UARTは対象外です。11月19日に全6章の撮影台本を追加しました。[実機検証記録（中国語）](docs/PRO_FULL_HARDWARE_ACCEPTANCE.md) · [撮影台本（中国語）](docs/PRO_BILIBILI_VIDEO_SCRIPT.md)。

**2026-11-05 Pro最終ソフトウェア監査：** [検証した明示的な実行設定](docs/PRO_HARDWARE_READINESS.md)を使い、承認後の初回実機検証に進めます。標準GPU/cuDNN音声設定の不具合は残り、互換設定はCPU ASR・cuDNN無効のCUDA TTS・分離した依存パッケージです。APK基本操作と起動状態を修正。実機・最終品質・Mid相当の遅延を保証しません。[要求](docs/PRO_FINAL_REQUIREMENTS_BASELINE.md) · [51項目の監査](docs/PRO_FINAL_FEATURE_AUDIT.md)。ゲームは100登録/56成功経路で、残りの改善はP2です。

**2026-11-05 Phase C ソフトウェア確認：** 登録数は100/100。56本にC++/Pythonの成功ラウンドまたは生存目標の入力記録があり、44本は未認証です。100本の開始・プレイ・実際の終了画面を出力しましたが、敗北画面も含みます。Tronの効果音、Memory Matchのシャッフル、3ゲームのチャレンジ構成、Marioの状態管理と得点・進捗表示を修正。55本は共通イベント音のみで、4本の乱数差は追加確認が必要です。実機・実音・最終品質は未検証。[ゲーム別記録](docs/ARCADE_PHASE_C.md) · [実機導入の準備](docs/ARCADE_PHASE_C_HARDWARE_READINESS.md)。

**2026-11-04 Phase B3:** 正式100タイトルをC++/Pythonに登録済み。追加36タイトルは3難易度・勝敗計216件の入力リプレイを実機用C++と照合。100タイトルの基本ホスト検証・模擬HTTP統合、ファームウェアとAPK 2.0.0のビルドに合格。実機LED・音声・スマートフォンおよび製品品質の受入は未実施。[検証範囲](docs/ARCADE_PHASE_B3.md)。以下は過去のマイルストーン。

**2026-11-04 Phase B2:** 035/057/058/081/098 を追加し、登録は **64/100**。3難易度の全ラウンド、Mirror Laser の4ステージ、音声の部分書き込みと優先制御をソフトウェアで検証。実機・試聴・入力遅延は未検証。[詳細](docs/ARCADE_PHASE_B2.md)。

**2026-11-04 Phase B1:** 固定時間ステップと共有効果音基盤、017/085/092/095の3難易度と完全ラウンドのホスト検証。登録数59、実機・試聴未検証。[詳細](docs/ARCADE_PHASE_B1.md)。

**2026-11-04 引き継ぎ / A.1:** 59 本のターゲットカートリッジをソフトウェアに統合、41 本は未登録です。[通信修正と検証範囲](docs/ARCADE_HANDOFF_A1.md)。実機検証は未実施です。

PCのローカル音声エージェントと1台のESP32-S3による、16×16 LED、紅莉栖のピクセルペット、ドットマトリクスゲームの開発プロジェクトです。

[简体中文](README_ZH.md) · [English](README.md) · **日本語**

**2026-10-25：PCとスマートフォンのWeb画面をAmadeusに統合しました。** `/` に概要・照明・音楽・インタラクション・設定を集約し、`/pro.html` は同じ画面へ移動します。Androidも同一のWebソースを使用します。[画面と検証範囲](docs/UNIFIED_WEB.md) · [APKビルド](android-app/README.md)。

**2026-10-24：ソース・オフライン検証に加え、限定的な実機記録があります。全機能の実機受入は未完了です。** [現在の実装・導入ガイド](docs/PRO_FEATURES.ja.md)に、過去の18項目とコードの対応、設計上の相違を記載しています。

## 現在の実装

| 機能 | 実装 |
| --- | --- |
| 基盤 | RMT DMA、単一16×16パネルの座標変換（現在の実機は各行同方向、蛇行配線も選択可能）、表示状態の共通ロック、完成PWMフレームの取得、任意のGamma変換。 |
| 音声・対話 | PCでのキーワード検出、音声認識（既定はWhisper、SenseVoiceも選択可）、制御計画の検証、Ollamaのキャラクター設定、GPT-SoVITSの中日応答。起動語を除く際にも文末の疑問符を残すため、「助手，下一首？」と認識した場合は曲をスキップしません。一定時間の無操作または明示的な別れの言葉で待機に戻ります。終了を尋ねる質問や否定表現、「退出游戏」では対話を続けます。 |
| 長期記憶 | SQLiteによる事実・好み・会話の保存、資料分割、削除可能なRAG。既定は語彙検索、ローカルembeddingモデルも設定できます。 |
| 視覚 | PCカメラまたはAndroidの前面カメラからの入力、指先追跡、つまみ・投擲・反発、校正付き視線、近似頭部姿勢、在席・疲労・微笑の手がかりとペットの生活状態。 |
| ローカル音楽 | PCの音楽ライブラリ検索、Web／音声での選曲、一時停止・再開・シーク・前後の曲への移動・シャッフル・リピート、基板スピーカーと光環。SDカード不要。文字チャットで再生中に再開を指示した場合、再生順やリピート設定を変えた場合、曲が見つからなかった場合も再生を続けます。[ガイド](docs/LOCAL_MUSIC.ja.md)。 |
| 表示・ゲーム | 既存効果・ゲーム、世界線数字、終了通知、ピクセル編集、MIR波動、環境光、視線／手振り操作、手動／適応難度。 |
| 通信・UI | UDP ACK、既定の双方向Wi-Fi PCMと診断用USB音声、MCP HTTP/WS、独立した小智v1 Opusアダプター、WebGL、設定可能なAndroid接続先とDNS-SD。 |
| 実機なしの表示 | 正式C++エンジンをWASM化して動かせる、明示的なシミュレーション環境。 |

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
    Music[Audio file or direct URL] --> MIR[PC decoding and MIR]
    MIR --> S3
    S3 --> Matrix[16x16 WS2812B / games / pet]
    S3 --> Speaker[I2S speaker]
    S3 -->|Completed frame| Preview[WebGL preview]
```

PCから直接選べるモードは0〜31（18と25を除く）です。モード25では時間を指定します。「倒计时1.5分钟」と「打开1.5分钟倒计时」はどちらも90秒に、「打开30%的亮度」は輝度18/60に設定します。時間や割合、LED・照明効果・楽曲の番号はゲーム番号と区別します。「打开第33个灯珠」のような指示ではゲームを起動せず、聞き返します。ファームウェアのテキストコマンドでは整数引数を末尾まで検査します。26〜31は指先、サンドボックス、世界線、キャンバス、音楽流体、環境光です。PC側では19と21をそれぞれカートリッジ33と41に割り当てます。アーケードは内部でモード32を使い、[全101本のカートリッジ](docs/ARCADE_101_MICROLIGHT_INTEGRATION.md)の101番は MicroLight です。SpyHunter の101番は独立した Python 版の登録番号です。ゲーム起動の指示の末尾に「取消」「取消一下」「算了」があれば、起動を取り消します。末尾に「等一下」があれば起動を保留し、再度ゲームの指定を求めます。待機ペットの既存配色とユーザー指定画素を維持しています。

## 実行と検証

`pc-agent-vision/requirements-pro.txt`を使用し、音声・モデル資源は別途準備します。ガイドに従ってリポジトリ外のタスク専用キャッシュ／データパスを設定し、次のコマンドで実機なしのプレビューを起動できます。

```powershell
python -B pc-agent-vision/web_server.py --simulate --no-audio --port 8086
```

`http://127.0.0.1:8086/`を開きます。この経路では機器探索、モデル読込、カメラ・マイク取得、再生を行いません。実際のC++アニメーションにはWASMのビルドと`KURISU_RENDERER_WASM`の設定が必要です。未設定では限定的な静的サンプルのみです。

検証はESP-IDF全体ビルド、Pythonの実行時・通信・音声回帰、実際のC++エンジン、Opus符号化／復号、ブラウザー上の模擬操作、Androidコンパイルと署名確認です。**上記のオフライン検証では機器を操作していません。その後の実機応答・音声サンプル確認は別途記録し、全機能の受入完了とは区別します。** 生成物・モデル・キャッシュはコミットしません。

## 設計上の相違と帰属

過去SRSをそのまま全項目達成したわけではありません。Proの起動語判定はPC側で、板上WakeNetではありません。タイマーは粒子物理ではなく画素進捗、音楽は16kHzモノラルに変換、WebGLは測光校正済みのデジタルツインではなく可視化です。双方向音声／AEC、視線・表情の手法、DDA、サービス探索は後日の実機評価が必要です。CPUゼロ、安定60FPS、遅延、認識精度の新たな測定結果は主張しません。

保守：**刘超然 / Chaoran Liu**。チームメンバーの指先モジュールを正式統合しました。外部フレームワーク・事前学習モデル・キャラクター素材の権利とライセンスは各提供元に帰属します。統合作業は独自モデル学習ではありません。独立したリポジトリ全体のLICENSEはありません。

[現在のガイド](docs/PRO_FEATURES.ja.md) · [指先の統合](INTEGRATION.md) · [過去の音声基準](docs/VOICE_CONTROL_RECOVERY.md) · [過去のパネル試験](docs/MATRIX_16X16_VALIDATION.md)

2026-10-24配布では全画布コマンドのIPv4断片再構成、PCM TCP_NODELAY、自動聴取前のモデル予熱、起動語生成先の専用キャッシュ化を行いました。[限定的な実機記録](docs/hardware-checks-20261023.ja.md)と[現行の導入条件](docs/PRO_FEATURES.ja.md)を参照してください。全機能の受入は未完了です。
