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
  const doc=env.context.document;
  ui.marioContainer.contains=el=>el===ui.marioCanvas;
  doc.activeElement=doc.body;
  assert.deepEqual(await press(),[]);
  doc.activeElement=ui.marioCanvas;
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
  assert.match(ui.marioSyncBadge.textContent,/通信失败/);
  online=true;await refresh();await frame();
  assert.match(ui.marioSyncBadge.textContent,/请继续或重选/);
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
test("APK callback lifetime includes queuing, first probe, attempts and UI delivery",async()=>{
  const fs=require("node:fs"), vm=require("node:vm");
  const timers=[], sent=[], window={};
  vm.runInNewContext(fs.readFileSync(require.resolve("../pc-agent-vision/web_app/arcade_transport.js"),"utf8"),{
    window, setTimeout:(fn,ms)=>timers.push({fn,ms}), clearTimeout:()=>{}
  });
  const exchange=window.arcadeNativeExchange({sendUdpAsync:(raw,to,retries,id)=>{
    sent.push({cmd:JSON.parse(JSON.parse(raw).command),to,retries,id});
  }});
  const callbacks=()=>window.__amadeusUdpCallbacks;
  for(const [action,timeout,retries] of [["heartbeat",200,1],["status",450,0],["start",700,2]]){
    const pending=exchange({cmd:"arcade",action},action,{timeout,retries});
    const item=sent.at(-1);
    assert.equal(item.to,1600);
    assert.equal(item.retries,Math.max(1,retries));
    assert.equal(timers.at(-1).ms,400+2*1200+item.to*(item.retries+1)+500);
    callbacks()[action](JSON.stringify({request_id:action,status:"ok",arcade:{game_id:33,state:1}}));
    assert.equal((await pending).game_status.game_id,33);
    assert.equal(callbacks()[action],undefined);
  }
  sent.length=0;
  const transport=new window.ArcadeTransport(exchange);
  const task=transport.call("/api/arcade",{action:"pause"}).catch(error=>error);
  await turn();
  const original=sent[0].id;
  timers.at(-1).fn();
  await turn();
  assert.equal(callbacks()[original],undefined);
  assert.equal(sent[1].cmd.action,"status");
  assert.equal(sent[1].to,450);
  assert.equal(sent[1].retries,0);
  assert.equal(timers.at(-1).ms,1350);
  callbacks()[sent[1].id](JSON.stringify({request_id:sent[1].id,status:"ok",arcade:{game_id:33,state:2}}));
  const error=await task;
  await transport.tail;
  assert.equal(error.code,"ack_timeout");
  assert.equal(error.observedStatus.game_status.state,2);
  assert.deepEqual(sent.map(s=>s.cmd.action),["pause","status"]);
  assert.equal(transport.blocked,true);
  const read=exchange({cmd:"status"},"offline",{timeout:450,retries:0});
  timers.at(-1).fn();
  await assert.rejects(read,/超时/);
  assert.deepEqual(Object.keys(callbacks()),[]);
  assert.equal(sent.length,3);
});

