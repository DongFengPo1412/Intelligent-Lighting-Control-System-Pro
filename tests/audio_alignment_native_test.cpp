#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#endif
#include "audio_preferences.h"
#include "audio_sample_format.h"
#include "game_audio_stream.h"
#include "pcm_frame_writer.h"
#include "wifi_audio_power.h"
#include "pcm_tx_queue.h"
#include "afe_sample_stream.h"
#include "../firmware-s3/main/display/board_led_profile.h"
#include "../firmware-s3/main/protocol/command_auth.h"
#include "../firmware-s3/main/protocol/jetson_uart.h"
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <optional>
#include <vector>
#include <memory>
#include <string>

static void TestMidLedProfile() {
    static_assert(mid_led::kDefault == 4 && mid_led::kLow == 2 && mid_led::kHigh == 16,
                  "Keep Mid raw RGB levels");
    assert(mid_led::BlinkOn(99999,100) && !mid_led::BlinkOn(100000,100));
    assert(!mid_led::BlinkOn(199999,100) && mid_led::BlinkOn(200000,100));
    assert(mid_led::BlinkOn(499999,500) && !mid_led::BlinkOn(500000,500));
    assert(!mid_led::BlinkOn(999999,500) && mid_led::BlinkOn(1000000,500));
    std::puts("PASS: Mid LED RGB levels and 100/500ms monotonic blink boundaries (host; no hardware)");
}
static std::vector<uint8_t> Wire(uint8_t kind,const std::vector<uint8_t>& data) {
    std::vector<uint8_t> result={'K','A','P','1',kind,
        static_cast<uint8_t>(data.size()>>8),static_cast<uint8_t>(data.size())};
    result.insert(result.end(),data.begin(),data.end());return result;
}
static void TestPcmTxQueue() {
    using namespace pcm_transport;
    auto storage=std::make_unique<PcmTxQueue>();auto& q=*storage;
    std::vector<uint8_t> mic(480,17),marker={1,2,3,4},last={5,6};
    auto expected=Wire(2,mic);
    for(const auto& frame:{Wire(5,marker),Wire(2,last)})expected.insert(expected.end(),frame.begin(),frame.end());
    for(size_t cut=0;cut<expected.size();++cut) {
        assert(q.Enqueue(2,mic.data(),mic.size(),100));
        assert(q.Enqueue(5,marker.data(),marker.size(),100));
        assert(q.Enqueue(2,last.data(),last.size(),100));
        std::vector<uint8_t> wire;
        const auto first=q.Flush(101,[&](const uint8_t* p,size_t n){
            const size_t accepted=std::min(n,cut-wire.size());
            wire.insert(wire.end(),p,p+accepted);
            return TxWrite{accepted,accepted?TxState::Progress:TxState::Blocked};
        });
        assert(first==FlushResult::Pending && wire.size()==cut);
        assert(q.Flush(102,[&](const uint8_t* p,size_t n){
            wire.insert(wire.end(),p,p+n);return TxWrite{n,TxState::Progress};
        })==FlushResult::Idle);
        assert(wire==expected && q.DroppedSamples()==0);
    }
    const uint32_t before=q.DroppedSamples();
    for(size_t i=0;i<PcmTxQueue::kSlots-2;++i)assert(q.Enqueue(2,last.data(),2,200));
    assert(!q.Enqueue(2,last.data(),2,200));
    assert(q.DroppedSamples()==before+1);
    assert(q.Enqueue(5,marker.data(),4,200) && q.Enqueue(5,last.data(),2,200));
    assert(!q.Enqueue(5,last.data(),2,200));
    unsigned calls=0;
    while(q.Queued())q.Flush(201,[&](const uint8_t*,size_t n){++calls;return TxWrite{n,TxState::Progress};});
    assert(calls==PcmTxQueue::kSlots);

    auto blocked=[](const uint8_t*,size_t){return TxWrite{0,TxState::Blocked};};
    assert(q.Enqueue(2,last.data(),2,300));
    assert(q.Flush(300,blocked)==FlushResult::Pending);
    assert(q.Flush(1799,blocked)==FlushResult::Pending);
    assert(q.Flush(1801,[](const uint8_t*,size_t)->TxWrite{
        assert(false && "Expired data must not reach socket");return {0,TxState::Fault};
    })==FlushResult::Expired);
    q.Clear();
    assert(q.Enqueue(2,last.data(),2,UINT32_MAX-100));
    assert(q.Flush(50,blocked)==FlushResult::Pending); // Wrapped monotonic clock.
    assert(q.Flush(1501,blocked)==FlushResult::Expired);q.Clear();

    assert(!q.Enqueue(2,nullptr,2,0) && !q.Enqueue(2,last.data(),1,0));
    assert(!q.Enqueue(2,last.data(),2049,0) && !q.Enqueue(1,last.data(),2,0));
    assert(!q.Enqueue(5,last.data(),0,0) && q.Queued()==0);
    std::vector<uint8_t> maximum(2048,0xa7),wire;
    assert(q.Enqueue(2,maximum.data(),maximum.size(),0));
    calls=0;
    assert(q.Flush(1,[&](const uint8_t* p,size_t){
        wire.push_back(*p);++calls;return TxWrite{1,TxState::Progress};
    })==FlushResult::Pending && calls==8); // Bounded work per poll.
    q.Clear(); // Disconnected peer must not leak its partial frame to the next.
    wire.clear();assert(q.Enqueue(5,marker.data(),marker.size(),10));
    assert(q.Flush(11,[&](const uint8_t* p,size_t n){
        wire.insert(wire.end(),p,p+n);return TxWrite{n,TxState::Progress};
    })==FlushResult::Idle && wire==Wire(5,marker));

    assert(q.Enqueue(2,maximum.data(),maximum.size(),20));wire.clear();
    assert(q.Flush(21,[&](const uint8_t* p,size_t n){
        wire.insert(wire.end(),p,p+n);return TxWrite{n,TxState::Progress};
    })==FlushResult::Idle && wire==Wire(2,maximum));
    assert(q.Enqueue(5,marker.data(),4,30));
    assert(q.Flush(31,[](const uint8_t*,size_t){return TxWrite{0,TxState::Fault};})==FlushResult::Fault);
    q.Clear();assert(q.Enqueue(5,marker.data(),4,40));
    assert(q.Flush(41,[](const uint8_t*,size_t n){return TxWrite{n+1,TxState::Progress};})==FlushResult::Fault);
    q.Clear();assert(q.Enqueue(5,marker.data(),4,50));
    assert(q.Flush(51,[](const uint8_t*,size_t){return TxWrite{1,TxState::Blocked};})==FlushResult::Fault);
    q.Clear();
    std::printf("PASS: PCM queue %u partial/backpressure positions, control reserve, expiry, reset and bounded work; storage=%u bytes (host)\n",
        static_cast<unsigned>(expected.size()),static_cast<unsigned>(sizeof(PcmTxQueue)));
}

