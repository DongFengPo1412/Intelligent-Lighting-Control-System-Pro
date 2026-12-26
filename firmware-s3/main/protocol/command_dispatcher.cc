#include "command_dispatcher.h"
#include "text_integer_command.h"
#include "interaction_commands.h"
#include "network_audio.h"
#include "display_manager.h"
#include "board_led.h"
#include "audio_hal.h"
#include "network_auth.h"
#include "arcade_protocol.h"
#include "usb_json_reply.h"
#include <stdio.h>
#include <string.h>
#include <strings.h>
#include <cJSON.h>
#include <esp_log.h>
#include <driver/usb_serial_jtag.h>
#include <driver/usb_serial_jtag_vfs.h>

static const char* TAG = "CmdDispatcher";

static void SendReply(const char* msg)
{
    if (!msg) return;
    size_t length=strlen(msg),offset=0;
    while(offset<length) {
        int written=usb_serial_jtag_write_bytes(msg+offset,length-offset,pdMS_TO_TICKS(100));
        if(written<=0){ESP_LOGW(TAG,"USB reply incomplete");break;}
        offset+=size_t(written);
    }
    // Replies have one physical USB owner. printf is also mirrored to USB when
    // the secondary console is enabled, duplicating bytes (and pairing tokens).
}

CommandDispatcher& CommandDispatcher::GetInstance()
{
    static CommandDispatcher instance;
    return instance;
}

CommandDispatcher::CommandDispatcher()
    : task_handle_(nullptr),
      mic_task_handle_(nullptr),
      audio_play_task_handle_(nullptr),
      audio_ring_buf_(nullptr),
      is_running_(false),
      mic_streaming_(false)
{
}

CommandDispatcher::~CommandDispatcher()
{
    is_running_ = false;
    mic_streaming_ = false;
    if (task_handle_) {
        vTaskDelete(task_handle_);
        task_handle_ = nullptr;
    }
    if (mic_task_handle_) {
        vTaskDelete(mic_task_handle_);
        mic_task_handle_ = nullptr;
    }
    if (audio_play_task_handle_) {
        vTaskDelete(audio_play_task_handle_);
        audio_play_task_handle_ = nullptr;
    }
    if (audio_ring_buf_) {
        vRingbufferDelete(audio_ring_buf_);
        audio_ring_buf_ = nullptr;
    }
}
bool CommandDispatcher::SetMicStreaming(bool enabled)
{
    if (enabled && (!mic_task_handle_ || AudioHAL::GetInstance().EnableMic(true) != ESP_OK)) {
        ESP_LOGE(TAG, "Mic streaming unavailable: microphone worker/audio initialization failed");
        return false;
    }
    mic_streaming_ = enabled;
    AudioHAL::GetInstance().GuardGameAudioForCapture(enabled);
    if (!enabled) AudioHAL::GetInstance().EnableMic(false);
    ESP_LOGI(TAG, "Mic streaming toggled: %s", enabled ? "ENABLED" : "DISABLED");
    return true;
}

namespace {
// Register before touching the ring. A stop either sees this operation until
// its last counter update or closes the gate before it can take a block.
class PcmOperation {
public:
    explicit PcmOperation(std::atomic<uint32_t>& active) : active_(active) { ++active_; }
    ~PcmOperation() { --active_; }
    PcmOperation(const PcmOperation&) = delete;
    PcmOperation& operator=(const PcmOperation&) = delete;
private:
    std::atomic<uint32_t>& active_;
};
}

bool CommandDispatcher::EnqueuePcm(const void* data, size_t bytes) {
    if (!data || !bytes || bytes > 2048 || bytes % 2) return false;
    PcmOperation sending(audio_in_flight_);
    if (audio_stopping_.load()) return false;
    audio_received_.fetch_add(bytes / 2);
    if (audio_play_task_handle_ && audio_ring_buf_) {
        AudioHAL::GetInstance().NotifyExternalPlayback();
        if (xRingbufferSend(audio_ring_buf_, data, bytes, pdMS_TO_TICKS(100)) == pdTRUE)
            return true;
    }
    audio_dropped_.fetch_add(bytes / 2);
    return false;
}

bool CommandDispatcher::AbortAudio() {
    if (audio_abort_owner_.test_and_set()) return false;
    audio_stopping_.store(true);
    AudioHAL::GetInstance().ResetPcmStream();
    const TickType_t start = xTaskGetTickCount();
    while (audio_in_flight_.load()) {
        if (xTaskGetTickCount() - start >= pdMS_TO_TICKS(550)) {
            // Keep the gate closed. Only a successful retry may accept new PCM.
            audio_abort_owner_.clear();
            return false;
        }
        vTaskDelay(1);
    }
    size_t bytes = 0;
    void* block = nullptr;
    while (audio_ring_buf_ && (block = xRingbufferReceive(audio_ring_buf_, &bytes, 0))) {
        audio_dropped_.fetch_add(bytes / 2);
        vRingbufferReturnItem(audio_ring_buf_, block);
    }
    audio_stopping_.store(false);
    audio_abort_owner_.clear();
    return true;
}

