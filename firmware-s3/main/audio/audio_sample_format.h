#pragma once
#include <cstddef>
#include <cstdint>
#include <climits>
#include <algorithm>

namespace audio_pcm {
constexpr unsigned kI2sBytesPerSample = sizeof(int32_t); // Mid: mono, 32-bit left slot.
inline uint32_t VolumeFactor(int percent) {
    const double ratio = double(percent) / 100.0;
    return uint32_t(ratio * ratio * 65536.0);
}
inline void PackMono(const int16_t* source, size_t count, uint32_t factor, int32_t* output) {
    for (size_t i = 0; i < count; ++i) {
        const int64_t sample = int64_t(source[i]) * factor;
        output[i] = sample > INT32_MAX ? INT32_MAX : sample < INT32_MIN ? INT32_MIN : int32_t(sample);
    }
}

// 2:3 Continuous Linear Resampler with Uniform Sampling Intervals
// Converts 16kHz mono PCM16 to 24kHz mono 32-bit I2S output with volume scaling.
// Ratio 16k:24k = 2:3. Every 2 input samples map to exactly 3 output samples:
//   y_0 = x_0
//   y_1 = (1/3)*x_0 + (2/3)*x_1
//   y_2 = (2/3)*x_1 + (1/3)*x_2
// Uniform output time interval: dt = 2/3 of input sample period.
// Maintains cross-chunk phase, history and pending outputs invariant of chunk slicing.
class Resampler16kTo24k {
public:
    int16_t last_sample_ = 0;
    bool has_history_ = false;
    uint8_t phase_ = 0; // 0: even sample next, 1: odd sample next

    void Reset() {
        last_sample_ = 0;
        has_history_ = false;
        phase_ = 0;
    }

    // C++ integer division truncates toward zero. Round both polarities
    // to the nearest sample before applying the volume factor.
    static int64_t RoundThird(int64_t sum) {
        return (sum + (sum < 0 ? -1 : 1)) / 3;
    }

    size_t Process(const int16_t* source, size_t count_16k, uint32_t factor, int32_t* output, bool flush = false) {
        if (!output) return 0;
        size_t out_idx = 0;

        auto scale = [factor](int64_t s) -> int32_t {
            int64_t scaled = s * factor;
            return scaled > INT32_MAX ? INT32_MAX : scaled < INT32_MIN ? INT32_MIN : int32_t(scaled);
        };

        if (source && count_16k > 0) {
            for (size_t i = 0; i < count_16k; ++i) {
                int64_t curr = source[i];
                if (!has_history_) {
                    // First sample of stream: y_0 = x_0
                    output[out_idx++] = scale(curr);
                    last_sample_ = source[i];
                    has_history_ = true;
                    phase_ = 0;
                } else if (phase_ == 0) {
                    // Previous was even (x_{2k}), current is odd (x_{2k+1}):
                    int64_t y1 = RoundThird(last_sample_ + 2 * curr);
                    output[out_idx++] = scale(y1);
                    last_sample_ = source[i];
                    phase_ = 1;
                } else {
                    // Previous was odd (x_{2k+1}), current is even (x_{2k+2}):
                    int64_t y2 = RoundThird(2 * last_sample_ + curr);
                    int64_t y3 = curr;
                    output[out_idx++] = scale(y2);
                    output[out_idx++] = scale(y3);
                    last_sample_ = source[i];
                    phase_ = 0;
                }
            }
        }

        if (flush && has_history_) {
            if (phase_ == 1) {
                // End of stream at odd sample x_{2k+1}: extrapolate end sample as last_sample_
                output[out_idx++] = scale(last_sample_);
            }
            Reset();
        }

        return out_idx;
    }

    size_t Flush(uint32_t factor, int32_t* output) {
        return Process(nullptr, 0, factor, output, true);
    }
};

// Stateful continuous 16kHz -> 24kHz PCM playback pipeline with stream generation tracking.
// Preserves resampler state across arbitrarily-sized ringbuffer chunks within the same stream,
// and resets cleanly on stream boundary, preemption, abort, or I2S write error.
class PcmPlaybackPipeline {
public:
    static constexpr size_t kChunkFramesIn = 160; // 160 @ 16kHz -> <=241 @ 24kHz

    void Reset() {
        resampler_.Reset();
        active_generation_ = 0;
        has_active_stream_ = false;
    }

    bool HasBufferedHistory() const {
        return has_active_stream_ && resampler_.has_history_;
    }

    uint32_t ActiveGeneration() const {
        return active_generation_;
    }

    template <typename EmitFn>
    bool ProcessChunk(const int16_t* mono_samples,
                      size_t count,
                      uint32_t volume_factor,
                      uint32_t stream_generation,
                      int32_t* scratch_24k,
                      EmitFn&& emit_fn,
                      bool is_final = false) {
        if (!mono_samples || count == 0 || !scratch_24k || stream_generation == 0) {
            return false;
        }
        if (!has_active_stream_ || active_generation_ != stream_generation) {
            resampler_.Reset();
            active_generation_ = stream_generation;
            has_active_stream_ = true;
        }

        size_t written_total = 0;
        while (written_total < count) {
            size_t frames_in = std::min(kChunkFramesIn, count - written_total);
            bool flush_now = is_final && (written_total + frames_in >= count);
            size_t frames_out = resampler_.Process(
                mono_samples + written_total, frames_in, volume_factor, scratch_24k, flush_now);
            if (frames_out > 0 && !emit_fn(scratch_24k, frames_out)) {
                Reset();
                return false;
            }
            written_total += frames_in;
        }
        if (is_final) {
            has_active_stream_ = false;
        }
        return true;
    }

    template <typename EmitFn>
    bool FlushStream(uint32_t volume_factor,
                     uint32_t stream_generation,
                     int32_t* scratch_24k,
                     EmitFn&& emit_fn) {
        if (!has_active_stream_ || active_generation_ != stream_generation || !scratch_24k) {
            Reset();
            return true;
        }
        size_t tail_frames = resampler_.Flush(volume_factor, scratch_24k);
        bool ok = true;
        if (tail_frames > 0) {
            ok = emit_fn(scratch_24k, tail_frames);
        }
        Reset();
        return ok;
    }

private:
    Resampler16kTo24k resampler_;
    uint32_t active_generation_ = 0;
    bool has_active_stream_ = false;
};

inline Resampler16kTo24k& GlobalResampler16kTo24k() {
    static Resampler16kTo24k s_resampler;
    return s_resampler;
}

inline size_t PackMono16kTo24k(const int16_t* source, size_t count_16k, uint32_t factor, int32_t* output, bool flush = false) {
    return GlobalResampler16kTo24k().Process(source, count_16k, factor, output, flush);
}

inline void ResetResampler16kTo24k() {
    GlobalResampler16kTo24k().Reset();
}
}
