const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const app = require("node:fs").readFileSync(
  require("node:path").join(__dirname, "../pc-agent-vision/web_app/app.js"), "utf8");

function panel() {
  const items = {}, calls = [], messages = [];
  const $ = id => items[id] ??= {
    dataset: {}, hasAttribute: () => false, classList: {toggle() {}},
    setAttribute(k, value) { this[k] = value; },
    addEventListener(k, fn) { this[k] = fn; },
    getBoundingClientRect: () => ({left: 0, width: 100}),
  };
  const state = {board: true, online: true};
  const context = {
    $, $$: () => [], state, document: {querySelector: $}, notice: s => messages.push(s),
    lastMusicError: "", lastPro: 0, lastGeneral: Date.now(), nativeMode: false,
    polling: false, pollTimer: 0, visionOperation: 0, phoneVisionEpoch: 0,
    libraryDirty: false, lastError: "", renderFrame() {}, clearTimeout() {}, setTimeout() {},
    api: async (path, data) => {
      if (path.endsWith("/status")) return {music: state.music};
      if (path.endsWith("/frame")) return {};
      calls.push(data);
      return {...state.music, paused: data.action === "pause", running: data.action === "resume"};
    },
  };
  function section(start, end) {
    const i = app.indexOf(start), j = app.indexOf(end, i);
    assert.ok(i >= 0 && j > i);
    return app.slice(i, j);
  }
  vm.runInNewContext([
    section("function bind(id,", "function markHardware("),
    section("const time = (s)", "async function loadLibrary("),
    section('for (const [id, action] of [', 'for (const id of ["musicOrder"'),
    section("async function poll()", "async function suspendPhoneVision"),
  ].join("\n"), context);
  const button = $("pauseResumeMusic");
  const click = () => button.click({currentTarget: button});
  context.updateMusic({running: true, duration: 10, seek_token: "one", voice_wake: false});
  return {context, state, calls, messages, click, button, progress: $("musicProgress")};
}

test("an older poll cannot undo a committed pause or suppress refresh", async () => {
  const {context, state, click, calls, button} = panel();
  const old = state.music, api = context.api;
  let release;
  context.api = (path, data) => path.endsWith("/status")
    ? new Promise(resolve => { release = () => resolve({music: old}); }) : api(path, data);
  const poll = context.poll();
  await click();
  release();
  await poll;
  assert.equal(context.lastPro, 0);
  assert.equal(button["aria-label"], "继续播放");
  assert.equal(state.music.paused, true);
  await click();
  await click();
  assert.deepEqual(calls.map(x => x.action), ["pause", "resume", "pause"]);
});

test("a refused command cannot advertise success or repeat before refresh", async () => {
  const {context, messages, click, button} = panel();
  const api = context.api;
  context.api = async () => { throw Error("503 未确认"); };
  await click();
  assert.deepEqual(messages, ["503 未确认"]);
  assert.ok(button.disabled);
  context.api = api;
  await context.poll();
  assert.equal(button.disabled, false);
});

test("one gesture has one source, with explicit feedback on a lost snapshot", async () => {
  const {context, progress, calls, messages} = panel();
  const e = {pointerId: 1, clientX: 60};
  for (const snapshot of [{transitioning: true, duration: 0}, {duration: 4, seek_token: "two"}]) {
    context.updateMusic({duration: 10, seek_token: "one", running: true});
    progress.pointerdown(e);
    context.updateMusic(snapshot);
    await progress.pointerup(e);
    assert.equal(calls.length, 0);
    assert.match(messages.at(-1), /定位未执行/);
  }
  context.updateMusic({duration: 10, seek_token: "one", paused: true});
  progress.pointerdown(e);
  await progress.pointerup(e);
  await progress.pointerup(e);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].position, 6);
  assert.equal(calls[0].seek_token, "one");
});

test("overlapping writes wait for a fresh snapshot and do not restore an old button", async () => {
  const {context, click, button, messages} = panel();
  const api = context.api;
  let release;
  context.api = () => new Promise(resolve => { release = resolve; });
  const pause = click();
  assert.ok(button.disabled);
  await context.musicChange(async () => ({running: false, paused: false}));
  release({running: false, paused: true});
  await pause;
  assert.ok(button.disabled);
  assert.deepEqual(messages, []);
  context.api = api;
  await context.poll();
  assert.equal(button.disabled, false);
  assert.equal(button["aria-label"], "暂停音乐");
});