esp_err_t CommandDispatcher::StartSerialTask(UBaseType_t priority, BaseType_t core_id)
{
    if (is_running_) return ESP_OK;

    is_running_ = true;

    // 0. 创建 32KB 深度环形缓冲蓄水池 (RingBuffer)，将 USB 极速接收与 I2S DMA 发声彻底解耦！
    if (AudioHAL::GetInstance().IsInitialized() && !audio_ring_buf_) {
        audio_ring_buf_ = xRingbufferCreate(32768, RINGBUF_TYPE_BYTEBUF);
        if (!audio_ring_buf_) {
            ESP_LOGE(TAG, "Failed to create audio ring buffer!");
            ESP_LOGW(TAG, "Continuing with serial control; PCM playback disabled");
        }
    }

    // 1. 启动专用音频播放消费任务 (运行在 Core 0，不与 Core 1 渲染任务争抢)
    BaseType_t ret = audio_ring_buf_ ? xTaskCreatePinnedToCore(
        AudioPlayTaskTrampoline,
        "audio_play_task",
        8192,
        this,
        priority > 1 ? priority : 2,
        &audio_play_task_handle_,
        core_id
    ) : pdFAIL;
    if (ret != pdPASS) {
        ESP_LOGE(TAG, "PCM playback unavailable: audio initialization/buffer/worker failed");
        if (audio_ring_buf_) { vRingbufferDelete(audio_ring_buf_); audio_ring_buf_ = nullptr; }
    }

    ret = xTaskCreatePinnedToCore(
        SerialTaskTrampoline,
        "serial_cmd_task",
        8192,
        this,
        priority,
        &task_handle_,
        core_id
    );

    if (ret != pdPASS) {
        ESP_LOGE(TAG, "Failed to create serial command task!");
        is_running_ = false;
        return ESP_FAIL;
    }

    // 启动后台麦克风音频流上传任务 (同样绑定至 Core 0，不抢占 Core 1 渲染任务)
    ret = AudioHAL::GetInstance().IsInitialized() ? xTaskCreatePinnedToCore(
        MicTaskTrampoline,
        "mic_stream_task",
        10240,
        this,
        priority > 1 ? priority - 1 : 1,
        &mic_task_handle_,
        core_id
    ) : pdFAIL;
    if (ret != pdPASS) ESP_LOGE(TAG, "Microphone streaming unavailable: audio initialization/worker failed");

    ESP_LOGI(TAG, "Core %d workers: serial=ready mic=%s pcm_play=%s", (int)core_id,
        mic_task_handle_ ? "ready" : "unavailable", audio_play_task_handle_ ? "ready" : "unavailable");
    return ESP_OK;
}

void CommandDispatcher::SerialTaskTrampoline(void* arg)
{
    CommandDispatcher* dispatcher = static_cast<CommandDispatcher*>(arg);
    dispatcher->SerialTaskLoop();
}

void CommandDispatcher::MicTaskTrampoline(void* arg)
{
    CommandDispatcher* dispatcher = static_cast<CommandDispatcher*>(arg);
    dispatcher->MicTaskLoop();
}

void CommandDispatcher::MicTaskLoop()
{
    const size_t chunk_samples = 240;
    int16_t mic_buf[chunk_samples];
    uint8_t packet[4 + chunk_samples * sizeof(int16_t)];
    packet[0] = 0x55;
    packet[1] = 0xAA;

    while (is_running_) {
        if (!mic_streaming_) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }

        size_t samples_read = 0;
        esp_err_t ret = AudioHAL::GetInstance().ReadMic(mic_buf, chunk_samples, &samples_read, 200);
        if (ret == ESP_OK && samples_read > 0) {
            uint16_t payload_bytes = (uint16_t)(samples_read * sizeof(int16_t));
            packet[2] = (payload_bytes >> 8) & 0xFF;
            packet[3] = payload_bytes & 0xFF;
            memcpy(&packet[4], mic_buf, payload_bytes);
            if(NetworkAudio::GetInstance().Connected())NetworkAudio::GetInstance().SendMic(mic_buf,samples_read);
            else usb_serial_jtag_write_bytes(packet, 4 + payload_bytes, pdMS_TO_TICKS(50));
        } else {
            vTaskDelay(pdMS_TO_TICKS(15));
        }
    }
    vTaskDelete(NULL);
}

void CommandDispatcher::AudioPlayTaskTrampoline(void* arg)
{
    CommandDispatcher* dispatcher = static_cast<CommandDispatcher*>(arg);
    dispatcher->AudioPlayTaskLoop();
}

