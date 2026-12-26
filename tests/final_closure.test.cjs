"use strict";
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {DeviceHealth,nativeExchange}=require('../pc-agent-vision/web_app/arcade_transport.js');
test('old Mario URLs redirect to the same formal card on both HTTP and APK file paths',()=>{
  const vm=require('node:vm'),fs=require('node:fs');
  const script=fs.readFileSync(require('node:path').join(__dirname,'../pc-agent-vision/web_app/pro.js'),'utf8');
  for(const url of ['http://127.0.0.1:8081/mario_controller.html','file:///android_asset/www/mario_controller.html','file:///android_asset/www/pro.html#mario']) {
    const at=new URL(url);let redirect;
    vm.runInNewContext(script,{location:{pathname:at.pathname,hash:at.hash,replace:value=>redirect=new URL(value,at).href}});
    assert.ok(redirect.endsWith('/index.html#mario'),redirect);
  }
});
test('only consecutive control failures can mark a known device offline; recovery is explicit health',()=>{
  const h=new DeviceHealth(),ok={is_connected:true,simulated:false};
  assert.equal(h.observe(ok,1000),ok);
  assert.equal(h.observe(null,5000).control_retrying,true);
  assert.equal(h.observe({is_connected:false},9000).is_connected,true);
  assert.equal(h.observe({is_connected:false},13000).is_connected,false);
  assert.equal(h.observe(ok,15000).is_connected,true);
  assert.equal(h.failures,0);
});
test('compact native frames preserve all 768 RGB bytes and require exact encoding',async()=>{
  const data=Buffer.from(Array.from({length:768},(_,i)=>i%256));let command;
  const bridge={sendUdpAsync:(raw,to,retries,id)=>{
    command=JSON.parse(JSON.parse(raw).command);
    globalThis.__amadeusUdpCallbacks[id](JSON.stringify({request_id:id,status:'ok',mode:32,pixels_b64:data.toString('base64')}));
  }};
  const r=await nativeExchange(bridge)({cmd:'frame'},'test_compact',{timeout:450,retries:0});
  assert.equal(command.encoding,'base64');assert.equal(r.pixels,data.toString('hex'));
  bridge.sendUdpAsync=(_,to,retries,id)=>globalThis.__amadeusUdpCallbacks[id](JSON.stringify({request_id:id,status:'ok',pixels_b64:'A'.repeat(1023)+'!'}));
  await assert.rejects(nativeExchange(bridge)({cmd:'frame'},'bad_frame',{timeout:450,retries:0}),/不完整/);
});

test('music visual follows playback on reload, locks while paused and reverts rejected changes', async () => {
  const vm = require('node:vm');
  const source = require('node:fs').readFileSync(
    require('node:path').join(__dirname, '../pc-agent-vision/web_app/app.js'), 'utf8');
  const visual = {value: 'fluid'}, elements = {musicVisual: visual}, requests = [];
  const $ = id => elements[id] ??= {classList: {toggle() {}}, setAttribute() {}};
  const context = {
    $, $$: () => [], state: {board: true}, time: () => '', lastMusicError: '', lastPro: 1,
    document: {querySelector: $}, notice() {},
    async api(path, data) { requests.push([path, data.mode]); throw Error('mode rejected'); },
  };
  const render = vm.runInNewContext('(' + source.slice(
    source.indexOf('function updateMusic('), source.indexOf('async function loadLibrary(')) + ')', context);
  vm.runInNewContext(source.slice(source.indexOf('$("musicVisual").onchange'),
    source.indexOf('bind("playUrl"')), context);
  render({running: true, visual_fluid: false});
  assert.equal(visual.value, 'spectrum');
  render({paused: true, visual_fluid: false});
  assert.equal(visual.disabled, true);
  await visual.onchange();
  assert.equal(requests.length, 0);
  render({running: true, visual_fluid: false});
  assert.equal(visual.disabled, false);
  visual.value = 'fluid';
  await visual.onchange();
  assert.deepEqual(requests, [['/api/mode', 30]]);
  assert.equal(visual.value, 'spectrum');
  render({running: true, visual_fluid: true});
  assert.equal(visual.value, 'fluid');
  visual.value = 'spectrum';
  render({running: false, paused: false, visual_fluid: true});
  assert.equal(visual.value, 'spectrum'); // Idle selection belongs to the next track.
});

test('music gain follows the configured value without rounding to a nearby preset', () => {
  const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
  const web = path.join(__dirname, '../pc-agent-vision/web_app');
  const source = fs.readFileSync(path.join(web, 'app.js'), 'utf8');
  const html = fs.readFileSync(path.join(web, 'index.html'), 'utf8');
  const select = html.match(/<select id="musicBoost">([\s\S]*?)<\/select>/)[1];
  const options = Array.from(select.matchAll(/<option value="([^"]+)"([^>]*)>/g),
    ([, value, attrs]) => ({value, selected: attrs.includes('selected'), dataset: {}}));
  const presets = options.length;
  const boost = {
    options, value: options.find(o => o.selected).value,
    querySelector: () => options.find(o => o.dataset.custom),
    appendChild: option => {
      options.push(option);
      option.remove = () => options.splice(options.indexOf(option), 1);
    },
  };
  const elements = {musicBoost: boost};
  const $ = id => elements[id] ??= {classList: {toggle() {}}, setAttribute() {}};
  const context = {
    $, $$: () => [], state: {board: true}, time: () => '', lastMusicError: '',
    document: {querySelector: $, createElement: () => ({dataset: {}})},
  };
  const render = vm.runInNewContext('(' + source.slice(
    source.indexOf('function updateMusic('), source.indexOf('async function loadLibrary(')) + ')', context);
  assert.equal(+boost.value, 0.20);
  for (const gain of [0.5, 0.20, 0.205, 0.34, 5, 0.25]) {
    render({gain});
    assert.equal(+boost.value, gain);
    assert.equal(options.length, presets + Number([0.205, 0.34, 5].includes(gain)));
  }
});