test("capture loss and reconnection retire stale wake prompts on both pages", () => {
  const {context, state} = panel();
  const render = (available) => context.updateMusic({
    running: true, voice_wake: available, wake_available: available,
  });
  for (const [confirmed, retrying] of [[true, false], [false, false], [true, true]]) {
    state.controlRetrying = retrying;
    render(confirmed);
    for (const id of ["voiceState", "musicVoiceHint"])
      assert.equal(context.$(id).textContent.includes("助手"), confirmed && !retrying);
  }
});

test("pointer cancellation restores the committed value and sends no seek", async () => {
  const {context, progress, calls, messages} = panel();
  context.updateMusic({duration: 10, position: 3, seek_token: "one", running: true});
  const e = {pointerId: 1, clientX: 60};
  progress.pointerdown(e);
  progress.pointercancel(e);
  await progress.pointerup(e);
  assert.equal(progress.value, 3);
  assert.equal(calls.length, 0);
  assert.equal(messages.length, 0);
});

test("a published catalog change retires the old page, even at equal counts", async () => {
  const {context, state} = panel();
  const snapshot = revision => ({library: {catalog_revision: revision, count: 35}});
  let cleared = 0;
  context.$("libraryTracks").replaceChildren = () => cleared++;
  state.libraryRequest = 3;
  state.libraryOffset = 30;
  state.libraryQuery = "abc";
  state.catalogRevision = "A";
  context.updateMusic(snapshot("A"));
  assert.equal(context.libraryDirty, false);
  assert.equal(state.libraryOffset, 30);
  context.updateMusic({transitioning: true, library: {}});
  assert.equal(context.libraryDirty, false);
  context.updateMusic(snapshot("B"));
  assert.equal(context.libraryDirty, true);
  assert.equal(state.libraryOffset, 0);
  assert.equal(state.libraryQuery, "abc");
  assert.equal(state.libraryRequest, 4);
  assert.equal(cleared, 1);
  context.libraryDirty = false;
  context.updateMusic(snapshot("B"));
  assert.equal(context.libraryDirty, false);
});

test("a late response cannot repopulate a retired page or keep an old offset", async () => {
  const {context, state} = panel();
  const table = context.$("libraryTracks");
  let rows = [], release;
  table.replaceChildren = () => { rows = []; };
  table.append = node => rows.push(node);
  context.document.createElement = () => ({dataset: {}, append() {}, setAttribute() {},
    classList: {toggle() {}}});
  context.URLSearchParams = URLSearchParams;
  vm.runInNewContext(app.slice(app.indexOf("async function loadLibrary("),
    app.indexOf('$("librarySearchForm").onsubmit')), context);
  Object.assign(state, {catalogRevision: "A", libraryOffset: 30, libraryQuery: "Song", libraryRequest: 0});
  context.api = () => new Promise(resolve => { release = resolve; });
  const pending = context.loadLibrary();
  context.updateMusic({library: {count: 1, catalog_revision: "B"}});
  release({catalog_revision: "A", count: 40, items: [{id: "old"}]});
  await pending;
  assert.equal(rows.length, 0);
  assert.equal(state.catalogRevision, "B");
  // A page request can learn of a switch before the next status poll.
  state.libraryOffset = 30;
  const offsets = [];
  context.api = async path => {
    const q = new URL(path, "http://localhost/").searchParams;
    offsets.push(q.get("offset"));
    assert.equal(q.get("q"), "Song");
    return {catalog_revision: "C", count: 1, total: 1,
      items: q.get("offset") === "0" ? [{id: "new", title: "Song"}] : []};
  };
  await context.loadLibrary();
  assert.deepEqual(offsets, ["30", "0"]);
  assert.equal(rows[0].dataset.track, "new");
  assert.equal(context.$("libraryPageState").textContent, "匹配 1 首 · 1–1");
});