void CommandDispatcher::AudioPlayTaskLoop()
{
    ESP_LOGI(TAG, "Audio playback consumer task started (DMA RingBuffer Pipeline)");
    uint32_t idle_ms = 0;

    while (is_running_) {
        if (!audio_ring_buf_) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }

        if (audio_stopping_.load()) {
            idle_ms = 0;
            vTaskDelay(1);
            continue;
        }
        PcmOperation consuming(audio_in_flight_);
        if (audio_stopping_.load()) continue;
        size_t item_size = 0;
        // 每次从环形缓冲区提取最多 960 字节 (480 个 16-bit 采样 = 30ms 音频)
        uint8_t* item = (uint8_t*)xRingbufferReceiveUpTo(
            audio_ring_buf_,
            &item_size,
            pdMS_TO_TICKS(50),
            960
        );

        if (item && item_size > 0) {
            idle_ms = 0;
            size_t sample_count = item_size / sizeof(int16_t);
            if (!audio_stopping_.load() &&
                AudioHAL::GetInstance().PlayMonoPcm((const int16_t*)item, sample_count, &audio_stopping_) == ESP_OK) {
                audio_played_.fetch_add(sample_count);
            } else {
                // Count input blocks that did not complete, including cancelled ones.
                audio_dropped_.fetch_add(sample_count);
                if (!audio_stopping_.load()) audio_errors_.fetch_add(1);
            }
            vRingbufferReturnItem(audio_ring_buf_, (void*)item);
        } else {
            if (AudioHAL::GetInstance().HasPendingPcmStream()) {
                idle_ms += 60;
                if (idle_ms >= 150) {
                    // The last interpolated frame can fail after its input
                    // samples were counted. A busy mutex leaves it pending.
                    const esp_err_t flush = AudioHAL::GetInstance().FlushPcmStream();
                    if (flush != ESP_OK && flush != ESP_ERR_NOT_FINISHED) {
                        audio_errors_.fetch_add(1);
                    }
                    idle_ms = 0;
                }
            } else {
                idle_ms = 0;
            }
            vTaskDelay(pdMS_TO_TICKS(10));
        }
    }

    AudioHAL::GetInstance().ResetPcmStream();
    vTaskDelete(NULL);
}

void CommandDispatcher::SerialTaskLoop()
{
    ESP_LOGI(TAG, "Serial command listening loop entered (USB-Serial-JTAG Hardware Driver).");

    usb_serial_jtag_driver_config_t config = {
        .tx_buffer_size = 512,
        .rx_buffer_size = 4096,
    };
    esp_err_t err = usb_serial_jtag_driver_install(&config);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "usb_serial_jtag_driver_install: %s (might already be installed)", esp_err_to_name(err));
    }
    if (usb_serial_jtag_is_driver_installed()) {
        // The secondary console must share the installed driver's FIFO owner.
        // Leaving VFS on its polling backend races direct driver replies and
        // burns CPU waiting on an unread USB console during Wi-Fi commands.
        usb_serial_jtag_vfs_use_driver();
    }

    char line_buf[256];
    int line_idx = 0;
    uint8_t rx_buf[512];

    enum AudioRxState {
        STATE_TEXT = 0,
        STATE_AUDIO_SYNC2,
        STATE_AUDIO_LEN1,
        STATE_AUDIO_LEN2,
        STATE_AUDIO_PAYLOAD
    };
    AudioRxState rx_state = STATE_TEXT;
    uint16_t audio_expected_len = 0;
    uint16_t audio_received_len = 0;
    static uint8_t audio_payload[2048];

    while (is_running_) {
        int bytes_read = usb_serial_jtag_read_bytes(rx_buf, sizeof(rx_buf), pdMS_TO_TICKS(10));
        if (bytes_read > 0) {
            for (int i = 0; i < bytes_read; i++) {
                uint8_t b = rx_buf[i];

                switch (rx_state) {
                    case STATE_TEXT:
                        if (b == 0xAA) {
                            rx_state = STATE_AUDIO_SYNC2;
                        } else if (b == '\n' || b == '\r') {
                            if (line_idx > 0) {
                                line_buf[line_idx] = '\0';
                                ProcessLine(line_buf);
                                line_idx = 0;
                            }
                        } else if (line_idx < (int)sizeof(line_buf) - 1) {
                            line_buf[line_idx++] = (char)b;
                        }
                        break;

                    case STATE_AUDIO_SYNC2:
                        if (b == 0x55) {
                            rx_state = STATE_AUDIO_LEN1;
                        } else {
                            // 0xAA 不是帧头，回退处理
                            if (line_idx < (int)sizeof(line_buf) - 2) {
                                line_buf[line_idx++] = (char)0xAA;
                                line_buf[line_idx++] = (char)b;
                            }
                            rx_state = STATE_TEXT;
                        }
                        break;

                    case STATE_AUDIO_LEN1:
                        audio_expected_len = ((uint16_t)b) << 8;
                        rx_state = STATE_AUDIO_LEN2;
                        break;

                    case STATE_AUDIO_LEN2:
                        audio_expected_len |= (uint16_t)b;
                        audio_received_len = 0;
                        if (audio_expected_len == 0 || audio_expected_len > sizeof(audio_payload)) {
                            // 异常长度，重置状态
                            rx_state = STATE_TEXT;
                        } else {
                            rx_state = STATE_AUDIO_PAYLOAD;
                        }
                        break;

                    case STATE_AUDIO_PAYLOAD: {
                        size_t needed = audio_expected_len - audio_received_len;
                        size_t available = bytes_read - i;
                        size_t take = (needed < available) ? needed : available;
                        memcpy(&audio_payload[audio_received_len], &rx_buf[i], take);
                        audio_received_len += take;
                        i += (take - 1); // for-loop 自增 i++
                        if (audio_received_len >= audio_expected_len) {
                            EnqueuePcm(audio_payload, audio_received_len);
                            rx_state = STATE_TEXT;
                        }
                        break;
                    }
                }
            }
        }
    }

    vTaskDelete(NULL);
}