test("normal and full-screen HUD use current health and only confirm a running game",async()=>{
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const button=dataset=>({dataset,classList:{toggle(){},remove(){}},setAttribute(){},removeAttribute(){}});
  const ok=body=>({status:200,ok:true,json:async()=>body});
  const click={preventDefault(){}};
  for(const gid of [1,101]){
    const card=button({arcadeId:String(gid)});
    let state=gid===1?4:1,lives=5;
    const env=createEnvironment({
      hash:"#interaction", groups:{"[data-arcade-id]":[card]},
      fetchHook:async(url,opts,body)=>{
        if(url==="/api/status")return ok({is_connected:true});
        if(url==="/api/pro/status")return ok({vision:{running:false},music:{}});
        if(url==="/api/pro/frame")return ok({mode:32,pixels:"000000".repeat(256)});
        if(url!=="/api/arcade")return;
        const game={game_id:gid,active:true,state,lives};
        return ok({status:"ok",source:"esp32_hardware",game_status:game,
                   mode:32,hardware_reply:{mode:32,arcade:game}});
      }
    });
    await turn();
    card.onclick(click);await turn();
    const ui=env.elements;
    for(const which of ["marioStartBtn","fsStartBtn"]){
      if(gid===1){
        state=4;
        await ui[which].onclick(click);
        assert.match(ui.toast.textContent,/未确认游戏开始/);
        state=1;
      }
      await ui[which].onclick(click);
      assert.equal(ui.toast.textContent,"街机已开始游玩");
      if(gid===101){
        assert.equal(ui.marioLivesStat.textContent,"❤️ ×"+lives);
        assert.equal(ui.fsLivesStat.textContent,"❤️ ×"+lives);
        lives--;
      }
    }
  }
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

test("arcade shortcuts stay scoped to interaction gamepad focus and release on leave or focus shift",async()=>{
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const okBody=body=>({ok:true,status:200,json:async()=>body});
  const commands=[];
  const button=dataset=>({dataset,tagName:"BUTTON",classList:{toggle(){},remove(){}},setAttribute(){},removeAttribute(){},hasAttribute:()=>false});
  const overview=button({page:"overview"}), lights=button({page:"lights"}), games=button({page:"interaction"});
  const card=button({arcadeId:"1"});
  const padListeners={};
  const rightBtn={
    id:"marioKeyRight",tagName:"BUTTON",dataset:{marioKey:"right"},style:{},
    classList:{add(){},remove(){}},setPointerCapture(){},
    hasAttribute:attr=>attr==="data-mario-key",
    addEventListener:(ev,fn)=>{padListeners[ev]=fn;},
  };
  let env;
  rightBtn.focus=()=>{env.context.document.activeElement=rightBtn;};
  env=createEnvironment({
    hash:"#interaction",
    groups:{"[data-page]":[overview,lights,games],"[data-arcade-id]":[card],"[data-mario-id]":[],"[data-mario-key]":[rightBtn]},
    fetchHook:async(url,opts,body)=>{
      if(url==="/api/status")return okBody({status:"online",is_connected:true,simulated:true,arcade_service:"svc1"});
      if(url==="/api/pro/status")return okBody({vision:{running:false,source:"none"},music:{}});
      if(url==="/api/pro/frame")return okBody({mode:32,pixels:"000000".repeat(256)});
      if(url==="/api/arcade"){
        commands.push(body);
        const st=body.action==="pause"?2:1;
        return okBody({status:"ok",simulated:true,source:"simulator",game_status:{active:true,game_id:1,state:st,service_id:"svc1",selection:1}});
      }
    }
  });
  const doc=env.context.document;
  const ui=env.elements;
  for(const id of ["marioContainer","fullscreenGamepadOverlay","arcadePauseBtn","calibrate","arcadeSearchInput","visionStart"])doc.getElementById(id);
  ui.marioContainer.contains=el=>el===rightBtn||el===ui.arcadePauseBtn||el===ui.marioContainer;
  ui.fullscreenGamepadOverlay.style={display:"none"};
  ui.arcadePauseBtn.tagName="BUTTON";ui.arcadePauseBtn.hasAttribute=()=>false;
  ui.calibrate.tagName="BUTTON";ui.calibrate.hasAttribute=()=>false;
  ui.arcadeSearchInput.tagName="INPUT";
  await turn();
  card.onclick({preventDefault(){}});await turn();
  await ui.marioStartBtn.onclick({preventDefault(){}});
  const keyEvt=key=>{
    let prevented=false;
    env.eventListeners["window:keydown"]({key,preventDefault(){prevented=true;}});
    return prevented;
  };
  const keyUp=key=>env.eventListeners["window:keyup"]({key,preventDefault(){}});

  // Clicking a directional pad button focuses it and allows keyboard movement.
  padListeners.pointerdown({pointerId:1,preventDefault(){}});
  padListeners.pointerup({pointerId:1,preventDefault(){}});
  await turn();
  assert.equal(doc.activeElement,rightBtn);
  commands.length=0;
  assert.equal(keyEvt("ArrowLeft"),true);
  await turn();
  assert.deepEqual(commands.map(c=>[c.action,c.down]),[["input",1]]);

  // Shifting focus to an INPUT before keyup must still release the held key (no sticky key),
  // while subsequent keys in INPUT/buttons/nav are NOT intercepted.
  doc.activeElement=ui.arcadeSearchInput;
  commands.length=0;
  keyUp("ArrowLeft");
  await turn();
  assert.deepEqual(commands.map(c=>[c.action,c.down]),[["input",0]]);
  commands.length=0;
  assert.equal(keyEvt("a"),false);
  keyUp("a");
  assert.equal(keyEvt(" "),false);
  assert.equal(keyEvt("Enter"),false);
  assert.deepEqual(commands,[]);

  // Non-pad buttons (navigation, pause, calibration) keep native Enter/Space/Arrow semantics.
  for(const el of [lights,ui.arcadePauseBtn,ui.calibrate]){
    doc.activeElement=el;
    for(const k of ["Enter"," ","ArrowDown"])assert.equal(keyEvt(k),false);
  }

  // Leaving interaction page releases held keys and stops hijacking Enter/Space/ArrowDown across 3 rounds.
  for(let round=0;round<3;round++){
    padListeners.pointerdown({pointerId:2+round,preventDefault(){}});
    padListeners.pointerup({pointerId:2+round,preventDefault(){}});
    await turn();
    assert.equal(keyEvt("ArrowRight"),true);
    await turn();
    commands.length=0;
    overview.onclick();
    await turn();
    // Leaving interaction must release down=0 and pause.
    assert.deepEqual(commands.map(c=>[c.action,c.down]),[["input",0],["pause",undefined]]);
    commands.length=0;
    doc.activeElement=lights;
    for(const k of ["Enter"," ","ArrowDown"])assert.equal(keyEvt(k),false);
    // Browser default activation still navigates. It must not send another
    // pause when changing between non-game pages or blurring those pages.
    lights.onclick();await turn();
    overview.onclick();await turn();
    env.eventListeners["window:blur"]();await turn();
    assert.deepEqual(commands,[]);
    games.onclick();await turn();
    await ui.arcadePauseBtn.onclick({preventDefault(){}});
  }

  // Do not intercept the calibration shortcut, even after a gamepad click.
  doc.activeElement=doc.body;
  for(const k of ["Enter"," ","ArrowDown"])assert.equal(keyEvt(k),false);
  ui.visionStart.tagName="BUTTON";
  const origHook=env.fetchHook;
  env.fetchHook=async(url,opts,body)=>{
    if(url==="/api/pro/status")return okBody({vision:{running:true,source:"camera",fresh:true,observation:{present:true,iris_x:0.5,iris_y:0.5}},music:{}});
    return origHook(url,opts,body);
  };
  await env.eventListeners["refreshStatus:click"]();
  await env.eventListeners["calibrate:click"]();
  doc.activeElement=rightBtn;
  commands.length=0;
  assert.equal(keyEvt(" "),false);
  assert.deepEqual(commands,[]);
  env.fetchHook=origHook;
});

test("ArcadeTransport distinguishes paused, detached, and error block reasons",async()=>{
  let fail=false;
  const t=new ArcadeTransport(async()=>{if(fail)throw Error("offline");return ok;});
  await t.suspend();
  assert.equal(t.blocked,true);assert.equal(t.blockReason,"paused");
  const pauseErr=await t.call("/api/arcade",{action:"heartbeat"}).catch(e=>e);
  assert.equal(pauseErr.code,"arcade_blocked");assert.equal(pauseErr.blockReason,"paused");

  await t.call("/api/arcade",{action:"resume"});
  assert.equal(t.blocked,false);assert.equal(t.blockReason,null);

  t.detach();
  assert.equal(t.blocked,true);assert.equal(t.blockReason,"detached");
  const detachErr=await t.call("/api/arcade",{action:"key",key:"a",down:true}).catch(e=>e);
  assert.equal(detachErr.blockReason,"detached");

  await t.call("/api/arcade",{action:"start"});
  fail=true;
  await assert.rejects(t.call("/api/arcade",{action:"heartbeat"}),/offline/);
  assert.equal(t.blocked,true);assert.equal(t.blockReason,"error");
  const netErr=await t.call("/api/arcade",{action:"heartbeat"}).catch(e=>e);
  assert.equal(netErr.blockReason,"error");
});

test("visibility hide/show separates pause/wait-resume/failure and restores source badge on resume",async()=>{
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const okBody=body=>({ok:true,status:200,json:async()=>body});
  for(const sim of [true,false]){
    const intervals=new Map(), calls=[];
    let failHeartbeat=false, gameState=0;
    const card={dataset:{arcadeId:"1"},classList:{toggle(){},remove(){}},setAttribute(){},removeAttribute(){}};
    const env=createEnvironment({
      hash:"#interaction",
      groups:{"[data-arcade-id]":[card]},
      setInterval:(fn,ms)=>{intervals.set(ms,fn);return ms;},
      clearInterval:ms=>intervals.delete(ms),
      fetchHook:async(url,opts,body)=>{
        if(url==="/api/status")return okBody({status:"online",is_connected:true,simulated:sim,arcade_service:"svc1"});
        if(url==="/api/pro/status")return okBody({vision:{running:false},music:{}});
        if(url==="/api/pro/frame")return okBody({mode:32,pixels:"000000".repeat(256)});
        if(url==="/api/arcade"){
          calls.push(body.action);
          if(body.action==="heartbeat"&&failHeartbeat)throw Error("network down");
          if(body.action==="start"||body.action==="resume")gameState=1;
          if(body.action==="pause")gameState=2;
          const src=sim?"simulator":"esp32_hardware";
          return okBody({status:"ok",simulated:sim,source:src,mode:32,game_status:{active:true,game_id:1,state:gameState,source:src,service_id:"svc1",selection:1}});
        }
      }
    });
    const ui=env.elements;
    await turn();
    card.onclick({preventDefault(){}});await turn();
    await ui.marioStartBtn.onclick({preventDefault(){}});
    const expectedBadge=sim?/离线演示/:/灯板已连接/;
    assert.match(ui.marioSyncBadge.textContent,expectedBadge);

    // Repeat hide -> show -> resume 3 rounds: no heartbeat sent on return, no false disconnect badge, source badge restores.
    for(let round=0;round<3;round++){
      calls.length=0;
      env.context.document.hidden=true;
      env.eventListeners["window:blur"]();
      env.eventListeners["document:visibilitychange"]();
      await turn();
      env.eventListeners["window:blur"]();
      await turn();
      assert.deepEqual(calls,["input","pause"]);
      assert.match(ui.marioSyncBadge.textContent,/等待恢复/);
      assert.doesNotMatch(ui.marioSyncBadge.textContent,/连接波动|通信失败/);

      calls.length=0;
      env.context.document.hidden=false;
      env.eventListeners["document:visibilitychange"]();
      await turn();
      // Auto-resume protection stays intact: no heartbeat sent, still waiting to resume.
      assert.deepEqual(calls,[]);
      assert.equal(intervals.has(300),false);
      assert.match(ui.marioSyncBadge.textContent,/等待恢复/);
      assert.doesNotMatch(ui.marioSyncBadge.textContent,/连接波动|通信失败/);

      // Manual resume restores running state, heartbeat, and source badge.
      await ui.arcadePauseBtn.onclick({preventDefault(){}});
      assert.equal(gameState,1);
      assert.ok(intervals.has(300));
      assert.match(ui.marioSyncBadge.textContent,expectedBadge);
      await intervals.get(300)();
      assert.match(ui.marioSyncBadge.textContent,expectedBadge);
    }

    // Explicit manual pause shows active pause distinct from wait-resume and failure.
    await ui.arcadePauseBtn.onclick({preventDefault(){}});
    assert.match(ui.marioSyncBadge.textContent,/已主动暂停/);
    await ui.arcadePauseBtn.onclick({preventDefault(){}});
    assert.match(ui.marioSyncBadge.textContent,expectedBadge);

    // Real heartbeat failure shows communication failure badge.
    failHeartbeat=true;
    await intervals.get(300)();
    assert.match(ui.marioSyncBadge.textContent,/通信失败/);
  }
});

test("same direction held by multiple sources only clears on the last release and resets on blur or navigation",async()=>{
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const okBody=body=>({ok:true,status:200,json:async()=>body});
  const commands=[];
  const button=dataset=>({dataset,tagName:"BUTTON",classList:{toggle(){},remove(){}},setAttribute(){},removeAttribute(){},hasAttribute:()=>false});
  const overview=button({page:"overview"}),games=button({page:"interaction"}),card=button({arcadeId:"20"});
  const padListeners={};
  const makePadBtn=(id,marioKey)=>{
    const btn={
      id,tagName:"BUTTON",dataset:{marioKey},style:{},
      classList:{add(){},remove(){}},setPointerCapture(){},
      hasAttribute:attr=>attr==="data-mario-key",
      addEventListener:(ev,fn)=>{(padListeners[marioKey]??={})[ev]=fn;},
    };
    return btn;
  };
  const upBtn=makePadBtn("marioKeyUp","up");
  const leftBtn=makePadBtn("marioKeyLeft","left");
  let env;
  upBtn.focus=()=>{env.context.document.activeElement=upBtn;};
  leftBtn.focus=()=>{env.context.document.activeElement=leftBtn;};
  env=createEnvironment({
    hash:"#interaction",
    groups:{"[data-page]":[overview,games],"[data-arcade-id]":[card],"[data-mario-id]":[],"[data-mario-key]":[upBtn,leftBtn]},
    fetchHook:async(url,opts,body)=>{
      if(url==="/api/status")return okBody({status:"online",is_connected:true,simulated:true,arcade_service:"svc1"});
      if(url==="/api/pro/status")return okBody({vision:{running:false,source:"none"},music:{}});
      if(url==="/api/pro/frame")return okBody({mode:32,pixels:"000000".repeat(256)});
      if(url==="/api/arcade"){
        commands.push(body);
        const st=body.action==="pause"?2:1;
        return okBody({status:"ok",simulated:true,source:"simulator",game_status:{active:true,game_id:20,state:st,service_id:"svc1",selection:1}});
      }
    }
  });
  const ui=env.elements;
  const doc=env.context.document;
  doc.getElementById("marioContainer");
  doc.getElementById("marioCanvas");
  ui.marioContainer.contains=el=>el===upBtn||el===leftBtn||el===ui.marioCanvas||el===ui.marioContainer;
  await turn();
  card.onclick({preventDefault(){}});await turn();
  await ui.marioStartBtn.onclick({preventDefault(){}});
  doc.activeElement=ui.marioCanvas;

  const keyDown=(key,code)=>env.eventListeners["window:keydown"]({key,code,preventDefault(){}});
  const keyUp=(key,code)=>env.eventListeners["window:keyup"]({key,code,preventDefault(){}});
  const inputs=()=>commands.filter(c=>c.action==="input").map(c=>c.down);

  // Up/Down + W/S (including Shift changing case while held via physical code)
  commands.length=0;
  keyDown("ArrowUp","ArrowUp");
  keyDown("w","KeyW");
  await turn();
  assert.deepEqual(inputs(),[4]);
  keyUp("ArrowUp","ArrowUp");
  await turn();
  assert.deepEqual(inputs(),[4]);
  keyUp("W","KeyW");
  await turn();
  assert.deepEqual(inputs(),[4,0]);

  commands.length=0;
  keyDown("s","KeyS");
  keyDown("ArrowDown","ArrowDown");
  await turn();
  assert.deepEqual(inputs(),[8]);
  keyUp("s","KeyS");
  await turn();
  assert.deepEqual(inputs(),[8]);
  keyUp("ArrowDown","ArrowDown");
  await turn();
  assert.deepEqual(inputs(),[8,0]);

  // Left/Right + A/D
  commands.length=0;
  keyDown("ArrowLeft");
  keyDown("a");
  await turn();
  assert.deepEqual(inputs(),[1]);
  keyUp("ArrowLeft");
  await turn();
  assert.deepEqual(inputs(),[1]);
  keyUp("a");
  await turn();
  assert.deepEqual(inputs(),[1,0]);

  commands.length=0;
  keyDown("d");
  keyDown("ArrowRight");
  await turn();
  assert.deepEqual(inputs(),[2]);
  keyUp("d");
  await turn();
  assert.deepEqual(inputs(),[2]);
  keyUp("ArrowRight");
  await turn();
  assert.deepEqual(inputs(),[2,0]);

  // Pointer + Keyboard overlap
  commands.length=0;
  padListeners.up.pointerdown({pointerId:11,preventDefault(){}});
  keyDown("ArrowUp","ArrowUp");
  await turn();
  assert.deepEqual(inputs(),[4]);
  padListeners.up.pointerup({pointerId:11,preventDefault(){}});
  await turn();
  assert.deepEqual(inputs(),[4]);
  keyUp("ArrowUp","ArrowUp");
  await turn();
  assert.deepEqual(inputs(),[4,0]);

  commands.length=0;
  keyDown("ArrowLeft","ArrowLeft");
  padListeners.left.pointerdown({pointerId:12,preventDefault(){}});
  await turn();
  assert.deepEqual(inputs(),[1]);
  keyUp("ArrowLeft","ArrowLeft");
  await turn();
  assert.deepEqual(inputs(),[1]);
  padListeners.left.pointerup({pointerId:12,preventDefault(){}});
  await turn();
  assert.deepEqual(inputs(),[1,0]);

  // Page switch and blur must clear all held sources without leaving stale counts
  for(const trigger of ["navigate","blur"]){
    commands.length=0;
    keyDown("ArrowUp","ArrowUp");
    keyDown("w","KeyW");
    padListeners.up.pointerdown({pointerId:20,preventDefault(){}});
    await turn();
    assert.deepEqual(inputs(),[4]);
    commands.length=0;
    if(trigger==="navigate")overview.onclick();
    else env.eventListeners["window:blur"]();
    await turn();
    assert.deepEqual(commands.map(c=>[c.action,c.down]),[["input",0],["pause",undefined]]);
    if(trigger==="navigate")games.onclick();
    await ui.arcadePauseBtn.onclick({preventDefault(){}});
    commands.length=0;
    // Late physical releases from before blur/navigation must be ignored, and fresh single-key press/release works cleanly.
    keyUp("ArrowUp","ArrowUp");
    keyUp("w","KeyW");
    padListeners.up.pointerup({pointerId:20,preventDefault(){}});
    await turn();
    assert.deepEqual(inputs(),[]);
    doc.activeElement=ui.marioCanvas;
    keyDown("w","KeyW");
    await turn();
    assert.deepEqual(inputs(),[4]);
    keyUp("w","KeyW");
    await turn();
    assert.deepEqual(inputs(),[4,0]);
  }
});

test("normal and full-screen HUD share complete five-state labels and fallback",async()=>{
  const {createEnvironment}=require("./test_phone_camera_requests.cjs");
  const button=dataset=>({dataset,classList:{toggle(){},remove(){}},setAttribute(){},removeAttribute(){}});
  const okBody=body=>({status:200,ok:true,json:async()=>body});
  const click={preventDefault(){}};
  const expected=[
    [0,"待机"],
    [1,"游戏中"],
    [2,"已暂停"],
    [3,"游戏结束"],
    [4,"通关胜利"],
  ];
  for(const gid of [1,101]){
    const card=button({arcadeId:String(gid)});
    const intervals=new Map();
    let currentState=0,score=120;
    const env=createEnvironment({
      hash:"#interaction",
      groups:{"[data-arcade-id]":[card]},
      setInterval:(fn,ms)=>{intervals.set(ms,fn);return ms;},
      clearInterval:ms=>intervals.delete(ms),
      fetchHook:async(url,opts,body)=>{
        if(url==="/api/status")return okBody({status:"online",is_connected:true});
        if(url==="/api/pro/status")return okBody({vision:{running:false},music:{}});
        if(url==="/api/pro/frame")return okBody({mode:32,pixels:"000000".repeat(256)});
        if(url!=="/api/arcade")return;
        if(body.action==="pause")currentState=2;
        if(body.action==="resume")currentState=1;
        if(body.action==="reset")currentState=0;
        const game={game_id:gid,active:true,state:currentState,score,lives:3};
        return okBody({status:"ok",source:"esp32_hardware",game_status:game,mode:32,hardware_reply:{mode:32,arcade:game}});
      }
    });
    await turn();
    card.onclick(click);await turn();
    const ui=env.elements;
    for(const [st,label] of expected){
      currentState=st;
      await intervals.get(300)();
      assert.equal(ui.marioStateTag.textContent,label,`gid=${gid} state=${st} normal`);
      assert.equal(ui.fsStateStat.textContent,label,`gid=${gid} state=${st} fullscreen`);
    }
    // Fallback for unknown state code and resume/reset regression from fullscreen controls.
    currentState=99;
    await intervals.get(300)();
    assert.equal(ui.marioStateTag.textContent,"待机");
    assert.equal(ui.fsStateStat.textContent,"待机");
    currentState=1;
    await intervals.get(300)();
    await ui.fsPauseBtn.onclick(click);
    assert.equal(ui.fsStateStat.textContent,"已暂停");
    await ui.fsPauseBtn.onclick(click);
    assert.equal(ui.fsStateStat.textContent,"游戏中");
    await ui.fsResetBtn.onclick(click);
    assert.equal(ui.fsStateStat.textContent,"待机");
  }
});
