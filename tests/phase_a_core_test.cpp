// Compile the production score store, all registered cartridges and replay guard.
// NVS adapter is fault-injectable/file-backed HOST TEST support, not ESP32 hardware.
#include <cassert>
#include <map>
#include <string>
#include <fstream>
#include <iostream>
#include <thread>
#include <atomic>
#include <vector>
#include "nvs.h"
#include "arcade_score_store.h"
#define private public
#include "arcade_manager.h"
#include "game_001_mario.h"
#include "game_009_flappy_bird.h"
#include "game_033_snake.h"
#include "game_041_tetris.h"
#include "game_020_pong.h"
#undef private
#include "arcade_protocol.h"
#include "udp_request_guard.h"

static int opens=0, sets=0, commits=0;
static bool initialized=false, fail_open=false, fail_get=false, fail_set=false, fail_commit=false;
static int64_t tick_ms=0;
static std::map<std::string,uint32_t> durable, staged;
static std::string file;
int64_t esp_timer_get_time() { return tick_ms*1000; }
int nvs_open(const char*,int,nvs_handle_t* h) { assert(initialized);++opens;*h=1;return fail_open?ESP_FAIL:ESP_OK; }
int nvs_get_u32(nvs_handle_t,const char* key,uint32_t* out) {
    if(fail_get)return ESP_FAIL;
    auto found=durable.find(key);if(found==durable.end())return ESP_ERR_NVS_NOT_FOUND;
    *out=found->second;return ESP_OK;
}
int nvs_set_u32(nvs_handle_t,const char* key,uint32_t value) { ++sets;if(fail_set)return ESP_FAIL;staged[key]=value;return ESP_OK; }
int nvs_commit(nvs_handle_t) {
    ++commits;if(fail_commit)return ESP_FAIL;
    for(auto item:staged)durable[item.first]=item.second;
    std::ofstream output(file);for(auto item:durable)output<<item.first<<' '<<item.second<<'\n';
    return ESP_OK;
}
void nvs_close(nvs_handle_t) { staged.clear(); }
static void test_replay() {
    UdpRequestGuard guard; const char* reply=nullptr;uint8_t hash[32]={1},other[32]={1};other[31]=1;
    std::string frame="{\"status\":\"ok\",\"pixels\":\""+std::string(1536,'f')+"\"}";
    assert(guard.Check(1,"phone","1_frame",1,hash,&reply)==UdpRequestGuard::Fresh);
    assert(guard.Store(1,"phone","1_frame",1,hash,frame.c_str()));
    assert(guard.Check(1,"phone","1_frame",1,hash,&reply)==UdpRequestGuard::Replay);
    assert(std::string(reply)==frame); // Complete, parseable frame, not a truncated 1024-byte JSON.
    auto* json=cJSON_Parse(reply);assert(json);cJSON_Delete(json);
    assert(guard.Check(1,"phone","1_frame",1,other,&reply)==UdpRequestGuard::Conflict);
    assert(guard.Check(1,"phone","1_frame",2,hash,&reply)==UdpRequestGuard::Conflict);
    assert(guard.Check(2,"phone","1_frame",1,hash,&reply)==UdpRequestGuard::Fresh);
    assert(guard.Check(1,"pc","1_frame",1,hash,&reply)==UdpRequestGuard::Fresh);
    for(int i=2;i<=30;++i){auto id=std::to_string(i)+"_id";assert(guard.Store(1,"phone",id.c_str(),i,hash,"{}"));}
    assert(guard.Check(1,"phone","1_frame",1,hash,&reply)==UdpRequestGuard::Stale);
    assert(guard.Check(1,"phone","1_frame",31,other,&reply)==UdpRequestGuard::Conflict);
    assert(!guard.Store(1,"phone","31_oversize",31,hash,std::string(UdpRequestGuard::kReplySize,'x').c_str()));
    assert(!guard.Store(1,std::string(33,'x').c_str(),"31_bad",31,hash,"{}"));
    for(int i=0;i<31;++i){auto client="client"+std::to_string(i);assert(guard.Store(1,client.c_str(),"1_id",1,hash,"{}"));}
    assert(guard.Check(1,"overflow","1_id",1,hash,&reply)==UdpRequestGuard::Capacity);
}
static void test_protocol() {
    const char* bad[]={"{\"action\":\"select\",\"game_id\":257}","{\"action\":\"select\",\"game_id\":-255}",
        "{\"action\":\"select\",\"game_id\":-1}","{\"action\":\"select\",\"game_id\":0}",
        "{\"action\":\"select\",\"game_id\":1.5}","{\"action\":\"select\",\"game_id\":true}",
        "{\"action\":\"select\",\"game_id\":\"101\"}","{\"action\":\"select\",\"game_id\":102}",
        "{\"action\":\"unknown\"}","{}",
        "{\"action\":\"input\",\"down\":-1,\"pressed\":0}","{\"action\":\"input\",\"down\":256,\"pressed\":0}",
        "{\"action\":\"input\",\"down\":2,\"pressed\":\"16\"}"};
    for(auto text:bad){auto json=cJSON_Parse(text);assert(!arcade_protocol::Valid(json));cJSON_Delete(json);}
    const char* good_select[]={"{\"action\":\"select\",\"game_id\":1}","{\"action\":\"select\",\"game_id\":100}","{\"action\":\"select\",\"game_id\":101}"};
    for(auto text:good_select){auto json=cJSON_Parse(text);assert(arcade_protocol::Valid(json));cJSON_Delete(json);}
    auto json=cJSON_Parse("{\"action\":\"input\",\"down\":18,\"pressed\":16}");assert(arcade_protocol::Valid(json));cJSON_Delete(json);
}
#include "phase_b_core_test.h"
#include "phase_b2_core_test.h"
#include "phase_b3_core_test.h"
#include "phase_c_native_test.h"
#include "final_closure_host.h"

