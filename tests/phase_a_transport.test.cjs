"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const {ArcadeTransport,nativeExchange}=require("../pc-agent-vision/web_app/arcade_transport.js");
const ok={status:"ok",game_status:{active:true,game_id:1,state:1}};
const turn=()=>new Promise(resolve=>setImmediate(resolve));

test("preview input belongs to the current selection and service",async () => {
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const ok=body=>({ok:true,status:200,json:async()=>body});
  const timers=new Map(), commands=[];
  const button=page=>({dataset:{page},classList:{toggle(){}},setAttribute(){},removeAttribute(){}});
  const games=button("interaction"), overview=button("overview");
  let service="one", simulated=true, selection=1, gid=33, online=true, hold;
  const env=createEnvironment({
    hash:"#interaction", groups:{"[data-page]":[games,overview]},
    setInterval:(fn,ms)=>{timers.set(ms,fn);return ms;}, clearInterval:ms=>timers.delete(ms),
    fetchHook:async(url,opts,body)=>{
      if(url==="/api/status"){
        if(!online) throw Error("offline");
        return ok({status:"online",is_connected:true,simulated,arcade_service:service});
      }
      const game={service_id:service,selection,game_id:gid,state:1,simulated};
      if(url==="/api/arcade/frame"){
        const frame=ok({running:!!gid,status:game,simulated,hex:""});
        if(hold)await hold;
        return frame;
      }
      if(url==="/api/arcade"){
        commands.push(body);
        return ok({status:"ok",game_status:game,simulated});
      }
      if(url==="/api/pro/status")return ok({vision:{running:false},music:{}});
      if(url==="/api/pro/frame")return ok({mode:1,pixels:"000000".repeat(256)});
    }
  });
  const ui=env.elements;
  const refresh=()=>env.eventListeners["refreshStatus:click"]();
  const frame=()=>timers.get(250)();
  const press=async()=>{
    commands.length=0;
    for(const event of ["keydown","keyup"])
      env.eventListeners["window:"+event]({key:"ArrowLeft",preventDefault(){}});
    await turn();
    return commands.filter(c=>c.action==="input").map(c=>c.down);
  };
  await turn();await frame();
  assert.deepEqual(await press(),[1,0]);
  for(gid of [33,41]){
    ++selection;await frame();
    overview.onclick();await turn();games.onclick();await frame();
    // Even a delayed PLAYING status from the same selection must stay blocked.
    assert.deepEqual(await press(),[]);
    ++selection;await frame();
    assert.deepEqual(await press(),[1,0]);
    assert.equal(commands[0].expected_game.selection,selection);
    assert.equal(commands[0].expected_game.game_id,gid);
    assert.equal(commands[0].expected_game.service_id,service);
  }
  online=false;await refresh();
  online=true;await refresh();await frame();
  assert.deepEqual(await press(),[]);
  ++selection;await frame();
  assert.deepEqual(await press(),[1,0]);
  let release;
  hold=new Promise(resolve=>{release=resolve;});
  const late=frame();await turn();
  service="two";gid=0;await refresh();
  release();await late;hold=null;await frame();
  assert.equal(ui.marioContainer.style.display,"none");
  assert.equal(ui.marioStateTag.textContent,"");
  assert.equal(ui.arcadeGameTitle.textContent,"");
  gid=33;selection=1;await frame();
  assert.deepEqual(await press(),[1,0]);
  simulated=false;gid=41;service="three";await refresh();
  commands.length=0;
  for(const id of ["marioStartBtn","arcadePauseBtn","marioResetBtn"])
    await ui[id].onclick({preventDefault(){}});
  assert.equal(ui.marioContainer.style.display,"none");
  assert.deepEqual(commands,[]);
});