void CommandDispatcher::SendStatus()
{
    DisplayManager& dm = DisplayManager::GetInstance();

    int mode = (int)dm.GetMode();
    bool cd_active = dm.IsCountdownActive();
    uint32_t cd_rem = dm.GetCountdownRemainingSeconds();

    char status_buf[160];
    snprintf(status_buf, sizeof(status_buf),
             "{\"type\":\"status\",\"mode\":%d,\"countdown_active\":%s,\"countdown_remaining\":%u}\r\n",
             mode, cd_active ? "true" : "false", (unsigned int)cd_rem);
    SendReply(status_buf);
}

bool CommandDispatcher::ProcessLine(const char* line, bool reply_serial, bool is_authenticated, bool is_manual_user)
{
    if (!line || strlen(line) == 0) return false;

    // 去除前导空白
    while (*line == ' ' || *line == '\t') line++;
    if (*line == '\0') return false;

    ESP_LOGD(TAG, "External command received");

    // 1. 旧版音乐频谱流 (兼容中阶 "f,beat,b0,b1...")
    if (strncmp(line, "f,", 2) == 0) {
        return DisplayManager::GetInstance().FeedSpectrumSerial(line);
    }

    // 2. JSON 格式指令
    if (*line == '{') {
        if (reply_serial) {
            cJSON* request=cJSON_ParseWithOpts(line,nullptr,true);
            cJSON* name=cJSON_GetObjectItemCaseSensitive(request,"cmd");
            const bool pair=cJSON_IsString(name) && !strcasecmp(name->valuestring,"pair");
            const bool status=cJSON_IsString(name) && !strcasecmp(name->valuestring,"status");
            const char* key=pair ? NetworkAuth::GetInstance().TokenForUsbPairing() : "";
            const bool ok=usb_json_reply::ValidId(request) && (pair ? key[0]!=0 : request && ProcessJsonCommand(line,false,is_authenticated,is_manual_user));
            cJSON* response=cJSON_CreateObject();
            cJSON_AddStringToObject(response,"status",ok?"ok":"error");
            if(pair && ok)cJSON_AddStringToObject(response,"control_token",key);
            if(status && ok) {
                auto& dm=DisplayManager::GetInstance();
                cJSON_AddStringToObject(response,"type","status");
                cJSON_AddNumberToObject(response,"mode",(int)dm.GetMode());
                cJSON_AddBoolToObject(response,"countdown_active",dm.IsCountdownActive());
                cJSON_AddNumberToObject(response,"countdown_remaining",dm.GetCountdownRemainingSeconds());
            }
            if(!ok)cJSON_AddStringToObject(response,"error","invalid_command");
            usb_json_reply::Send(response,request,SendReply);
            cJSON_Delete(response);cJSON_Delete(request);
            return ok;
        }
        if (ProcessJsonCommand(line, reply_serial, is_authenticated, is_manual_user)) {
            if (reply_serial) SendReply("{\"status\":\"ok\"}\r\n");
            return true;
        }
    }

    // 3. 极速纯文本短语指令
    if (*line != '{' && ProcessTextCommand(line, false, is_authenticated, is_manual_user)) {
        if (reply_serial) {
            if(!strcasecmp(line,"status"))SendStatus();
            else SendReply("{\"status\":\"ok\"}\r\n");
        }
        return true;
    }

    ESP_LOGW(TAG, "Unrecognized command: %s", line);
    if (reply_serial) SendReply("{\"status\":\"error\",\"msg\":\"unknown_command\"}\r\n");
    return false;
}