// Keep the extra game starts out of the shared Phase C random stream.
static void test_records_and_restart(const char* path) {
    file=path;
    initialized=true;
    using Store=arcade::ArcadeScoreStore;
    Store::SetReady(true);
    auto& manager=arcade::ArcadeManager::GetInstance();
    manager.Init();
    // Drive the production score cache through each score-producing path.
    assert(manager.SelectGame(33));
    manager.Start();
    auto* snake=static_cast<arcade::Game033Snake*>(manager.current_game_);
    snake->food_x_=6;snake->food_y_=7;
    int baseline=commits;
    for(int i=0;i<12;++i)manager.Update(1.f/30);
    assert(manager.GetCurrentStatus().score==10 && Store::HasPending() && commits==baseline);
    for(int i=0;i<200 && manager.GetCurrentStatus().state==arcade::STATE_PLAYING;++i)
        manager.Update(1.f/30);
    assert(manager.GetCurrentStatus().state==arcade::STATE_GAMEOVER);
    assert(durable["hs_033"]==manager.GetCurrentStatus().score);
    for(int length:{63,64,163,164,256}){
        snake->snake_len_=length;
        assert(snake->GetStatus().progress==(length<64?98:100));
    }
    manager.Reset();
    assert(manager.SelectGame(41));
    manager.Start();
    auto* tetris=static_cast<arcade::Game041Tetris*>(manager.current_game_);
    manager.HandleInput(arcade::KEY_DOWN,0);
    for(int i=0;i<2;++i)manager.Update(1.f/30);
    assert(tetris->GetStatus().score==1 && tetris->GetStatus().high_score==1);
    baseline=commits;
    for(int x=3;x<=12;++x)tetris->field_[15][x]=(x<6 || x>9) ? 1 : 0;
    tetris->piece_type_=1;tetris->piece_rot_=0;tetris->piece_y_=14;tetris->piece_x_=6;
    tetris->drop_timer_=1.f;
    manager.HandleInput(0,0);
    manager.Update(1.f/30);
    assert(tetris->lines_cleared_==1);
    assert(tetris->GetStatus().score==101 && tetris->GetStatus().high_score==101);
    assert(Store::HasPending() && commits==baseline);
    fail_commit=true;manager.Pause();fail_commit=false;
    assert(Store::HasPending() && !durable.count("hs_041"));
    assert(manager.SelectGame(9));
    assert(!Store::HasPending() && durable["hs_041"]==101);
    auto* bird=static_cast<arcade::Game009FlappyBird*>(manager.current_game_);
    for(unsigned score:{0u,1u,19u,20u,100u,120u}){
        bird->score_=score;
        assert(bird->GetStatus().progress==(score<20?score*5:100));
    }
    assert(manager.SelectGame(41) && manager.GetCurrentStatus().high_score==101);
    assert(manager.SelectGame(33) && manager.GetCurrentStatus().high_score>=10);
    assert(manager.SelectGame(1));
    manager.Start();
    auto* mario=static_cast<arcade::Game001Mario*>(manager.current_game_);
    mario->game_.state_=mario16::ST_WIN;
    mario->game_.score_=500;
    manager.Update(.001f);
    assert(manager.GetCurrentStatus().state==arcade::STATE_VICTORY);
    manager.Start();
    assert(manager.GetCurrentStatus().state==arcade::STATE_PLAYING);
    assert(manager.GetCurrentStatus().score==0 && manager.GetCurrentStatus().high_score==500);
    manager.Exit();
    std::cout<<"C++ record updates, progress and victory restart passed\n";
}