test("gamepad controls follow the current display and cartridge",async t=>{
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const click={preventDefault(){}};
  const button=dataset=>({dataset,classList:{toggle(){},remove(){}},setAttribute(){},removeAttribute(){}});
  const ok=body=>({status:200,ok:true,json:async()=>body});
  for(const change of ["none","timer","timer-ended","timer-during-pause","external","during-resume","heartbeat"]){
    await t.test(change,async()=>{
      let mode=0,state=0;
      const calls=[], intervals=new Map();
      const card=button({arcadeId:"33"}),timer=button({timer:"60"});
      const lamps=button({page:"lights"}),games=button({page:"interaction"});
      const env=createEnvironment({
        hash:"#interaction",
        groups:{"[data-page]":[lamps,games],"[data-arcade-id]":[card],"[data-timer]":[timer]},
        setInterval:(fn,ms)=>{intervals.set(ms,fn);return ms;},clearInterval:ms=>intervals.delete(ms),
        fetchHook:async(url,opts,body)=>{
          if(url==="/api/status")return ok({is_connected:true});
          if(url==="/api/pro/status")return ok({vision:{running:false},music:{}});
          if(url==="/api/pro/frame")return ok({mode,pixels:"000000".repeat(256)});
          if(url==="/api/cmd"){mode=body.cmd==="countdown"?25:0;return ok({status:"ok"});}
          if(url!=="/api/arcade")return;
          const {action}=body;
          calls.push(action);
          if(action==="select")mode=32;
          if(action==="start"||action==="resume")state=1;
          if(action==="pause")state=2;
          if(change==="during-resume"&&action==="resume")mode=25;
          // A loaded cartridge can report PLAYING even when the display shows a timer.
          const game={active:true,game_id:33,state};
          const board=action==="status"?{hardware_reply:{mode,arcade:game}}:{mode};
          return ok({status:"ok",source:"esp32_hardware",game_status:game,...board});
        }
      });
      await turn();
      card.onclick(click);await turn();
      const ui=env.elements;
      await ui.marioStartBtn.onclick(click);
      assert.equal(state,1);
      if(change==="heartbeat"){
        mode=25;await intervals.get(300)();
        assert.match(ui.toast.textContent,/重新选择游戏/);
      }else{
        lamps.onclick();
        if(change!=="timer-during-pause"){
          await turn();
          assert.equal(state,2);
        }
        if(change.startsWith("timer")){
          await timer.onclick();
          await env.eventListeners["refreshStatus:click"]();
          assert.match(ui.countdownState.textContent,/计时画面显示中/);
          assert.equal(ui.marioContainer.style.display,"none");
          if(change==="timer-ended")await env.eventListeners["stopTimer:click"]();
        }
        if(change==="external")mode=25;
        games.onclick();await turn();
        await (change==="external"?ui.fsPauseBtn:ui.arcadePauseBtn).onclick(click);
      }
      if(change==="none"){
        assert.equal(mode,32);
        assert.match(ui.toast.textContent,/已恢复/);
        assert.ok(intervals.has(300));
      }else{
        assert.equal(mode,change==="timer-ended"?0:25);
        assert.equal(ui.marioContainer.style.display,"none");
        assert.doesNotMatch(ui.toast.textContent,/已恢复/);
        assert.equal(intervals.has(300),false);
        assert.equal(calls.filter(a=>a==="select").length,1);
        assert.equal(calls.includes("resume"),change==="during-resume");
        assert.ok(!calls.includes("exit"));
        // Only a deliberate selection may take the display back from the timer.
        card.onclick(click);await turn();
        await ui.marioStartBtn.onclick(click);
        assert.equal(mode,32);
        assert.equal(state,1);
        assert.ok(intervals.has(300));
        assert.equal(calls.filter(a=>a==="select").length,2);
      }
    });
  }
});

test("displaced controls cannot pause a newer selection after an old release arrives",async()=>{
  let release;
  const sent=[];
  const transport=new ArcadeTransport(command=>{
    sent.push(command.action);
    if(command.action==="input")return new Promise(resolve=>release=resolve);
    return Promise.resolve(ok);
  });
  const suspended=transport.suspend();
  await turn();
  transport.detach();
  const selected=transport.call("/api/arcade",{action:"select",game_id:33});
  release(ok);
  await Promise.all([suspended,selected]);
  assert.deepEqual(sent,["input","select"]);
  assert.equal(transport.blocked,false);
});