bool CommandDispatcher::ProcessJsonCommand(const char* json_str, bool reply_serial, bool is_authenticated, bool is_manual_user)
{
    cJSON* root = cJSON_Parse(json_str);
    if (!root) {
        ESP_LOGE(TAG, "JSON parse error");
        return false;
    }

    cJSON* cmd_item = cJSON_GetObjectItem(root, "cmd");
    if (!cmd_item || !cJSON_IsString(cmd_item)) {
        cJSON_Delete(root);
        return false;
    }

    const char* cmd = cmd_item->valuestring;
    // Avoid USB-console backpressure on continuous Wi-Fi control streams.
    ESP_LOGD(TAG, "Command: %s", cmd);
    DisplayManager& dm = DisplayManager::GetInstance();
    if (!strcmp(cmd, "audio_abort")) {
        cJSON_Delete(root);
        return AbortAudio();
    }
    DisplayManager::CanvasSource canvas_source = is_manual_user ? DisplayManager::CanvasSource::MANUAL_USER : DisplayManager::CanvasSource::JETSON;
    int extended = HandleInteractionCommand(cmd, root, dm, canvas_source);
    if(extended>=0){cJSON_Delete(root);return extended==1;}

    // {"cmd":"countdown", "seconds":60}
    if (strcasecmp(cmd, "countdown") == 0) {
        cJSON* sec_item = cJSON_GetObjectItem(root, "seconds");
        if (cJSON_IsNumber(sec_item) && sec_item->valuedouble == sec_item->valueint && sec_item->valueint > 0 && sec_item->valueint <= 86400) {
            dm.StartCountdown((uint32_t)sec_item->valueint);
            cJSON_Delete(root);
            return true;
        }
    }
    // {"cmd":"stop_countdown"}
    else if (strcasecmp(cmd, "stop_countdown") == 0) {
        dm.StopCountdown();
        cJSON_Delete(root);
        return true;
    }
    // {"cmd":"arcade", "action":"select"|"input"|"start"|"pause"|"resume"|"reset"|"exit"}
    else if (strcasecmp(cmd, "arcade") == 0) {
        if (!arcade_protocol::Valid(root)) { cJSON_Delete(root); return false; }
        cJSON* action = cJSON_GetObjectItemCaseSensitive(root, "action");
        if (strcmp(action->valuestring, "select") && strcmp(action->valuestring, "status") &&
            strcmp(action->valuestring, "exit") && !dm.SnapshotArcade().active) {
            cJSON_Delete(root); return false;
        }
        cJSON* act_item = cJSON_GetObjectItem(root, "action");
        if (cJSON_IsString(act_item)) {
            const char* act = act_item->valuestring;
            if (strcasecmp(act, "select") == 0) {
                cJSON* gid_item = cJSON_GetObjectItem(root, "game_id");
                  if (cJSON_IsNumber(gid_item) && gid_item->valuedouble == gid_item->valueint &&
                      gid_item->valueint > 0 && gid_item->valueint <= 255) {
                    bool ok = dm.ArcadeSelectGame((uint8_t)gid_item->valueint);
                    cJSON_Delete(root);
                    return ok;
                }
                cJSON_Delete(root);
                return false;
            } else if (strcasecmp(act, "config") == 0) {
                auto difficulty=cJSON_GetObjectItemCaseSensitive(root,"difficulty");
                bool ok=dm.ArcadeConfigure(cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(root,"sound_enabled")),
                    cJSON_GetObjectItemCaseSensitive(root,"sound_volume")->valueint,difficulty?difficulty->valueint:-1);
                cJSON_Delete(root);return ok;
            } else if (strcasecmp(act, "players") == 0) {
                bool ok = dm.ArcadePlayers((uint8_t)cJSON_GetObjectItemCaseSensitive(root,"count")->valueint);
                cJSON_Delete(root);
                return ok;
            } else if (strcasecmp(act, "input") == 0) {
                cJSON* down_item = cJSON_GetObjectItem(root, "down");
                cJSON* press_item = cJSON_GetObjectItem(root, "pressed");
                uint16_t down = (down_item && cJSON_IsNumber(down_item)) ? (uint16_t)down_item->valueint : 0;
                uint16_t press = (press_item && cJSON_IsNumber(press_item)) ? (uint16_t)press_item->valueint : 0;
                bool ok = dm.ArcadeInput(down, press);
                cJSON_Delete(root);
                return ok;
            } else if (strcasecmp(act, "start") == 0) {
                dm.ArcadeStart();
            } else if (strcasecmp(act, "pause") == 0) {
                dm.ArcadePause();
            } else if (strcasecmp(act, "resume") == 0) {
                dm.ArcadeResume();
            } else if (strcasecmp(act, "reset") == 0) {
                dm.ArcadeReset();
            } else if (strcasecmp(act, "exit") == 0) {
                dm.ArcadeExit();
            } else if (strcasecmp(act, "heartbeat") == 0) {
                dm.ArcadeHeartbeat();
            }
        }
        cJSON_Delete(root);
        return true;
    }
    // {"cmd":"mode", "val":4} / {"cmd":"mode", "mode":4}
    else if (strcasecmp(cmd, "mode") == 0) {
        cJSON* val_item = cJSON_GetObjectItem(root, "val");
        if (!val_item) val_item = cJSON_GetObjectItem(root, "mode");
        if (cJSON_IsNumber(val_item) && val_item->valuedouble == val_item->valueint && IsDirectDisplayMode(val_item->valueint)) {
            if (!is_manual_user && dm.IsManualOverrideActive()) {
                cJSON_Delete(root);
                return false;
            }
            dm.SetMode(val_item->valueint);
            if (is_manual_user) {
                dm.SetManualOverride(true);
            }
            cJSON_Delete(root);
            return true;
        }
    }
    // {"cmd":"brightness", "val":20}
    else if (strcasecmp(cmd, "brightness") == 0) {
        cJSON* val_item = cJSON_GetObjectItem(root, "val");
        if (cJSON_IsNumber(val_item) && val_item->valuedouble == val_item->valueint && val_item->valueint >= 0 && val_item->valueint <= 60) {
            dm.SetBrightness((uint8_t)val_item->valueint);
            cJSON_Delete(root);
            return true;
        }
    }
    // {"cmd":"release_visual_control"} / {"cmd":"release_control"}
    else if (strcasecmp(cmd, "release_visual_control") == 0 || strcasecmp(cmd, "release_control") == 0) {
        if (!is_manual_user) {
            cJSON_Delete(root);
            return false;
        }
        dm.SetManualOverride(false);
        cJSON_Delete(root);
        return true;
    }
    // Explicit physical USB pairing; this credential is NEVER returned over UDP.
    else if (strcasecmp(cmd, "pair") == 0) {
        // Handled only by the physical SerialTask/ProcessLine reply path.
        cJSON_Delete(root); return false;
    }
    // {"cmd":"status"}
    else if (strcasecmp(cmd, "status") == 0) {
        if (reply_serial) SendStatus();
        cJSON_Delete(root);
        return true;
    }
    // {"cmd":"beep"}
    else if (strcasecmp(cmd, "beep") == 0) {
        bool ok = AudioHAL::GetInstance().PlayBeep(1000, 200) == ESP_OK;
        cJSON_Delete(root);
        return ok;
    }
    // {"cmd":"volume", "val":70}
    else if (strcasecmp(cmd, "volume") == 0) {
        cJSON* val_item = cJSON_GetObjectItem(root, "val");
        if (!val_item) val_item = cJSON_GetObjectItem(root, "volume");
        if (cJSON_IsNumber(val_item) && val_item->valuedouble == val_item->valueint && val_item->valueint >= 0 && val_item->valueint <= 100) {
            const bool ok = AudioHAL::GetInstance().SetVolume(val_item->valueint) == ESP_OK;
            cJSON_Delete(root);
            return ok;
        }
    }
    // {"cmd":"board_led", "mode":"green"} / {"cmd":"board_led", "val":"green"}
    else if (strcasecmp(cmd, "board_led") == 0) {
        cJSON* mode_item = cJSON_GetObjectItem(root, "mode");
        if (!mode_item) mode_item = cJSON_GetObjectItem(root, "val");
        if (mode_item && cJSON_IsString(mode_item)) {
            const char* m = mode_item->valuestring;
            if (strcasecmp(m, "pairing") == 0 || strcasecmp(m, "breathe") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::BREATHE_PAIRING);
            } else if (strcasecmp(m, "initializing") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::INITIALIZING);
            } else if (strcasecmp(m, "green") == 0 || strcasecmp(m, "speaking") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::SOLID_GREEN);
            } else if (strcasecmp(m, "blue") == 0 || strcasecmp(m, "connected") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::SOLID_BLUE);
            } else if (strcasecmp(m, "listening") == 0 || strcasecmp(m, "listen") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::LISTENING_LOW);
            } else if (strcasecmp(m, "hearing") == 0 || strcasecmp(m, "speaking_user") == 0 || strcasecmp(m, "red") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::LISTENING_HIGH);
            } else if (strcasecmp(m, "active") == 0 || strcasecmp(m, "wake") == 0 || strcasecmp(m, "thinking") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::ACTIVE_INTERACT);
            } else if (strcasecmp(m, "off") == 0) {
                BoardLed::GetInstance().SetMode(BoardLedMode::OFF);
            } else {
                cJSON_Delete(root);
                return false;
            }
            cJSON_Delete(root);
            return true;
        }
    }
    // {"cmd":"kurisu"} / {"cmd":"pet"}
    else if (strcasecmp(cmd, "kurisu") == 0 || strcasecmp(cmd, "pet") == 0) {
        dm.SetMode(DisplayMode::KURISU_DESK_PET);
        cJSON_Delete(root);
        return true;
    }
    // {"cmd":"mic", "enable":true}
    else if (strcasecmp(cmd, "mic") == 0) {
        if (!reply_serial && !is_authenticated) {
            cJSON_Delete(root);
            return false;
        }
        cJSON* en_item = cJSON_GetObjectItem(root, "enable");
        if (en_item && cJSON_IsBool(en_item)) {
            bool ok = SetMicStreaming(cJSON_IsTrue(en_item));
            cJSON_Delete(root);
            return ok;
        }
    }
    // {"cmd":"game", "name":"snake", "dx":1, "dy":0}
    else if (strcasecmp(cmd, "game") == 0) {
        cJSON* name_item = cJSON_GetObjectItem(root, "name");
        if (name_item && cJSON_IsString(name_item)) {
            if (strcasecmp(name_item->valuestring, "snake") == 0) {
                cJSON* dx = cJSON_GetObjectItem(root, "dx");
                cJSON* dy = cJSON_GetObjectItem(root, "dy");
                if (cJSON_IsNumber(dx) && cJSON_IsNumber(dy) &&
                    dx->valuedouble == dx->valueint && dy->valuedouble == dy->valueint &&
                    ((dx->valueint == 0 && (dy->valueint == -1 || dy->valueint == 1)) ||
                     (dy->valueint == 0 && (dx->valueint == -1 || dx->valueint == 1)))) {
                    dm.SnakeMove(dx->valueint, dy->valueint);
                    cJSON_Delete(root);
                    return true;
                }
            } else if (strcasecmp(name_item->valuestring, "tetris") == 0) {
                cJSON* act = cJSON_GetObjectItem(root, "action");
                if (act && cJSON_IsString(act)) {
                    if (strcasecmp(act->valuestring, "left") == 0) dm.TetrisMove(-1);
                    else if (strcasecmp(act->valuestring, "right") == 0) dm.TetrisMove(1);
                    else if (strcasecmp(act->valuestring, "rot") == 0) dm.TetrisRotate();
                    else if (strcasecmp(act->valuestring, "drop") == 0) dm.TetrisDrop();
                    else { cJSON_Delete(root); return false; }
                    cJSON_Delete(root);
                    return true;
                }
            }
        }
    }

    cJSON_Delete(root);
    return false;
}