int main(int argc,char** argv) {
    TestFinalClosure();
    assert(opens==0); // Production static constructors must not touch NVS.
    if(argc==3&&std::string(argv[1])=="capture"){
        file=argv[2];initialized=true;arcade::ArcadeScoreStore::SetReady(true);
        arcade::ArcadeManager::GetInstance().Init();capture_phase_c();return 0;
    }
    if(argc==3 && std::string(argv[1])=="records") {
        test_records_and_restart(argv[2]);
        return 0;
    }
    if(argc==3 && (std::string(argv[1])=="reopen" || std::string(argv[1])=="reopen_records")) {
        file=argv[2];std::ifstream in(file);std::string key;uint32_t value;
        while(in>>key>>value)durable[key]=value;
        initialized=true;arcade::ArcadeScoreStore::SetReady(true);
        if(std::string(argv[1])=="reopen_records") {
            assert(arcade::ArcadeScoreStore::LoadHighScore(33)>=10);
            assert(arcade::ArcadeScoreStore::LoadHighScore(41)==101);
            assert(arcade::ArcadeScoreStore::LoadHighScore(1)==500);
        } else {
            assert(arcade::ArcadeScoreStore::LoadHighScore(74)==900);
        }
        std::cout<<"C++ fresh-process persisted score reload passed (host NVS adapter)\n";return 0;
    }
    assert(argc==2);file=argv[1];
    using Store=arcade::ArcadeScoreStore;
    assert(Store::LoadHighScore(1)==0 && opens==0);
    Store::SaveHighScore(1,12);Store::Flush();assert(opens==0 && Store::HasPending());
    initialized=true;Store::SetReady(true);Store::Flush();assert(!Store::HasPending());
    for(int fault=0;fault<4;++fault) {
        Store::SaveHighScore(74,100+fault);
        fail_open=fault==0;fail_get=fault==1;fail_set=fault==2;fail_commit=fault==3;
        Store::Flush();assert(Store::HasPending());
        fail_open=fail_get=fail_set=fail_commit=false;
        Store::Flush();assert(!Store::HasPending() && durable["hs_074"]==100u+fault);
    }
    int before=commits;
    for(int i=104;i<=900;++i)Store::SaveHighScore(74,i);
    assert(commits==before);Store::Flush();assert(commits==before+1);
    // Concurrent producers cannot lose a larger score while another flush runs.
    std::thread producer([]{for(unsigned i=1;i<=500;++i)Store::SaveHighScore(97,i);});
    for(int i=0;i<30;++i)Store::Flush();producer.join();Store::Flush();assert(durable["hs_097"]==500);
    auto& manager=arcade::ArcadeManager::GetInstance();manager.Init();
    for(int id=1;id<=255;++id){
        auto* request=cJSON_CreateObject();
        cJSON_AddStringToObject(request,"action","select");
        cJSON_AddNumberToObject(request,"game_id",id);
        bool registered=arcade_protocol::Valid(request);
        cJSON_Delete(request);
        if(!registered)continue;
        assert(manager.SelectGame(id));assert(manager.GetCurrentGameId()==id);manager.Start();
        std::vector<uint8_t> guarded(800,0xa5);
        arcade::FixedStepClock physics;physics.Reset(tick_ms*1000);
        for(int frame=0;frame<1800;++frame) {
            tick_ms+=33+(frame%13);unsigned bit=1u<<((frame/9)%6);
            manager.HandleInput(frame%11?bit:0,frame%9==0?bit:0);
            assert(physics.Advance(tick_ms*1000,[&](float dt){manager.Update(dt);})<=4);
            manager.Render(guarded.data()+16);
            for(int i=0;i<16;++i)assert(guarded[i]==0xa5 && guarded[784+i]==0xa5);
        }
        manager.Reset();assert(manager.GetCurrentStatus().state==arcade::STATE_TITLE);
    }
    assert(manager.SelectGame(20));assert(manager.SetPlayerCount(2));
    assert(manager.GetCurrentStatus().player_count==2);manager.Start();
    auto* pong=static_cast<arcade::Game020Pong*>(manager.current_game_);
    float p1=pong->p1_y_,p2=pong->p2_y_;
    manager.HandleInput(arcade::KEY_UP|arcade::KEY_B,0);manager.Update(.016f);
    assert(pong->p1_y_<p1 && pong->p2_y_>p2);
    manager.Pause();assert(manager.SetPlayerCount(1));
    assert(manager.GetCurrentStatus().state==arcade::STATE_PAUSED);
    assert(manager.current_keys_down_==0);manager.Resume();manager.Reset();manager.Start();
    assert(manager.GetCurrentStatus().player_count==1);
    assert(!manager.SetPlayerCount(3));
    assert(manager.SelectGame(20));manager.Start();
    for(int i=0;i<20;++i)assert(manager.HandleInput(0,arcade::KEY_A));
    assert(manager.input_count_==20);
    for(int i=0;i<20;++i){manager.Update(.016f);assert(manager.input_count_==19u-i);}
    for(unsigned i=0;i<manager.kInputEvents;++i)assert(manager.HandleInput(0,arcade::KEY_A));
    assert(!manager.HandleInput(0,arcade::KEY_A));
    assert(manager.input_count_==0 && manager.GetCurrentStatus().state==arcade::STATE_PAUSED);
    tick_ms=0;assert(manager.SelectGame(1));manager.Start();manager.HandleInput(18,16);
    auto* mario=static_cast<arcade::Game001Mario*>(manager.current_game_);
    auto new_score=Store::LoadHighScore(1)+120;
    mario->game_.score_=new_score;manager.Update(.001f);
    assert(Store::LoadHighScore(1)==new_score); // Record in active play is queued in RAM.
    assert(manager.current_keys_down_==18);tick_ms=501;manager.Update(.033f);
    assert(manager.current_keys_down_==0 && manager.current_keys_pressed_==0);
    tick_ms=1001;manager.Update(.033f);assert(manager.GetCurrentStatus().state==arcade::STATE_PAUSED);
    manager.Resume();tick_ms=2002;manager.Update(.033f);
    assert(manager.GetCurrentStatus().state==arcade::STATE_PAUSED); // A new disconnect also pauses after explicit resume.
    manager.HandleInput(64,64);manager.Update(.033f);assert(manager.GetCurrentStatus().state==arcade::STATE_PAUSED);
    manager.Resume();assert(manager.GetCurrentStatus().state==arcade::STATE_PLAYING);
    manager.HandleInput(18,16);assert(manager.SelectGame(33));assert(!manager.current_keys_down_&&!manager.current_keys_pressed_);
    test_replay();test_protocol();test_phase_b_foundations();test_b2_audio();test_b2_rounds();test_b2_mechanisms();test_b3_rounds();if(const char* cases=std::getenv("PHASE_C_REPLAY"))test_b3_rounds(cases);test_phase_c_directed();capture_phase_c();audit_phase_c_observations();
    std::cout<<"C++ production constructors/NVS failures/replay/protocol/watchdog tests passed\n";
}