test("Mario right+jump keeps both bits and releasing A keeps right",async()=>{
  const sent=[];const t=new ArcadeTransport(async c=>{sent.push(c);return ok;});
  await t.call("/api/arcade",{action:"key",key:"right",down:true});
  await t.call("/api/arcade",{action:"key",key:"a",down:true});
  await t.call("/api/arcade",{action:"key",key:"a",down:false});
  assert.deepEqual(sent.map(c=>[c.down,c.pressed]),[[2,2],[18,16],[2,0]]);
  await t.call("/api/arcade",{action:"heartbeat"});
  assert.deepEqual(sent.at(-1),{cmd:"arcade",action:"input",down:2,pressed:0});
});
test("rapid taps retain all press edges in send order",async()=>{
  const sent=[];const t=new ArcadeTransport(async c=>{sent.push(c);return ok;});const pending=[];
  for(let i=0;i<20;i++) {
    pending.push(t.call("/api/arcade",{action:"key",key:"a",down:true}));
    pending.push(t.call("/api/arcade",{action:"key",key:"a",down:false}));
  }
  await Promise.all(pending);assert.equal(sent.length,40);
  assert.equal(sent.filter(c=>c.pressed===16).length,20);assert.equal(t.down,0);
});
test("NACK blocks queued input/heartbeat until explicit resume",async()=>{
  let fail=true;const sent=[];
  const t=new ArcadeTransport(async c=>{sent.push(c);if(fail)throw Error("offline");return ok;});
  const a=t.call("/api/arcade",{action:"key",key:"right",down:true});
  const b=t.call("/api/arcade",{action:"key",key:"a",down:true});
  await Promise.allSettled([a,b]);await t.tail;assert.equal(t.down,0);assert.equal(sent.length,3);
  assert.deepEqual(sent.slice(-2),[{cmd:"arcade",action:"input",down:0,pressed:0},{cmd:"arcade",action:"pause"}]);
  await assert.rejects(t.call("/api/arcade",{action:"heartbeat"}));
  fail=false;await t.call("/api/arcade",{action:"resume"});
  await t.call("/api/arcade",{action:"key",key:"a",down:true});assert.equal(sent.at(-1).down,16);
});

