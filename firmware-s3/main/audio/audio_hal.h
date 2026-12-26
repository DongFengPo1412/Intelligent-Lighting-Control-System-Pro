#pragma once

#include <esp_err.h>
#include <driver/gpio.h>
#include <driver/i2s_std.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <cstdint>
#include <cstddef>
#include <atomic>
#include <vector>
#include "audio_priority.h"
#include "game_audio_stream.h"
#include "audio_sample_format.h"
#include "afe_sample_stream.h"
#if defined(CONFIG_AUDIO_ENABLE_AFE)
#include "esp_afe_sr_iface.h"
#include "esp_afe_sr_models.h"
#endif

class AudioHAL {
public:
    static AudioHAL& GetInstance() {
        static AudioHAL instance;
        return instance;
    }

    // 初始化 I2S 硬件通道 (INMP441 麦克风输入 + MAX98357A 扬声器输出)
    esp_err_t Init(
        gpio_num_t mic_ws   = GPIO_NUM_4,
        gpio_num_t mic_sck  = GPIO_NUM_5,
        gpio_num_t mic_din  = GPIO_NUM_6,
        gpio_num_t spk_dout = GPIO_NUM_7,
        gpio_num_t spk_bclk = GPIO_NUM_15,
        gpio_num_t spk_lrck = GPIO_NUM_16
    );

    // 播放指定频率与时长的硬件提示音 (正弦波合成，用于开机自检与指令反馈)
    esp_err_t PlayBeep(uint32_t freq_hz = 880, uint32_t duration_ms = 300);

    // 播放一段 PCM 16-bit 音频数据
    esp_err_t PlayPcm(const int16_t* pcm_data, size_t samples, size_t* bytes_written = nullptr);

    // 播放单声道 16-bit PCM (根据音量系数映射至 32-bit，对齐中阶 NoAudioCodecSimplex)
    esp_err_t PlayMonoPcm(const int16_t* mono_samples, size_t count,
                          const std::atomic<bool>* stopping = nullptr);
    esp_err_t FlushPcmStream();
    void ResetPcmStream();
    bool HasPendingPcmStream() const;
    void NotifyExternalPlayback();
    void GuardGameAudioForCapture(bool active){playback_priority_.Capture(active);if(active)NotifyExternalPlayback();}
    arcade::AudioWriteResult TryPlayGamePcm(const int16_t* mono_samples,size_t count);

    // 从 INMP441 读取一段麦克风采样数据 (16kHz 16-bit 单声道)
    esp_err_t ReadMic(int16_t* dest_buf, size_t max_samples, size_t* samples_read, uint32_t timeout_ms = 200);

    // 扬声器音量控制 (0 - 100，默认 70，采用平方律 pow(vol/100, 2) * 65536 映射)
    esp_err_t SetVolume(int volume_percent);
    int GetVolume() const { return output_volume_.load(); }

    // 扬声器通道动态启停 (自动休眠管理，彻底消除空闲时的 RMT 与地回路电磁杂音)
    esp_err_t EnableSpeaker(bool enable);
    bool IsSpeakerEnabled() const { return speaker_enabled_; }

    // 麦克风通道硬件启停控制 (按需启动 DMA，防止长时间空载溢出)
    esp_err_t EnableMic(bool enable);
    bool IsMicEnabled() const { return mic_enabled_; }
    uint32_t GetMicStreamGeneration() const { return mic_stream_generation_.load(std::memory_order_relaxed); }

    // 硬件状态查询
    bool IsInitialized() const { return initialized_; }
#if defined(CONFIG_AUDIO_ENABLE_AFE)
    uint32_t GetAfeProcessedSamples() const { return afe_processed_samples_.load(); }
    uint32_t GetAfeFallbackSamples() const { return afe_fallback_samples_.load(); }
#endif

private:
    AudioHAL();
    ~AudioHAL();

    AudioHAL(const AudioHAL&) = delete;
    AudioHAL& operator=(const AudioHAL&) = delete;

    void ResetSpeakerTimer();

    i2s_chan_handle_t tx_chan_; // MAX98357A 输出通道
    i2s_chan_handle_t rx_chan_; // INMP441 输入通道
    esp_timer_handle_t spk_power_timer_; // 扬声器自动休眠定时器
    SemaphoreHandle_t playback_mutex_;
    SemaphoreHandle_t settings_mutex_;
    SemaphoreHandle_t mic_mutex_;
    AudioPriorityGate playback_priority_;
    int32_t tx_buffer_[480]; // Mono; protected by playback_mutex_, off the task stack. Holds resampled 24k frames.
    int32_t rx_raw_buf_[256]; // Mono 32-bit I2S raw buffer; protected by mic_mutex_, off the task stack.
    int16_t rx_shifted_buf_[256]; // Mono 16-bit shifted buffer; protected by mic_mutex_, off the task stack.
    int32_t pending_game_buf_[240];
    size_t pending_game_frames_ = 0;
    size_t pending_game_offset_ = 0;
    audio_pcm::Resampler16kTo24k game_resampler_;
    audio_pcm::PcmPlaybackPipeline pcm_pipeline_;
    std::atomic<uint32_t> pcm_stream_generation_{1};
    std::atomic<int> output_volume_;
    std::atomic<uint32_t> volume_factor_;
    int saved_volume_;
    bool initialized_;
    bool speaker_enabled_;
    bool mic_enabled_;
    std::atomic<uint32_t> mic_stream_generation_{0};
#if defined(CONFIG_AUDIO_ENABLE_AFE)
    const esp_afe_sr_iface_t* afe_iface_ = nullptr;
    esp_afe_sr_data_t* afe_data_ = nullptr;
    audio_afe::AfeSampleStream afe_stream_;
    std::vector<int16_t> afe_feed_scratch_;
    int afe_feed_chunk_ = 0;
    int afe_fetch_chunk_ = 0;
    std::atomic<uint32_t> afe_processed_samples_{0};
    std::atomic<uint32_t> afe_fallback_samples_{0};
#endif
};