bool CommandDispatcher::ProcessTextCommand(const char* text_str, bool reply_serial, bool is_authenticated, bool is_manual_user)
{
    DisplayManager& dm = DisplayManager::GetInstance();

    // 1. 倒计时: "countdown 60" / "cd 60"
    int seconds = 0;
    if (ParseTextIntegers(text_str, "countdown", seconds) ||
        ParseTextIntegers(text_str, "cd", seconds)) {
        if (seconds <= 0 || seconds > 86400) return false;
        dm.StartCountdown((uint32_t)seconds);
        return true;
    }
    if (strcasecmp(text_str, "stop_countdown") == 0 || strcasecmp(text_str, "stop_cd") == 0) {
        dm.StopCountdown();
        return true;
    }

    // 1.1 手动控制权释放: "release_visual_control" / "release_control"
    if (strcasecmp(text_str, "release_visual_control") == 0 || strcasecmp(text_str, "release_control") == 0) {
        if (!is_manual_user) return false;
        dm.SetManualOverride(false);
        return true;
    }

    // 2. 模式数字切换: "mode 23"
    int mode_num = -1;
    if (ParseTextIntegers(text_str, "mode", mode_num)) {
        if (!IsDirectDisplayMode(mode_num)) return false;
        if (!is_manual_user && dm.IsManualOverrideActive()) return false;
        dm.SetMode(mode_num);
        if (is_manual_user) {
            dm.SetManualOverride(true);
            if (mode_num == static_cast<int>(DisplayMode::PIXEL_CANVAS)) {
                dm.SetCanvasSource(DisplayManager::CanvasSource::MANUAL_USER);
            }
        }
        return true;
    }

    // 3. 模式快捷英文别名
    auto set_manual_mode = [&](DisplayMode m) {
        if (!is_manual_user && dm.IsManualOverrideActive()) return false;
        dm.SetMode(m);
        if (is_manual_user) {
            dm.SetManualOverride(true);
            if (m == DisplayMode::PIXEL_CANVAS) {
                dm.SetCanvasSource(DisplayManager::CanvasSource::MANUAL_USER);
            }
        }
        return true;
    };
    if (strcasecmp(text_str, "off") == 0)           { return set_manual_mode(DisplayMode::OFF); }
    if (strcasecmp(text_str, "rainbow") == 0)       { return set_manual_mode(DisplayMode::RAINBOW_WAVE); }
    if (strcasecmp(text_str, "aurora") == 0)        { return set_manual_mode(DisplayMode::AURORA_BREATHE); }
    if (strcasecmp(text_str, "meteor") == 0)        { return set_manual_mode(DisplayMode::METEOR_TRAIL); }
    if (strcasecmp(text_str, "stars") == 0)         { return set_manual_mode(DisplayMode::TWINKLE_STARS); }
    if (strcasecmp(text_str, "cycle") == 0)         { return set_manual_mode(DisplayMode::COLOR_CYCLE); }
    if (strcasecmp(text_str, "rain") == 0)          { return set_manual_mode(DisplayMode::MATRIX_RAIN); }
    if (strcasecmp(text_str, "ripple") == 0)        { return set_manual_mode(DisplayMode::CENTER_RIPPLE); }
    if (strcasecmp(text_str, "smile") == 0)         { return set_manual_mode(DisplayMode::FACE_SMILE); }
    if (strcasecmp(text_str, "cry") == 0)           { return set_manual_mode(DisplayMode::FACE_CRY); }
    if (strcasecmp(text_str, "neutral") == 0)       { return set_manual_mode(DisplayMode::FACE_NEUTRAL); }
    if (strcasecmp(text_str, "dynamic") == 0 || strcasecmp(text_str, "face") == 0 || strcasecmp(text_str, "emoji") == 0) { return set_manual_mode(DisplayMode::FACE_DYNAMIC); }
    if (strcasecmp(text_str, "kurisu") == 0 || strcasecmp(text_str, "pet") == 0) { return set_manual_mode(DisplayMode::KURISU_DESK_PET); }
    if (strcasecmp(text_str, "spectrum") == 0)      { return set_manual_mode(DisplayMode::AUDIO_SPECTRUM); }
    if (strcasecmp(text_str, "snake") == 0)         { return set_manual_mode(DisplayMode::SNAKE_GAME); }
    if (strcasecmp(text_str, "tetris") == 0)        { return set_manual_mode(DisplayMode::TETRIS_GAME); }
    if (strcasecmp(text_str, "fire") == 0)          { return set_manual_mode(DisplayMode::CYBER_FIRE); }
    if (strcasecmp(text_str, "matrix") == 0)        { return set_manual_mode(DisplayMode::MATRIX_RAIN_PRO); }
    if (strcasecmp(text_str, "beep") == 0)          { return AudioHAL::GetInstance().PlayBeep(1000, 200) == ESP_OK; }
    if (strcasecmp(text_str, "mic on") == 0) {
        if (!reply_serial && !is_authenticated) return false;
        return SetMicStreaming(true);
    }
    if (strcasecmp(text_str, "mic off") == 0) {
        if (!reply_serial && !is_authenticated) return false;
        return SetMicStreaming(false);
    }
    if (strcasecmp(text_str, "board_led green") == 0 || strcasecmp(text_str, "led green") == 0 || strcasecmp(text_str, "led speaking") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::SOLID_GREEN);
        return true;
    }
    if (strcasecmp(text_str, "board_led pairing") == 0 || strcasecmp(text_str, "led pairing") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::BREATHE_PAIRING);
        return true;
    }
    if (strcasecmp(text_str, "board_led blue") == 0 || strcasecmp(text_str, "led blue") == 0 || strcasecmp(text_str, "led connected") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::SOLID_BLUE);
        return true;
    }
    if (strcasecmp(text_str, "board_led listening") == 0 || strcasecmp(text_str, "led listening") == 0 || strcasecmp(text_str, "led listen") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::LISTENING_LOW);
        return true;
    }
    if (strcasecmp(text_str, "board_led hearing") == 0 || strcasecmp(text_str, "led hearing") == 0 || strcasecmp(text_str, "led red") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::LISTENING_HIGH);
        return true;
    }
    if (strcasecmp(text_str, "board_led active") == 0 || strcasecmp(text_str, "led active") == 0 || strcasecmp(text_str, "led thinking") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::ACTIVE_INTERACT);
        return true;
    }
    if (strcasecmp(text_str, "board_led off") == 0 || strcasecmp(text_str, "led off") == 0) {
        BoardLed::GetInstance().SetMode(BoardLedMode::OFF);
        return true;
    }

    // 4. 亮度微调: "brightness 25" / "b 25"
    int br = 0;
    if (ParseTextIntegers(text_str, "brightness", br) || ParseTextIntegers(text_str, "b", br)) {
        if (br < 0 || br > 60) return false;
        dm.SetBrightness((uint8_t)br);
        return true;
    }

    // 4.1 音量微调: "volume 70" / "v 70"
    int vol = 0;
    if (ParseTextIntegers(text_str, "volume", vol) || ParseTextIntegers(text_str, "v", vol)) {
        if (vol < 0 || vol > 100) return false;
        return AudioHAL::GetInstance().SetVolume(vol) == ESP_OK;
    }

    // 5. 状态查询: "status"
    if (strcasecmp(text_str, "status") == 0) {
        if (reply_serial) SendStatus();
        return true;
    }

    // 6. 游戏快速指令
    int dx = 0, dy = 0;
    if (ParseTextIntegers(text_str, "snake", dx, &dy)) {
        dm.SnakeMove(dx, dy);
        return true;
    }
    if (strcasecmp(text_str, "tetris left") == 0)  { dm.TetrisMove(-1); return true; }
    if (strcasecmp(text_str, "tetris right") == 0) { dm.TetrisMove(1); return true; }
    if (strcasecmp(text_str, "tetris rot") == 0)   { dm.TetrisRotate(); return true; }
    if (strcasecmp(text_str, "tetris drop") == 0)  { dm.TetrisDrop(); return true; }

    return false;
}