namespace {
wifi_ps_type_t wifi_policy=WIFI_PS_MIN_MODEM;
int wifi_get_error=ESP_OK,wifi_set_error=ESP_OK;
unsigned wifi_gets=0;
std::vector<wifi_ps_type_t> wifi_sets;
}
esp_err_t esp_wifi_get_ps(wifi_ps_type_t* policy) {
    ++wifi_gets;
    if(wifi_get_error!=ESP_OK)return wifi_get_error;
    *policy=wifi_policy;return ESP_OK;
}
esp_err_t esp_wifi_set_ps(wifi_ps_type_t policy) {
    wifi_sets.push_back(policy);
    if(wifi_set_error!=ESP_OK)return wifi_set_error;
    wifi_policy=policy;return ESP_OK;
}
static void TestWifiAudioPower() {
    for(auto initial:{WIFI_PS_MIN_MODEM,WIFI_PS_MAX_MODEM,WIFI_PS_NONE}) {
        wifi_policy=initial;wifi_sets.clear();wifi_gets=0;
        {
            pcm_transport::WifiAudioPowerSession session;
            assert(session.Activate()==ESP_OK && wifi_policy==WIFI_PS_NONE);
            assert(session.Activate()==ESP_OK && wifi_gets==1);
        }
        assert(wifi_policy==initial);
        if(initial==WIFI_PS_NONE)assert(wifi_sets.empty());
        else assert((wifi_sets==std::vector<wifi_ps_type_t>{WIFI_PS_NONE,initial}));
    }
    // A failed get/set must not pretend activation or restore an unknown mode.
    wifi_policy=WIFI_PS_MIN_MODEM;wifi_sets.clear();wifi_get_error=ESP_FAIL;
    {pcm_transport::WifiAudioPowerSession session;assert(session.Activate()==ESP_FAIL);}
    assert(wifi_sets.empty() && wifi_policy==WIFI_PS_MIN_MODEM);
    wifi_get_error=ESP_OK;wifi_set_error=ESP_FAIL;
    {pcm_transport::WifiAudioPowerSession session;assert(session.Activate()==ESP_FAIL);}
    assert(wifi_sets.size()==1 && wifi_policy==WIFI_PS_MIN_MODEM);
    wifi_set_error=ESP_OK;wifi_sets.clear();
    // Early return, e.g. failed authenticated hello, still restores policy.
    auto failed_hello=[] {
        pcm_transport::WifiAudioPowerSession session;
        assert(session.Activate()==ESP_OK);return false;
    };
    assert(!failed_hello() && wifi_policy==WIFI_PS_MIN_MODEM && wifi_sets.size()==2);
    wifi_sets.clear();
    {
        pcm_transport::WifiAudioPowerSession session;
        assert(session.Activate()==ESP_OK);
        wifi_set_error=ESP_FAIL;
    }
    assert(wifi_policy==WIFI_PS_NONE && wifi_sets.size()==2); // No retry/panic on restore failure.
    wifi_set_error=ESP_OK;wifi_policy=WIFI_PS_MIN_MODEM;
    std::puts("PASS: production audio Wi-Fi policy activation, failure and scope-exit restore (host stubs)");
}

static void TestPcmFraming() {
    std::vector<uint8_t> pcm(480);
    for (size_t i=0;i<pcm.size();++i) pcm[i]=static_cast<uint8_t>(i);
    std::vector<uint8_t> expected={'K','A','P','1',2,1,224};
    expected.insert(expected.end(),pcm.begin(),pcm.end());
    // Every possible header/payload failure position must invalidate the
    // stream once; continuing at the next header would corrupt its boundary.
    for (size_t stop=0;stop<expected.size();++stop) {
        std::vector<uint8_t> wire;
        unsigned disconnected=0;
        const bool ok=pcm_transport::WriteFrame(2,pcm.data(),pcm.size(),
            [&](const uint8_t* p,size_t n)->int {
                const size_t accepted=std::min(std::min(n,size_t{3}),stop-wire.size());
                wire.insert(wire.end(),p,p+accepted);
                return accepted?static_cast<int>(accepted):-1;
            },[&]{++disconnected;});
        assert(!ok && disconnected==1 && wire.size()==stop);
        assert(std::equal(wire.begin(),wire.end(),expected.begin()));
    }
    for (size_t chunk=1;chunk<=13;++chunk) {
        std::vector<uint8_t> wire;
        assert(pcm_transport::WriteFrame(2,pcm.data(),pcm.size(),
            [&](const uint8_t* p,size_t n)->int {
                const size_t accepted=std::min(n,chunk);
                wire.insert(wire.end(),p,p+accepted);
                return static_cast<int>(accepted);
            },[]{assert(false && "Fragmented successful writes must not disconnect");}));
        assert(wire==expected);
    }
    unsigned writes=0,disconnected=0;
    auto writer=[&](const uint8_t*,size_t)->int {++writes;return 0;};
    auto disconnect=[&]{++disconnected;};
    assert(!pcm_transport::WriteFrame(2,pcm.data(),0,writer,disconnect));
    assert(!pcm_transport::WriteFrame(2,pcm.data(),2049,writer,disconnect));
    assert(!pcm_transport::WriteFrame(2,nullptr,480,writer,disconnect));
    assert(writes==0 && disconnected==0);
    assert(!pcm_transport::WriteFrame(2,pcm.data(),480,writer,disconnect));
    assert(writes==1 && disconnected==1); // Busy/zero write cannot spin.
    std::puts("PASS: TCP PCM fragmented writes and 487 injected failure positions (host; no hardware)");
}

namespace {
std::optional<int32_t> stored, pending;
int open_error=ESP_OK, set_error=ESP_OK, commit_error=ESP_OK;
unsigned opens=0, closes=0, commits=0;
}
int nvs_open(const char* name,int mode,nvs_handle_t* handle) {
    assert(std::strcmp(name,"audio")==0);
    assert(mode==NVS_READONLY || mode==NVS_READWRITE);
    ++opens; if(open_error!=ESP_OK)return open_error; *handle=1;return ESP_OK;
}
int nvs_get_i32(nvs_handle_t handle,const char* key,int32_t* value) {
    assert(handle==1 && std::strcmp(key,"output_volume")==0);
    if(!stored)return ESP_ERR_NVS_NOT_FOUND;
    *value=*stored;return ESP_OK;
}
int nvs_set_i32(nvs_handle_t handle,const char* key,int32_t value) {
    assert(handle==1 && std::strcmp(key,"output_volume")==0);
    if(set_error!=ESP_OK)return set_error;
    pending=value;return ESP_OK;
}
int nvs_commit(nvs_handle_t handle) {
    assert(handle==1);++commits;
    if(commit_error!=ESP_OK)return commit_error;
    stored=pending;return ESP_OK;
}
void nvs_close(nvs_handle_t handle) { assert(handle==1);++closes;pending.reset(); }