test("slow/dropped frame is disposable and never delays right+jump or held heartbeat",async()=>{
  let drop;const sent=[];
  const t=new ArcadeTransport(c=>{sent.push(c);return c.cmd==="frame"?new Promise((_,r)=>drop=r):Promise.resolve(ok);});
  const frame=t.call("/api/arcade/frame");const outcome=frame.catch(e=>e.message);
  await turn();
  await t.call("/api/arcade",{action:"key",key:"right",down:true});
  await t.call("/api/arcade",{action:"key",key:"a",down:true});
  await assert.rejects(t.call("/api/arcade/frame"),/telemetry_busy/);
  drop(Error("lost_frame"));assert.equal(await outcome,"lost_frame");
  assert.equal(t.down,18);assert.equal(t.blocked,false);
  await t.call("/api/arcade",{action:"heartbeat"});assert.equal(sent.at(-1).down,18);
  await t.call("/api/arcade",{action:"key",key:"a",down:false});assert.equal(sent.at(-1).down,2);
});
test("late readbacks cannot overwrite a newer control result",async()=>{
  let release;const t=new ArcadeTransport(c=>c.cmd==="frame"?new Promise(r=>release=r):Promise.resolve(ok));
  const frame=t.call("/api/arcade/frame");const outcome=frame.catch(e=>e.message);await turn();
  await t.call("/api/arcade",{action:"select",game_id:20});release(ok);
  assert.equal(await outcome,"stale_reply");assert.equal(t.blocked,false);
});
test("Pong player selection is an explicit validated command and clears held keys",async()=>{
  const sent=[];const t=new ArcadeTransport(async c=>{sent.push(c);return ok;});
  await t.call("/api/arcade",{action:"key",key:"right",down:true});
  await t.call("/api/arcade",{action:"players",count:2});
  assert.equal(t.down,0);assert.deepEqual(sent.at(-1),{cmd:"arcade",action:"players",count:2});
  await assert.rejects(t.call("/api/arcade",{action:"players",count:"2"}));
});
test("a frame begun behind a pending control cannot overwrite its ACK",async()=>{
  let controlDone,frameDone;
  const t=new ArcadeTransport(c=>new Promise(r=>{if(c.cmd==="frame")frameDone=r;else controlDone=r;}));
  const input=t.call("/api/arcade",{action:"key",key:"right",down:true});await turn();
  const frame=t.call("/api/arcade/frame");const outcome=frame.catch(e=>e.message);await turn();
  controlDone(ok);await input;frameDone(ok);assert.equal(await outcome,"stale_reply");
});
test("arcade sound/difficulty settings are validated and explicitly acknowledged",async()=>{
  const sent=[];const t=new ArcadeTransport(async c=>{sent.push(c);return ok;});
  await t.call('/api/arcade',{action:'config',sound_enabled:true,sound_volume:25,difficulty:2});
  assert.deepEqual(sent.at(-1),{cmd:'arcade',action:'config',sound_enabled:true,sound_volume:25,difficulty:2});
  const size=sent.length;
  for(const data of [{sound_enabled:'true',sound_volume:25},{sound_enabled:true,sound_volume:101},{sound_enabled:true,sound_volume:25,difficulty:3}])
    await assert.rejects(t.call('/api/arcade',{action:'config',...data}));
  assert.equal(sent.length,size);
});
test("switch discards stale input/replies and clears held keys",async()=>{
  let release;const sent=[];
  const t=new ArcadeTransport(c=>{sent.push(c);return sent.length===1?new Promise(r=>release=r):Promise.resolve(ok);});
  const old=t.call("/api/arcade",{action:"key",key:"right",down:true});
  const oldOutcome=old.catch(e=>e.message);await turn();
  const select=t.call("/api/arcade",{action:"select",game_id:33});
  release(ok);assert.equal(await oldOutcome,"stale_reply");await select;assert.equal(t.down,0);
});
test("background suspend explicitly releases then pauses",async()=>{
  const sent=[];const t=new ArcadeTransport(async c=>{sent.push(c);return ok;});
  await t.call("/api/arcade",{action:"key",key:"right",down:true});await t.suspend();
  assert.deepEqual(sent.slice(-2),[{cmd:"arcade",action:"input",down:0,pressed:0},{cmd:"arcade",action:"pause"}]);
  assert.equal(t.blocked,true);assert.equal(t.down,0);
});
test("native contract accepts action paths, validates IDs/status and full frames",async()=>{
  let seen;
  const bridge={sendUdpAsync:(raw,timeout,retries,id)=>{
    seen=JSON.parse(raw);const cmd=JSON.parse(seen.command);
    globalThis.__amadeusUdpCallbacks[id](JSON.stringify({request_id:id,status:"ok",
      arcade:{game_id:9,state:0},...(cmd.cmd==="frame"?{pixels:"a".repeat(1536),frame_id:4}:{})}));
  }};
  const t=new ArcadeTransport(nativeExchange(bridge));
  const select=await t.call("/api/arcade/select",{game_id:9});assert.equal(select.game_status.game_id,9);assert.equal(select.source,"esp32_hardware");
  assert.equal(JSON.parse(seen.command).action,"select");
  const frame=await t.call("/api/arcade/frame");assert.equal(frame.hex.length,1536);assert.equal(frame.source,"hardware_pwm");
  const wrong={sendUdpAsync:(raw,to,r,id)=>globalThis.__amadeusUdpCallbacks[id](JSON.stringify({status:"ok",request_id:"wrong"}))};
  await assert.rejects(nativeExchange(wrong)({cmd:"status"},"test_wrong",{timeout:10,retries:0}),/编号/);
  const invalid={sendUdpAsync:(raw,to,r,id)=>globalThis.__amadeusUdpCallbacks[id](JSON.stringify({request_id:id}))};
  await assert.rejects(nativeExchange(invalid)({cmd:"status"},"test_invalid",{timeout:10,retries:0}));
  const incomplete={sendUdpAsync:(raw,to,r,id)=>globalThis.__amadeusUdpCallbacks[id](JSON.stringify({request_id:id,status:"ok",pixels:"ff"}))};
  await assert.rejects(nativeExchange(incomplete)({cmd:"frame"},"test_frame",{timeout:10,retries:0}),/不完整/);
  assert.equal(Object.keys(globalThis.__amadeusUdpCallbacks).length,0);
});
test("no synchronous bridge or implicit simulator fallback; validate actions/IDs",async()=>{
  await assert.rejects(nativeExchange({sendUdp:()=>"{}"})({cmd:"status"},"legacy",{timeout:10,retries:0}),/新版/);
  const t=new ArcadeTransport(async()=>{throw Error("must not send");});
  for(const game_id of [257,-255,1.5,"1",true])await assert.rejects(t.call("/api/arcade",{action:"select",game_id}));
  await assert.rejects(t.call("/api/arcade",{action:"unknown"}));
});