int main() {
    TestMidLedProfile();
    TestPcmTxQueue();
    TestWifiAudioPower();
    TestPcmFraming();
    using namespace audio_preferences;
    const auto empty=Load(); assert(empty.value==70 && !empty.saved);
    assert(Save(60)==ESP_OK); assert(Load().value==60 && Load().saved);
    assert(Save(0)==ESP_OK); assert(Load().value==0 && Load().saved);
    const unsigned read_commits=commits;
    stored=200; const auto corrupt=Load();assert(corrupt.value==70 && !corrupt.saved);
    assert(commits==read_commits); // Reading bad values never erases/rewrites NVS.
    stored=40;set_error=ESP_FAIL;assert(Save(80)==ESP_FAIL && *stored==40);
    set_error=ESP_OK;commit_error=ESP_FAIL;assert(Save(80)==ESP_FAIL && *stored==40);
    commit_error=ESP_OK;open_error=ESP_FAIL;const unsigned close_before=closes;
    assert(Save(80)==ESP_FAIL && closes==close_before);
    assert(Load().value==70 && !Load().saved);
    open_error=ESP_OK;const unsigned open_before=opens;
    assert(Save(-1)==ESP_FAIL && Save(101)==ESP_FAIL && opens==open_before);
    assert(Save(80)==ESP_OK && Load().value==80);

    using namespace audio_pcm;
    assert(VolumeFactor(0)==0 && VolumeFactor(70)==32112 && VolumeFactor(100)==65536);
    int16_t input[]={INT16_MIN,-1,0,1,INT16_MAX};
    int32_t output[]={123,0,0,0,0,0,456};
    PackMono(input,5,VolumeFactor(100),output+1);
    assert(output[0]==123 && output[6]==456);
    assert(output[1]==INT32_MIN && output[2]==-65536 && output[3]==0);
    assert(output[4]==65536 && output[5]==2147418112);
    PackMono(input,5,0,output+1);for(unsigned i=1;i<6;++i)assert(output[i]==0);
    PackMono(input,5,70000,output+1);assert(output[1]==INT32_MIN && output[5]==INT32_MAX);
    using namespace arcade;
    assert(GameWriteFromBytes(160,640,AudioWriteState::Ready,kI2sBytesPerSample).samples==160);
    assert(GameWriteFromBytes(160,320,AudioWriteState::Busy,kI2sBytesPerSample).samples==80);
    assert(GameWriteFromBytes(160,641,AudioWriteState::Ready,kI2sBytesPerSample).state==AudioWriteState::Fault);
    assert(GameWriteFromBytes(160,644,AudioWriteState::Ready,kI2sBytesPerSample).state==AudioWriteState::Fault);
    assert(GameWriteFromBytes(160,640,AudioWriteState::Busy).samples==80); // Old stereo contract remains explicit.
    // Replay a real sound through DMA-busy/partial mono writes. Each accepted
    // sample must appear exactly once in the original synthesized waveform.
    SoundBus bus;
    assert(bus.Emit(Sound::Win,35));
    SoundEvent expected{Sound::Win,35,0,bus.Generation(),0};
    GameAudioStream stream(bus);
    std::vector<int32_t> accepted;
    unsigned calls=0;
    for(unsigned now=0;now<250;++now) {
        stream.Poll(now,[&](const int16_t* pcm,unsigned count) {
            if(++calls<=2)return AudioWriteResult{0,AudioWriteState::Busy};
            const unsigned n=std::min(80u,count);
            int32_t packed[80];PackMono(pcm,n,VolumeFactor(70),packed);
            accepted.insert(accepted.end(),packed,packed+n);
            return GameWriteFromBytes(count,n*kI2sBytesPerSample,
                n<count?AudioWriteState::Busy:AudioWriteState::Ready,kI2sBytesPerSample);
        });
    }
    assert(bus.played==1 && bus.busy>0 && bus.short_writes>0 && bus.faults==0);
    assert(accepted.size()==ToneFor(expected).duration_ms*16);
    for(unsigned i=0;i<accepted.size();++i)
        assert(accepted[i]==int64_t(SoundSample(expected,i,bus.Volume()))*VolumeFactor(70));
    std::puts("PASS: production mono packing, partial-write accounting and NVS volume contracts (host stubs; no hardware)");

    // Test 24kHz Resampler Chunk Slicing Invariance
    {
        int16_t input[4] = { 1000, 2000, 3000, 4000 };
        uint32_t factor = VolumeFactor(100);

        Resampler16kTo24k r1;
        int32_t out1[16] = {};
        size_t n1 = r1.Process(input, 4, factor, out1, true);

        Resampler16kTo24k r2;
        int32_t out2[16] = {};
        size_t n2_a = r2.Process(input, 2, factor, out2, false);
        size_t n2_b = r2.Process(input + 2, 2, factor, out2 + n2_a, true);
        size_t n2 = n2_a + n2_b;

        Resampler16kTo24k r3;
        int32_t out3[16] = {};
        size_t n3 = 0;
        for (int i = 0; i < 4; ++i) {
            n3 += r3.Process(input + i, 1, factor, out3 + n3, i == 3);
        }

        assert(n1 == 6);
        assert(n2 == 6);
        assert(n3 == 6);
        for (size_t i = 0; i < 6; ++i) {
            assert(out1[i] == out2[i]);
            assert(out1[i] == out3[i]);
        }
        std::puts("PASS: 24kHz resampler chunk slicing invariance (1, 2, 4 chunk splits identical)");
    }

    // Constant signals must survive either interpolation phase. Signed
    // transitions must round identically on both sides of zero.
    {
        int32_t out[96] = {}, opposite[96] = {};
        int16_t input[64] = {};
        Resampler16kTo24k resampler;
        for (int sample : {-32768, -1000, -1, 0, 1, 1000, 32767}) {
            for (auto& x : input) x = static_cast<int16_t>(sample);
            assert(resampler.Process(input, 64, 1, out, true) == 96);
            for (auto x : out) assert(x == sample);
        }
        for (int i = 0; i < 64; ++i) input[i] = static_cast<int16_t>(i - 32);
        assert(resampler.Process(input, 64, 1, out, true) == 96);
        for (auto& x : input) x = -x;
        assert(resampler.Process(input, 64, 1, opposite, true) == 96);
        for (int i = 0; i < 96; ++i) assert(out[i] == -opposite[i]);
        assert(out[47] == -1 && out[48] == 0 && out[49] == 1);
        std::puts("PASS: signed PCM interpolation, constant signals and zero crossings");
    }

    // Test F06: Production PcmPlaybackPipeline continuous 3.5kHz stream across 480-sample chunks,
    // random chunking, odd incomplete tail, explicit reset between streams, and cancel/preemption recovery.
    {
        constexpr size_t kSineSamples = 4800; // 10 x 480 ringbuffer chunks -> 7200 @ 24kHz
        std::vector<int16_t> sine_pcm(kSineSamples);
        for (size_t i = 0; i < kSineSamples; ++i) {
            sine_pcm[i] = static_cast<int16_t>(std::lround(12000.0 * std::sin(6.28318530718 * 3500.0 * i / 16000.0)));
        }
        const uint32_t factor = VolumeFactor(70);

        auto run_pipeline = [&](const std::vector<int16_t>& src, const std::vector<size_t>& chunk_sizes) {
            PcmPlaybackPipeline pipeline;
            int32_t scratch[480] = {};
            std::vector<int32_t> recorded;
            size_t offset = 0, ci = 0;
            while (offset < src.size()) {
                size_t take = std::min(chunk_sizes[ci % chunk_sizes.size()], src.size() - offset);
                ++ci;
                bool ok = pipeline.ProcessChunk(src.data() + offset, take, factor, 1, scratch,
                    [&](const int32_t* frames, size_t n) {
                        recorded.insert(recorded.end(), frames, frames + n);
                        return true;
                    }, false);
                assert(ok);
                offset += take;
            }
            bool flushed = pipeline.FlushStream(factor, 1, scratch, [&](const int32_t* frames, size_t n) {
                recorded.insert(recorded.end(), frames, frames + n);
                return true;
            });
            assert(flushed);
            assert(!pipeline.HasBufferedHistory());
            return recorded;
        };

        // 1. Single continuous run
        auto ref_out = run_pipeline(sine_pcm, {kSineSamples});
        assert(ref_out.size() == 7200);

        // 2. Chunked per 480 samples (matching AudioPlayTaskLoop xRingbufferReceiveUpTo 960 bytes)
        auto out_480 = run_pipeline(sine_pcm, {480});
        assert(out_480 == ref_out);

        // 3. Random uneven chunks with incomplete trailing tail
        auto out_rand = run_pipeline(sine_pcm, {1, 7, 13, 159, 480, 512, 33, 97, 240});
        assert(out_rand == ref_out);

        // 4. Incomplete final block (< block size), both odd (4837 -> 7255) and even (4838 -> 7257)
        std::vector<int16_t> odd_sine(sine_pcm.begin(), sine_pcm.begin() + 4800);
        odd_sine.resize(4837, 1234);
        auto odd_ref = run_pipeline(odd_sine, {odd_sine.size()});
        auto odd_chunked = run_pipeline(odd_sine, {480});
        assert(odd_chunked == odd_ref);
        assert(odd_ref.size() == 7255);
        odd_sine.push_back(2345); // 4838 samples: exercises odd-phase Flush() at stream end
        auto even_tail_ref = run_pipeline(odd_sine, {odd_sine.size()});
        auto even_tail_chunked = run_pipeline(odd_sine, {480});
        assert(even_tail_chunked == even_tail_ref);
        assert(even_tail_ref.size() == 7257);

        // 5. Distinct playback streams with generation increment MUST NOT leak state across streams
        PcmPlaybackPipeline session_pipe;
        int32_t scratch[480] = {};
        std::vector<int32_t> stream1_out, stream2_out;
        int16_t high_dc[3] = {20000, 20000, 20000};
        // Leave odd history on gen=1 without flushing (simulate abrupt cancellation / preemption)
        assert(session_pipe.ProcessChunk(high_dc, 2, factor, 1, scratch,
            [&](const int32_t* f, size_t n) { stream1_out.insert(stream1_out.end(), f, f + n); return true; }, false));
        assert(session_pipe.HasBufferedHistory());

        // Preemption / new playback stream starts with gen=2: must NOT interpolate with high_dc!
        int16_t fresh_zeros[4] = {0, 0, 0, 0};
        assert(session_pipe.ProcessChunk(fresh_zeros, 4, factor, 2, scratch,
            [&](const int32_t* f, size_t n) { stream2_out.insert(stream2_out.end(), f, f + n); return true; }, true));
        assert(stream2_out.size() == 6);
        for (int32_t v : stream2_out) assert(v == 0);

        // 6. Mid-chunk I2S write fault resets pipeline cleanly so next replay starts uncorrupted
        std::vector<int32_t> replay_out;
        bool fail_ok = session_pipe.ProcessChunk(high_dc, 3, factor, 3, scratch,
            [&](const int32_t*, size_t) { return false; }, false);
        assert(!fail_ok);
        assert(!session_pipe.HasBufferedHistory());
        assert(session_pipe.ProcessChunk(fresh_zeros, 4, factor, 4, scratch,
            [&](const int32_t* f, size_t n) { replay_out.insert(replay_out.end(), f, f + n); return true; }, true));
        for (int32_t v : replay_out) assert(v == 0);

        // A failed final frame is observable exactly once. Preemption discards
        // the old generation without emitting a tail or reporting a write fault.
        for (uint32_t generation : {5u, 6u}) {
            size_t frames = 0, tail = 0;
            assert(session_pipe.ProcessChunk(sine_pcm.data(), 64, factor, 5, scratch,
                [&](const int32_t*, size_t n) { frames += n; return true; }));
            assert(frames == 95);
            auto fail_tail = [&](const int32_t*, size_t n) { tail += n; return false; };
            bool flushed = session_pipe.FlushStream(factor, generation, scratch, fail_tail);
            assert(flushed == (generation != 5));
            assert(!session_pipe.HasBufferedHistory());
            assert(session_pipe.FlushStream(factor, generation, scratch, fail_tail));
            assert(tail == (generation == 5 ? 1u : 0u));
        }
        std::puts("PASS: F06 PcmPlaybackPipeline continuous/480/random/odd-tail invariance, stream reset & error recovery (host)");
    }

    // Test Microphone Shift: 16-bit shift vs 12-bit shift with clipping regression
    {
        // Simulate 24-bit raw I2S sample in 32-bit slot (e.g. amplitude 0x10000000)
        int32_t raw_loud = 0x10000000; // High amplitude in MSB
        int32_t raw_normal = 0x00500000; // Normal amplitude

        // 16-bit shift: raw >> 16
        int32_t s16_loud = raw_loud >> 16;
        int16_t out16_loud = (s16_loud > INT16_MAX) ? INT16_MAX : (s16_loud < INT16_MIN) ? INT16_MIN : int16_t(s16_loud);
        assert(out16_loud == 0x1000); // 4096, clean, no saturation!

        // 12-bit shift: raw >> 12 (+24dB)
        int32_t s12_loud = raw_loud >> 12; // 0x10000 = 65536 > 32767
        int16_t out12_loud = (s12_loud > INT16_MAX) ? INT16_MAX : (s12_loud < INT16_MIN) ? INT16_MIN : int16_t(s12_loud);
        assert(out12_loud == INT16_MAX); // Saturated clipping confirmed on 12-bit shift!

        int32_t s12_normal = raw_normal >> 12;
        int16_t out12_normal = (s12_normal > INT16_MAX) ? INT16_MAX : (s12_normal < INT16_MIN) ? INT16_MIN : int16_t(s12_normal);
        assert(out12_normal == 0x500); // Normal gain
        std::puts("PASS: mic 16-bit vs 12-bit shift & saturation clipping regression");
    }

    // Test Production Network Audio Protocol Parser, Ticket Lifecycle & Boundary Security
    {
        using namespace pcm_transport;
        auto make_header = [](uint8_t kind, size_t bytes) {
            std::vector<uint8_t> h = { 'K', 'A', 'P', '1', kind, static_cast<uint8_t>(bytes >> 8), static_cast<uint8_t>(bytes & 0xFF) };
            return h;
        };

        size_t out_bytes = 0;

        // Standard chunk (512 samples = 1024 bytes) -> OkAudio
        auto h1024 = make_header(1, 1024);
        assert(ValidateFrameHeader(h1024.data(), out_bytes) == ParseFrameStatus::OkAudio && out_bytes == 1024);

        // Max allowable chunk (1024 samples = 2048 bytes) -> OkAudio
        auto h2048 = make_header(1, 2048);
        assert(ValidateFrameHeader(h2048.data(), out_bytes) == ParseFrameStatus::OkAudio && out_bytes == 2048);

        // Oversized chunk (1025 samples = 2050 bytes) -> RejectOversized
        auto h2050 = make_header(1, 2050);
        assert(ValidateFrameHeader(h2050.data(), out_bytes) == ParseFrameStatus::RejectOversized);

        // Huge chunk (4096 bytes) -> RejectOversized
        auto h4096 = make_header(1, 4096);
        assert(ValidateFrameHeader(h4096.data(), out_bytes) == ParseFrameStatus::RejectOversized);

        // Odd length PCM (1023 bytes) -> RejectOddLength
        auto h1023 = make_header(1, 1023);
        assert(ValidateFrameHeader(h1023.data(), out_bytes) == ParseFrameStatus::RejectOddLength);

        // 0-byte frame -> RejectZeroLength
        auto h0 = make_header(1, 0);
        assert(ValidateFrameHeader(h0.data(), out_bytes) == ParseFrameStatus::RejectZeroLength);

        // Corrupt magic header -> RejectHeader
        std::vector<uint8_t> bad_magic = { 'B', 'A', 'D', '!', 1, 4, 0 };
        assert(ValidateFrameHeader(bad_magic.data(), out_bytes) == ParseFrameStatus::RejectHeader);

        // Control echo (kind = 5) -> OkControlEcho
        auto h_echo = make_header(5, 64);
        assert(ValidateFrameHeader(h_echo.data(), out_bytes) == ParseFrameStatus::OkControlEcho && out_bytes == 64);

        // Production Handshake Parser Validation
        char extracted_token[65] = {0};
        std::string good_token = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
        std::string good_payload = std::string(kHelloPrefix) + "|" + good_token;
        auto h_hs = make_header(4, good_payload.size());
        assert(ValidateHandshakePayload(h_hs.data(), reinterpret_cast<const uint8_t*>(good_payload.data()), good_payload.size(), extracted_token));
        assert(std::strlen(extracted_token) == 64 && std::string(extracted_token) == good_token);

        // Dirty buffer with non-zero trailing bytes (reproducing 64 bytes read as 233 bytes)
        uint8_t dirty_buffer[256];
        std::memset(dirty_buffer, 0xFF, sizeof(dirty_buffer));
        std::memcpy(dirty_buffer, good_payload.data(), good_payload.size());
        char token_from_dirty[65] = {0};
        assert(ValidateHandshakePayload(h_hs.data(), dirty_buffer, good_payload.size(), token_from_dirty));
        // MUST be safely terminated with exactly 64 characters, NOT 233 bytes!
        assert(std::strlen(token_from_dirty) == 64);
        assert(token_from_dirty[64] == '\0');
        assert(std::string(token_from_dirty) == good_token);

        // Missing '|' separator
        std::string bad_payload_no_pipe = std::string(kHelloPrefix) + "X" + good_token;
        assert(!ValidateHandshakePayload(h_hs.data(), reinterpret_cast<const uint8_t*>(bad_payload_no_pipe.data()), bad_payload_no_pipe.size(), extracted_token));

        // Wrong prefix
        std::string bad_prefix_payload = "pcm16le/wrong/stereo/v1|" + good_token;
        auto h_bad_prefix = make_header(4, bad_prefix_payload.size());
        assert(!ValidateHandshakePayload(h_bad_prefix.data(), reinterpret_cast<const uint8_t*>(bad_prefix_payload.data()), bad_prefix_payload.size(), extracted_token));

        // Oversized handshake payload (>= 256 bytes)
        std::vector<uint8_t> huge_hs_payload(260, 'A');
        auto h_huge_hs = make_header(4, huge_hs_payload.size());
        assert(!ValidateHandshakePayload(h_huge_hs.data(), huge_hs_payload.data(), huge_hs_payload.size(), extracted_token));

        // Production AudioTicketGuard Lifecycle & Boundary Security
        AudioTicketGuard guard;
        struct in_addr ip_pc, ip_attacker;
        ip_pc.s_addr = 0x0A2BA8C0;       // 192.168.43.10
        ip_attacker.s_addr = 0x142BA8C0; // 192.168.43.20

        char out_ticket[65] = {0};
        auto dummy_rng = [](void* buf, size_t n) {
            std::memset(buf, 0xaa, n);
        };
        auto attacker_rng = [](void* buf, size_t n) {
            std::memset(buf, 0xbb, n);
        };

        // Authorized PC requests ticket
        assert(guard.CreateTicket(ip_pc, out_ticket, 1000, dummy_rng));
        std::string pc_ticket = out_ticket;
        assert(pc_ticket.size() == 64);

        // Attacker attempts to overwrite ticket while active -> REJECTED
        char attacker_ticket[65] = {0};
        assert(!guard.CreateTicket(ip_attacker, attacker_ticket, 5000, attacker_rng));

        // Same PC refreshes its ticket -> ACCEPTED
        char pc_ticket_new[65] = {0};
        auto new_rng = [](void* buf, size_t n) {
            std::memset(buf, 0xcc, n);
        };
        assert(guard.CreateTicket(ip_pc, pc_ticket_new, 6000, new_rng));
        std::string pc_ticket_str = pc_ticket_new;

        // Attacker attempts to redeem PC's ticket -> REJECTED (wrong IP)
        assert(!guard.CheckAndConsume(pc_ticket_str.c_str(), ip_attacker, 7000));

        // Wrong token from PC -> REJECTED
        assert(!guard.CheckAndConsume("dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd", ip_pc, 8000));

        // PC redeems valid ticket -> ACCEPTED
        assert(guard.CheckAndConsume(pc_ticket_str.c_str(), ip_pc, 9000));

        // Duplicate redemption (Replay attack) -> REJECTED (single use!)
        assert(!guard.CheckAndConsume(pc_ticket_str.c_str(), ip_pc, 9050));

        // Expired ticket (> 30000ms elapsed) -> REJECTED
        assert(guard.CreateTicket(ip_pc, out_ticket, 10000, dummy_rng));
        assert(!guard.CheckAndConsume(out_ticket, ip_pc, 40001));

        // Hotspot Command Authorization Whitelist logic
        auto is_cmd_permitted = [](bool is_sta_peer, bool token_ok, const char* cmd) -> bool {
            if (!is_sta_peer && !token_ok) return false;
            if (!token_ok) {
                if (!std::strcmp(cmd, "mic") ||
                    !std::strcmp(cmd, "audio_abort") ||
                    !std::strcmp(cmd, "request_audio_ticket") ||
                    !std::strcmp(cmd, "reboot") ||
                    !std::strcmp(cmd, "factory_reset") ||
                    !std::strcmp(cmd, "pair")) {
                    return false;
                }
            }
            return true;
        };

        // Production command_auth::IsPermittedUnauthenticated validation
        // Plain text ordinary commands: allowed
        assert(command_auth::IsPermittedUnauthenticated("mode 1", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("   mode 1", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("arcade 41", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("pet", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("kurisu", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("countdown 60", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("stop_countdown", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("   stop_countdown", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("stop_cd", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("b 25", nullptr) == true);
        assert(command_auth::IsPermittedUnauthenticated("f,beat,1,2", nullptr) == true);

        // Simulated JSON commands
        cJSON str_cmd = {}; str_cmd.type = cJSON_String;
        cJSON json_obj = {}; json_obj.type = cJSON_Object; json_obj.child = &str_cmd;
        char cmd_key[] = "cmd"; str_cmd.string = cmd_key;

        char val_countdown[] = "countdown"; str_cmd.valuestring = val_countdown;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"countdown\"}", &json_obj) == true);

        char val_stop_cd[] = "stop_countdown"; str_cmd.valuestring = val_stop_cd;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"stop_countdown\"}", &json_obj) == true);

        char val_kurisu[] = "kurisu"; str_cmd.valuestring = val_kurisu;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"kurisu\"}", &json_obj) == true);

        char val_pet[] = "pet"; str_cmd.valuestring = val_pet;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"pet\"}", &json_obj) == true);

        // Sensitive JSON commands -> rejected
        char val_mic[] = "mic"; str_cmd.valuestring = val_mic;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"mic\"}", &json_obj) == false);

        char val_abort[] = "audio_abort"; str_cmd.valuestring = val_abort;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"audio_abort\"}", &json_obj) == false);

        char val_ticket[] = "request_audio_ticket"; str_cmd.valuestring = val_ticket;
        assert(command_auth::IsPermittedUnauthenticated("{\"cmd\":\"request_audio_ticket\"}", &json_obj) == false);

        // Plain text sensitive commands: strictly rejected
        assert(command_auth::IsPermittedUnauthenticated("mic on", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("   mic on", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("mic off", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("   mic off", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("reboot", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("   reboot", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("pair", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("factory_reset", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("audio_abort", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("request_audio_ticket", nullptr) == false);
        assert(command_auth::IsPermittedUnauthenticated("unknown_cmd", nullptr) == false);

        std::puts("PASS: production audio protocol parser, ticket single-use lifecycle and UDP authorization guards");
    }

    // Test AFE Sample Stream: Cross-Chunk Buffering, Monotonic Ordering, Priming Duplicate Discard, Stop & Restart
    {
        audio_afe::AfeSampleStream stream;
        constexpr int kFeedChunk = 256;
        std::vector<int16_t> scratch;

        // 1. Cross-chunk accumulation: 4 small chunks of 64 samples = 256 samples
        int16_t val = 0;
        for (int i = 0; i < 3; ++i) {
            int16_t sub[64];
            for (int s = 0; s < 64; ++s) sub[s] = ++val;
            stream.PushInput(sub, 64);
            assert(!stream.CanFeed(kFeedChunk));
        }
        int16_t sub4[64];
        for (int s = 0; s < 64; ++s) sub4[s] = ++val;
        stream.PushInput(sub4, 64);
        assert(stream.CanFeed(kFeedChunk));
        const int16_t* fed = stream.FeedChunk(kFeedChunk, scratch);
        assert(fed != nullptr && scratch.size() == 256 && scratch.front() == 1 && scratch.back() == 256);
        assert(!stream.CanFeed(kFeedChunk));

        // 2. Cold-start bounded warmup fallback and steady-state filtered streaming
        stream.Reset();
        val = 0;
        int16_t filtered_all[768] = {0};
        size_t filtered_pos = 0;

        // Chunk 1 (1..256): AFE pipeline is priming, outputs 0 fetched samples
        // Silence placeholder maintains output cadence without leaking raw samples that would be duplicated later
        int16_t in1[256];
        for (int i = 0; i < 256; ++i) in1[i] = ++val;
        stream.PushInput(in1, 256);
        stream.FeedChunk(kFeedChunk, scratch);
        int16_t dest1[256];
        bool normal1 = stream.Emit(dest1, in1, 256);
        assert(!normal1); // Cold start warmup silence placeholder!
        assert(!stream.IsWarmedUp());
        assert(stream.WarmupBlocksEmitted() == 1);
        for (int i = 0; i < 256; ++i) assert(dest1[i] == 0); // Preserves cadence via silence placeholder
        assert(stream.DiscardPending() == 0); // No raw samples leaked, so discard_pending_ remains 0

        // Chunk 2 (257..512): AFE finishes Chunk 1, delivering 256 filtered samples (1..256)
        int16_t in2[256];
        for (int i = 0; i < 256; ++i) in2[i] = ++val;
        stream.PushInput(in2, 256);
        stream.FeedChunk(kFeedChunk, scratch);
        int16_t afe_filtered_1[256];
        for (int i = 0; i < 256; ++i) afe_filtered_1[i] = i + 1; // 1..256
        stream.PushFetched(afe_filtered_1, 256);
        assert(stream.DiscardPending() == 0);
        assert(stream.OutBufferSize() == 256);
        int16_t dest2[256];
        bool normal2 = stream.Emit(dest2, in2, 256);
        assert(normal2); // Steady-state filtered output engaged!
        assert(stream.IsWarmedUp());
        assert(stream.OutBufferSize() == 0);
        assert(dest2[0] == 1 && dest2[255] == 256);
        std::memcpy(filtered_all + filtered_pos, dest2, 256 * sizeof(int16_t));
        filtered_pos += 256;

        // Chunk 3 (513..768): AFE outputs Chunk 2 (257..512)
        int16_t in3[256];
        for (int i = 0; i < 256; ++i) in3[i] = ++val;
        stream.PushInput(in3, 256);
        stream.FeedChunk(kFeedChunk, scratch);
        int16_t afe_filtered_2[256];
        for (int i = 0; i < 256; ++i) afe_filtered_2[i] = 257 + i; // Filtered 257..512
        stream.PushFetched(afe_filtered_2, 256);
        assert(stream.OutBufferSize() == 256);
        int16_t dest3[256];
        bool normal3 = stream.Emit(dest3, in3, 256);
        assert(normal3); // Normal steady-state filtered path!
        assert(stream.OutBufferSize() == 0);
        assert(dest3[0] == 257 && dest3[255] == 512);
        std::memcpy(filtered_all + filtered_pos, dest3, 256 * sizeof(int16_t));
        filtered_pos += 256;

        // Chunk 4 (769..1024): AFE outputs Chunk 3 (513..768)
        int16_t in4[256];
        for (int i = 0; i < 256; ++i) in4[i] = ++val;
        stream.PushInput(in4, 256);
        stream.FeedChunk(kFeedChunk, scratch);
        int16_t afe_filtered_3[256];
        for (int i = 0; i < 256; ++i) afe_filtered_3[i] = 513 + i; // Filtered 513..768
        stream.PushFetched(afe_filtered_3, 256);
        int16_t dest4[256];
        bool normal4 = stream.Emit(dest4, in4, 256);
        assert(normal4);
        assert(dest4[0] == 513 && dest4[255] == 768);
        std::memcpy(filtered_all + filtered_pos, dest4, 256 * sizeof(int16_t));
        filtered_pos += 256;

        // Verify strictly monotonic ordering across all steady-state filtered samples!
        assert(filtered_pos == 768);
        for (size_t i = 1; i < 768; ++i) {
            assert(filtered_all[i] == filtered_all[i - 1] + 1);
        }

        // 3. Stop and Restart / In-Flight I2S Reads with Stream Generation Isolation
        // Simulate in-flight I2S data arriving right as audio stream is stopped and immediately restarted.
        // Stream generation ensures late-arriving samples from obsolete sessions cannot leak into the new session.
        uint32_t active_stream_generation = 1;
        bool mic_hardware_enabled = true;
        stream.Reset();

        // Worker thread starts I2S read in Session 1
        uint32_t read_session_id = active_stream_generation;
        int16_t inflight_stale_data[240];
        for (int i = 0; i < 240; ++i) inflight_stale_data[i] = static_cast<int16_t>(9000 + i);

        // Control thread stops mic and immediately restarts it (new session generation!)
        mic_hardware_enabled = false;
        active_stream_generation++; // gen 2 (stopped)
        stream.Reset();
        mic_hardware_enabled = true;
        active_stream_generation++; // gen 3 (restarted)

        // Worker thread completes I2S read from old Session 1 and attempts to feed stream
        size_t samples_accepted = 0;
        auto process_i2s_read = [&](uint32_t session_id, const int16_t* data, size_t count) -> int {
            if (!mic_hardware_enabled || session_id != active_stream_generation) {
                // Obsolete session read: safely discard!
                samples_accepted = 0;
                return -1; // ESP_ERR_INVALID_STATE
            }
            stream.PushInput(data, count);
            samples_accepted = count;
            return 0;
        };

        int err = process_i2s_read(read_session_id, inflight_stale_data, 240);
        assert(err == -1 && samples_accepted == 0);
        // Assert new session buffer is completely clean and untainted by stale data
        assert(stream.InBufferSize() == 0 && stream.OutBufferSize() == 0);

        // Fresh I2S read in new session (generation 3) succeeds cleanly
        int16_t fresh_session_data[256];
        for (int i = 0; i < 256; ++i) fresh_session_data[i] = static_cast<int16_t>(1000 + i);
        err = process_i2s_read(active_stream_generation, fresh_session_data, 256);
        assert(err == 0 && samples_accepted == 256);
        assert(stream.InBufferSize() == 256);
        assert(stream.CanFeed(kFeedChunk));
        stream.FeedChunk(kFeedChunk, scratch);
        stream.Emit(dest1, in1, 256);
        assert(!stream.IsWarmedUp()); // Still in warmup in new session, outputs silence placeholder
        for (int i = 0; i < 256; ++i) assert(dest1[i] == 0);

        // 4. Exact Reviewer Reproduction Case: Partial fetch & dropped sample test
        // S1: PushFetched(1, 2)
        // S2: Emit(dest, fallback=1,2,3,4, count=4) -> warmup silence or fallback
        // S3: PushFetched(3, 4, 5, 6, 7, 8)
        // S4: Emit(dest, fallback=5,6,7,8, count=4) -> filtered AFE output
        audio_afe::AfeSampleStream repro_stream;
        repro_stream.SetWarmupMode(audio_afe::AfeSampleStream::WarmupMode::RawPassthrough);
        int16_t fetched_part1[2] = {1, 2};
        repro_stream.PushFetched(fetched_part1, 2);
        int16_t fallback_raw1[4] = {1, 2, 3, 4};
        int16_t repro_out1[4] = {0};
        bool repro_ok1 = repro_stream.Emit(repro_out1, fallback_raw1, 4);
        assert(!repro_ok1); // Fallback used
        assert(repro_out1[0] == 1 && repro_out1[1] == 2 && repro_out1[2] == 3 && repro_out1[3] == 4);

        int16_t fetched_part2[6] = {3, 4, 5, 6, 7, 8};
        repro_stream.PushFetched(fetched_part2, 6);
        int16_t fallback_raw2[4] = {5, 6, 7, 8};
        int16_t repro_out2[4] = {0};
        bool repro_ok2 = repro_stream.Emit(repro_out2, fallback_raw2, 4);
        assert(repro_ok2); // Filtered AFE used!
        // MUST BE 5, 6, 7, 8, NOT 1, 2, 7, 8!
        assert(repro_out2[0] == 5 && repro_out2[1] == 6 && repro_out2[2] == 7 && repro_out2[3] == 8);

        // 5. Continuous 1-Block Fixed Delay Test (stably delayed by 1 block = 240 samples, NEVER catching up)
        // Under silence placeholder warm-up, AFE maintains the exact 240-sample cadence without duplicating samples!
        // Block 0 emits 240 samples of silence (cadence maintained, no source samples leaked).
        // Blocks 1..19 fetch strictly 240 samples from block b-1 and emit continuous steady-state filtered output (95% ratio).
        // Total output concatenated across all 20 blocks is verified:
        // - Block 0: 240 zeros.
        // - Blocks 1..19: 4560 samples (1..4560), strictly monotonic, 0 duplicates, 0 reversals!
        // - Block 19's raw samples (4561..4800) remain in pipeline (inherent 1-block delay).
        audio_afe::AfeSampleStream fixed_delay_stream;
        int true_count = 0;
        int false_count = 0;
        std::vector<int16_t> all_emitted_samples;

        for (int b = 0; b < 20; ++b) {
            int16_t raw_block[240];
            for (int i = 0; i < 240; ++i) raw_block[i] = static_cast<int16_t>(b * 240 + i + 1);

            fixed_delay_stream.PushInput(raw_block, 240);

            if (b >= 1) {
                // Strictly 1-block delay: fetches 240 samples from block (b - 1)
                int16_t afe_block[240];
                for (int i = 0; i < 240; ++i) afe_block[i] = static_cast<int16_t>((b - 1) * 240 + i + 1);
                fixed_delay_stream.PushFetched(afe_block, 240);
            }

            int16_t dest_block[240] = {0};
            bool ok = fixed_delay_stream.Emit(dest_block, raw_block, 240);
            if (ok) {
                true_count++;
            } else {
                false_count++;
            }
            all_emitted_samples.insert(all_emitted_samples.end(), dest_block, dest_block + 240);

            if (b == 0) {
                assert(!ok); // Warmup silence placeholder
                for (int i = 0; i < 240; ++i) assert(dest_block[i] == 0);
            } else {
                assert(ok);  // Filtered output
                assert(dest_block[0] == static_cast<int16_t>((b - 1) * 240 + 1));
                assert(dest_block[239] == static_cast<int16_t>(b * 240));
            }
        }

        // Bounded warm-up: exactly 1 block of warmup silence, 19 blocks of steady-state filtered output!
        assert(false_count == 1);
        assert(true_count == 19);
        double filtered_ratio = static_cast<double>(true_count) / 20.0;
        assert(filtered_ratio >= 0.95); // 95% steady-state filtered output!

        // Total emitted across all 20 blocks: 4800 samples
        assert(all_emitted_samples.size() == 4800);
        // Block 0: exactly 240 silence samples
        for (size_t i = 0; i < 240; ++i) {
            assert(all_emitted_samples[i] == 0);
        }
        // Blocks 1..19: continuous monotonic ordering across 4560 filtered samples (1..4560)
        assert(all_emitted_samples[240] == 1 && all_emitted_samples[4799] == 4560);
        for (size_t i = 241; i < 4800; ++i) {
            assert(all_emitted_samples[i] == all_emitted_samples[i - 1] + 1);
        }
        // Pipeline accounting: verify trailing 240 samples (block 19, 4561..4800) are accounted for in the pipeline
        // (4560 emitted + 240 pipeline latency = 4800 total raw samples processed, NO samples dropped or lost!)
        assert(fixed_delay_stream.InBufferSize() == 4800); // 20 blocks accumulated in input buffer

        // 5b. Mid-stream Transient Insufficiency & Recovery Test (Same Timeline Alignment):
        // Stream was already in steady state (blocks 0..19: emitted 1..4560, block 19 [4561..4800] in pipeline).
        // Block 20: raw 4801..5040 arrives. AFE temporarily suffers under-retrieval (produces 0 samples).
        // Under timeline alignment, Emit() must NOT skip block 19 (4561..4800); it emits 4561..4800 from raw history!
        int16_t raw_block_20[240];
        for (int i = 0; i < 240; ++i) raw_block_20[i] = static_cast<int16_t>(4801 + i);
        fixed_delay_stream.PushInput(raw_block_20, 240);
        // AFE produces 0 samples this round
        int16_t dest_block_20[240] = {0};
        bool glitch_ok = fixed_delay_stream.Emit(dest_block_20, raw_block_20, 240);
        assert(!glitch_ok); // Fallback engaged
        // Must emit continuous source block 19 (4561..4800), NOT skip to 4801!
        assert(dest_block_20[0] == 4561 && dest_block_20[239] == 4800);
        assert(fixed_delay_stream.DiscardPending() == 240); // 4561..4800 in-flight will be discarded upon catch-up

        // Block 21: raw 5041..5280 arrives.
        // AFE catches up: delivers delayed block 19 (4561..4800) + fresh block 20 (4801..5040).
        int16_t raw_block_21[240];
        for (int i = 0; i < 240; ++i) raw_block_21[i] = static_cast<int16_t>(5041 + i);
        fixed_delay_stream.PushInput(raw_block_21, 240);

        int16_t recovered_afe[480];
        for (int i = 0; i < 240; ++i) recovered_afe[i] = static_cast<int16_t>(4561 + i);
        for (int i = 0; i < 240; ++i) recovered_afe[240 + i] = static_cast<int16_t>(4801 + i);
        fixed_delay_stream.PushFetched(recovered_afe, 480);
        // Delayed 4561..4800 was discarded (already emitted as raw fallback); fresh 4801..5040 queued
        assert(fixed_delay_stream.DiscardPending() == 0);
        assert(fixed_delay_stream.OutBufferSize() == 240);

        int16_t dest_block_21[240] = {0};
        bool rec_ok = fixed_delay_stream.Emit(dest_block_21, raw_block_21, 240);
        assert(rec_ok); // Resumed filtered output!
        assert(dest_block_21[0] == 4801 && dest_block_21[239] == 5040);

        // Block 22: raw 5281..5520 arrives. AFE delivers block 21 (5041..5280).
        int16_t raw_block_22[240];
        for (int i = 0; i < 240; ++i) raw_block_22[i] = static_cast<int16_t>(5281 + i);
        fixed_delay_stream.PushInput(raw_block_22, 240);
        int16_t afe_block_21[240];
        for (int i = 0; i < 240; ++i) afe_block_21[i] = static_cast<int16_t>(5041 + i);
        fixed_delay_stream.PushFetched(afe_block_21, 240);
        int16_t dest_block_22[240] = {0};
        bool ok_22 = fixed_delay_stream.Emit(dest_block_22, raw_block_22, 240);
        assert(ok_22);
        assert(dest_block_22[0] == 5041 && dest_block_22[239] == 5280);

        // Concatenate anomaly + recovery outputs and verify strict monotonic ordering:
        all_emitted_samples.insert(all_emitted_samples.end(), dest_block_20, dest_block_20 + 240);
        all_emitted_samples.insert(all_emitted_samples.end(), dest_block_21, dest_block_21 + 240);
        all_emitted_samples.insert(all_emitted_samples.end(), dest_block_22, dest_block_22 + 240);
        assert(all_emitted_samples.size() == 23 * 240);
        // Verify from sample 240 (block 1) to end: strictly monotonic continuous 1..5280
        for (size_t i = 241; i < all_emitted_samples.size(); ++i) {
            assert(all_emitted_samples[i] == all_emitted_samples[i - 1] + 1);
        }

        // 5c. Long-term Zero Output & Bounded Warmup Degradation Test:
        // AFE initializes successfully but produces NO output across 40 consecutive blocks.
        // Warmup MUST NOT loop in silence forever; after max_warmup_blocks (5), it degrades to raw PCM!
        {
            audio_afe::AfeSampleStream broken_afe_stream;
            broken_afe_stream.SetMaxWarmupBlocks(5); // Bound: 5 blocks (~75ms)
            std::vector<int16_t> broken_output;

            for (int b = 0; b < 40; ++b) {
                int16_t raw[240];
                for (int i = 0; i < 240; ++i) raw[i] = static_cast<int16_t>(b * 240 + i + 1);
                broken_afe_stream.PushInput(raw, 240);
                int16_t dest[240] = {0};
                bool ok = broken_afe_stream.Emit(dest, raw, 240);
                assert(!ok); // Never filtered because AFE produces 0 samples
                broken_output.insert(broken_output.end(), dest, dest + 240);
            }

            assert(broken_afe_stream.IsWarmupTimedOut());
            assert(broken_afe_stream.IsDegradedToRaw());

            // First 5 blocks (1200 samples) emitted silence placeholders
            for (size_t i = 0; i < 1200; ++i) {
                assert(broken_output[i] == 0);
            }
            // Blocks 5..39 (35 blocks = 8400 samples) emitted raw PCM capturing audio
            assert(broken_output[1200] == 1);
            assert(broken_output.back() == 8400);
            for (size_t i = 1201; i < broken_output.size(); ++i) {
                assert(broken_output[i] == broken_output[i - 1] + 1);
            }
        }

        // 6. Fetch size (64) != Read size (240) across 20 blocks
        audio_afe::AfeSampleStream asymmetric_stream;
        int asym_true_count = 0;
        for (int b = 0; b < 20; ++b) {
            int16_t raw_block[240];
            for (int i = 0; i < 240; ++i) raw_block[i] = static_cast<int16_t>(b * 240 + i + 1);

            // AFE fetches in 4 chunks of 64 = 256 samples per block
            for (int f = 0; f < 4; ++f) {
                int16_t fetch_chunk[64];
                for (int i = 0; i < 64; ++i) fetch_chunk[i] = static_cast<int16_t>((b * 256 + f * 64 + i + 1));
                asymmetric_stream.PushFetched(fetch_chunk, 64);
            }

            int16_t dest_block[240] = {0};
            bool ok = asymmetric_stream.Emit(dest_block, raw_block, 240);
            if (ok) asym_true_count++;
        }
        assert(asym_true_count == 20);

        std::puts("PASS: AFE sample stream cross-chunk, cold-start priming, duplicate discard, and monotonic ordering");
    }

    // 7. Jetson UART FrameReceiver Overflow Drop & Boundary Verification (Host Native C++)
    {
        jetson::FrameReceiver receiver;
        std::vector<std::string> delivered_frames;
        size_t overflow_error_count = 0;
        size_t overflow_reported_len = 0;

        auto on_frame = [&](const char* frame) {
            delivered_frames.push_back(std::string(frame));
        };
        auto on_error = [&](size_t max_len) {
            overflow_error_count++;
            overflow_reported_len = max_len;
        };

        // Normal single frame
        const char normal_cmd[] = "{\"cmd\":\"ping\",\"req_id\":1}\n";
        receiver.FeedBytes(reinterpret_cast<const uint8_t*>(normal_cmd), std::strlen(normal_cmd), on_frame, on_error);
        assert(delivered_frames.size() == 1);
        assert(delivered_frames[0] == "{\"cmd\":\"ping\",\"req_id\":1}");
        assert(overflow_error_count == 0);

        // Oversized frame test: 1025 padding bytes followed by "mode 1\n"
        // Must report overflow error ONCE, discard trailing "mode 1", and NOT deliver it as a command
        std::string oversized_payload(1025, 'x');
        oversized_payload += "mode 1\n";
        receiver.FeedBytes(reinterpret_cast<const uint8_t*>(oversized_payload.data()), oversized_payload.size(), on_frame, on_error);
        assert(overflow_error_count == 1);
        assert(overflow_reported_len == 1024);
        assert(delivered_frames.size() == 1); // "mode 1" was discarded with oversized frame!

        // Next valid command after overflow must succeed normally
        const char next_cmd[] = "ping\n";
        receiver.FeedBytes(reinterpret_cast<const uint8_t*>(next_cmd), std::strlen(next_cmd), on_frame, on_error);
        assert(delivered_frames.size() == 2);
        assert(delivered_frames[1] == "ping");
        assert(overflow_error_count == 1); // No additional error reported

        // Multi-chunk oversized frame: 600 bytes chunk 1, 600 bytes chunk 2 + "mode 2\n"
        std::string chunk1(600, 'a');
        receiver.FeedBytes(reinterpret_cast<const uint8_t*>(chunk1.data()), chunk1.size(), on_frame, on_error);
        assert(overflow_error_count == 1); // From previous test
        std::string chunk2(600, 'b');
        chunk2 += "mode 2\n";
        receiver.FeedBytes(reinterpret_cast<const uint8_t*>(chunk2.data()), chunk2.size(), on_frame, on_error);
        assert(overflow_error_count == 2);
        assert(delivered_frames.size() == 2); // "mode 2" was discarded

        // After chunk2 ends with \n, receiver is reset; next command ping succeeds
        const char post_overflow_ping[] = "{\"cmd\":\"ping\"}\r\n";
        receiver.FeedBytes(reinterpret_cast<const uint8_t*>(post_overflow_ping), std::strlen(post_overflow_ping), on_frame, on_error);
        assert(delivered_frames.size() == 3);
        assert(delivered_frames[2] == "{\"cmd\":\"ping\"}");

        std::puts("PASS: Jetson UART FrameReceiver overflow drop, delimiter boundaries, and recovery (host)");
    }
}
