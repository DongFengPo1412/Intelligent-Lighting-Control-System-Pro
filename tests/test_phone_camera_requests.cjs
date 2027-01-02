const fs = require('fs');
const vm = require('vm');
const path = require('path');
const assert = require('assert');

const ROOT = path.resolve(__dirname, '..');
const codeTransport = fs.readFileSync(path.join(ROOT, 'pc-agent-vision/web_app/arcade_transport.js'), 'utf8');
const codePaired = fs.readFileSync(path.join(ROOT, 'pc-agent-vision/web_app/paired_http.js'), 'utf8');
const codeApp = fs.readFileSync(path.join(ROOT, 'pc-agent-vision/web_app/app.js'), 'utf8');

function createEnvironment(options = {}) {
  const elements = {};
  const capturedRequests = [];
  const eventListeners = {};
  const envObj = { elements, capturedRequests, eventListeners, fetchHook: options.fetchHook || null };

  function getEl(id) {
    if (!elements[id]) {
      elements[id] = {
        id,
        value: id === 'cameraSource' ? (options.cameraSource || 'phone') : (id === 'visionMode' ? 'pet' : '0'),
        style: { setProperty: () => {} },
        getContext: () => ({
          fillRect: () => {},
          clearRect: () => {},
          beginPath: () => {},
          arc: () => {},
          fill: () => {},
          stroke: () => {},
          drawImage: () => {},
          getImageData: () => ({ data: new Uint8Array(256 * 4) }),
          putImageData: () => {},
        }),
        appendChild: () => {},
        append: () => {},
        replaceChildren: () => {},
        querySelectorAll: () => [],
        querySelector: () => null,
        classList: { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false },
        setAttribute: () => {},
        removeAttribute: () => {},
        hasAttribute: () => false,
        dataset: {},
        textContent: '',
        disabled: false,
        play: () => Promise.resolve(),
        pause: () => {},
        addEventListener: (event, fn) => {
          eventListeners[id + ':' + event] = (e = {}) => fn({ currentTarget: elements[id], preventDefault: () => {}, ...e });
        },
        removeEventListener: () => {},
      };
    }
    return elements[id];
  }

  const proto = options.protocol || 'http:';
  const host = options.host || 'localhost:8080';
  const hostname = options.hostname || host.split(':')[0];
  const origin = `${proto}//${host}`;

  const mockWindow = {
    crypto: require("node:crypto").webcrypto,
    addEventListener: (event, fn) => { eventListeners['window:' + event] = fn; },
    removeEventListener: () => {},
    dispatchEvent: () => true,
    scrollTo: () => {},
    isSecureContext: options.isSecureContext !== undefined ? options.isSecureContext : (proto === 'https:' || hostname === 'localhost' || hostname === '127.0.0.1'),
    location: {
      hash: options.hash || '',
      search: '',
      protocol: proto,
      host: host,
      hostname: hostname,
      origin: origin,
      pathname: '/',
    },
    history: { replaceState: () => {}, pushState: () => {} },
    localStorage: { getItem: () => 'test_token', setItem: () => {} },
    sessionStorage: options.sessionStorage || { getItem: () => 'test_token', setItem: () => {} },
    performance: { getEntriesByType: () => [{ type: options.navigation || "navigate" }] },
    setTimeout: options.setTimeout || ((fn, ms) => 1),
    clearTimeout: () => {},
    setInterval: options.setInterval || ((fn, ms) => 1),
    clearInterval: options.clearInterval || (() => {}),
    fetch: async (url, opts = {}) => {
      const body = opts.body ? JSON.parse(opts.body) : {};
      capturedRequests.push({ url, method: opts.method || 'GET', body });
      if (envObj.fetchHook) {
        const hookRes = await envObj.fetchHook(url, opts, body);
        if (hookRes !== undefined) return hookRes;
      }
      if (url.includes('/api/pro/vision')) {
        if (body.enabled === true) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              running: true,
              source: body.source,
              mode: body.mode,
              session_id: options.nextSessionId || 'remote_sess_999'
            })
          };
        } else {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              running: false,
              source: 'none',
              session_id: null
            })
          };
        }
      }
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }), text: async () => 'ok' };
    },
    navigator: {
      userAgent: 'test-agent',
      mediaDevices: options.mediaDevices !== undefined ? options.mediaDevices : {
        getUserMedia: async () => {
          if (options.userMediaThrows) throw new Error(options.userMediaThrows);
          return {
            getTracks: () => [{ stop: () => {} }],
          };
        }
      }
    },
    AmadeusNative: options.AmadeusNative !== undefined ? options.AmadeusNative : null,
    console: console,
  };

  const mockDoc = {
    body: getEl('body'),
    getElementById: (id) => getEl(id),
    addEventListener: (event, fn) => { eventListeners['document:' + event] = fn; },
    removeEventListener: () => {},
    createElement: () => getEl('canvas'),
    querySelectorAll: key => options.groups?.[key] || [],
    querySelector: key => key === '.music-player' ? getEl('music-player') : null,
    hidden: false,
  };

  mockWindow.document = mockDoc;
  mockWindow.window = mockWindow;

  const context = {
    ...mockWindow,
    WebSocket: class { close() {} },
    URL: global.URL,
    URLSearchParams: global.URLSearchParams,
    AbortController: global.AbortController,
    Event: class Event { constructor(type) { this.type = type; } },
    CustomEvent: class CustomEvent { constructor(type, detail) { this.type = type; this.detail = detail; } },
  };

  vm.runInNewContext(codeTransport, context);
  if (context.window.ArcadeTransport) context.ArcadeTransport = context.window.ArcadeTransport;
  if (context.window.DeviceHealth) context.DeviceHealth = context.window.DeviceHealth;
  vm.runInNewContext(codePaired, context);
  vm.runInNewContext(codeApp, context);

  envObj.context = context;
  return envObj;
}

async function runTests() {
  console.log("=== Running Phone Camera Request Lifecycle Tests ===");

  // 1. Phone Camera Normal Start -> Stop Button Click
  {
    console.log("Test 1: Normal Phone Camera Start and Stop Button Click...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_001',
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    const visionStopBtn = env.eventListeners['visionStop:click'];
    assert(visionStartBtn, "visionStart:click listener must exist");
    assert(visionStopBtn, "visionStop:click listener must exist");

    await visionStartBtn({ preventDefault: () => {} });
    const startReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(startReqs.length, 1, "Only 1 start request to /api/pro/vision");
    assert.strictEqual(startReqs[0].body.enabled, true);
    assert.strictEqual(startReqs[0].body.source, 'remote');

    // Click stop button
    env.capturedRequests.length = 0; // reset capture
    await visionStopBtn({ preventDefault: () => {} });
    const stopReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));

    // MUST send exactly 1 stop request with session_id, and MUST NOT send global stop!
    assert.strictEqual(stopReqs.length, 1, "Stopping phone camera must send exactly 1 request to /api/pro/vision");
    assert.strictEqual(stopReqs[0].body.enabled, false);
    assert.strictEqual(stopReqs[0].body.source, 'remote');
    assert.strictEqual(stopReqs[0].body.session_id, 'sess_phone_001', "Must specify session_id");

    const globalStops = stopReqs.filter(r => r.body.enabled === false && !r.body.session_id);
    assert.strictEqual(globalStops.length, 0, "No global stop request must be sent!");
    assert.strictEqual(env.elements['visionBadge'].textContent, '未启用', "Badge must show '未启用' on successful stop");
    console.log("  -> PASS: Exactly 1 stop request with session_id sent; 0 global stops.");
  }

  // 2. Native Camera Start Failure (Permission Denied / Failure)
  {
    console.log("Test 2: Native Android Camera startFrontCamera returns false...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_native_fail',
      AmadeusNative: {
        hasNativeCamera: () => true,
        startFrontCamera: () => false, // fails
        stopFrontCamera: () => {},
      }
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    await visionStartBtn({ preventDefault: () => {} });

    const reqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(reqs.length, 2, "Must have 1 start request and 1 rollback stop request");
    assert.strictEqual(reqs[0].body.enabled, true);
    assert.strictEqual(reqs[1].body.enabled, false);
    assert.strictEqual(reqs[1].body.source, 'remote');
    assert.strictEqual(reqs[1].body.session_id, 'sess_phone_native_fail');

    const globalStops = reqs.filter(r => r.body.enabled === false && !r.body.session_id);
    assert.strictEqual(globalStops.length, 0, "No global stop request sent during native failure rollback");
    console.log("  -> PASS: Session safely revoked on native camera failure without global stop.");
  }

  // 3. WebRTC Permission Denied (NotAllowedError)
  {
    console.log("Test 3: WebRTC getUserMedia permission denied...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_webrtc_denied',
      userMediaThrows: 'NotAllowedError: Permission denied',
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    await visionStartBtn({ preventDefault: () => {} });

    const reqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(reqs.length, 2, "Must have 1 start request and 1 rollback stop request");
    assert.strictEqual(reqs[0].body.enabled, true);
    assert.strictEqual(reqs[1].body.enabled, false);
    assert.strictEqual(reqs[1].body.source, 'remote');
    assert.strictEqual(reqs[1].body.session_id, 'sess_phone_webrtc_denied');

    const globalStops = reqs.filter(r => r.body.enabled === false && !r.body.session_id);
    assert.strictEqual(globalStops.length, 0, "No global stop request sent during permission denial");
    console.log("  -> PASS: Session safely revoked on getUserMedia denial without global stop.");
  }

  // 4. Missing WebRTC Environment
  {
    console.log("Test 4: Missing WebRTC environment (navigator.mediaDevices missing)...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_missing_webrtc',
      mediaDevices: null,
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    await visionStartBtn({ preventDefault: () => {} });

    const reqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(reqs.length, 2, "Must have 1 start request and 1 rollback stop request");
    assert.strictEqual(reqs[0].body.enabled, true);
    assert.strictEqual(reqs[1].body.enabled, false);
    assert.strictEqual(reqs[1].body.source, 'remote');
    assert.strictEqual(reqs[1].body.session_id, 'sess_phone_missing_webrtc');

    const globalStops = reqs.filter(r => r.body.enabled === false && !r.body.session_id);
    assert.strictEqual(globalStops.length, 0, "No global stop request sent when WebRTC is missing");
    console.log("  -> PASS: Session safely revoked when WebRTC is missing without global stop.");
  }

  // 5. PC Camera Started -> Dropdown changed to phone -> Stop Button Click
  {
    console.log("Test 5: PC Camera Started -> cameraSource changed to phone -> Stop Button Click...");
    const env = createEnvironment({
      cameraSource: 'pc', nextSessionId: 'pc-5',
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    const visionStopBtn = env.eventListeners['visionStop:click'];
    assert(visionStartBtn, "visionStart:click listener must exist");
    assert(visionStopBtn, "visionStop:click listener must exist");

    // 1) Start PC Camera
    await visionStartBtn({ preventDefault: () => {} });
    const startReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(startReqs.length, 1, "Must send 1 start request for PC camera");
    assert.strictEqual(startReqs[0].body.enabled, true);
    assert.strictEqual(startReqs[0].body.source, 'camera');
    assert.strictEqual(env.elements['visionBadge'].textContent, '运行中', "Badge must show '运行中'");

    // 2) Change dropdown selection to phone
    env.elements['cameraSource'].value = 'phone';

    // 3) Click stop button
    env.capturedRequests.length = 0; // reset capture
    await visionStopBtn({ preventDefault: () => {} });

    // 4) Assert PC stop request is sent and UI updated to '未启用'
    const stopReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(stopReqs.length, 1, "Must send exactly 1 stop request for PC camera");
    assert.strictEqual(stopReqs[0].body.enabled, false);
    assert.strictEqual(stopReqs[0].body.source, 'camera', "Must send source: camera");
    assert.strictEqual(stopReqs[0].body.session_id, 'pc-5', "PC stop must target its own session");

    assert.strictEqual(env.elements['visionBadge'].textContent, '未启用', "Badge must be updated to '未启用' after backend confirmation");
    console.log("  -> PASS: Changing dropdown to phone did not misroute stop request; PC camera stopped cleanly and badge shows '未启用'.");
  }

  // 6. Network error during phone stop -> notice "停止未确认" -> retry retains session_id without falling back to PC
  {
    console.log("Test 6: Phone stop network outage -> notice '停止未确认' -> retry retains session_id without falling back to PC...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_net_outage',
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    const visionStopBtn = env.eventListeners['visionStop:click'];

    // Start phone camera
    await visionStartBtn({ preventDefault: () => {} });
    assert.strictEqual(env.elements['visionBadge'].textContent, '运行中');

    // Simulate network error on stop
    env.capturedRequests.length = 0;
    env.fetchHook = async (url, opts, body) => {
      if (url.includes('/api/pro/vision') && body.enabled === false) {
        throw new TypeError('Failed to fetch (network down)');
      }
    };

    // Click stop button during network outage
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Notice displays "停止未确认", badge shows "停止未确认"
    assert(env.elements['toast'].textContent.includes('停止未确认'), "Toast must indicate '停止未确认'");
    assert.strictEqual(env.elements['visionBadge'].textContent, '停止未确认', "Badge must show '停止未确认'");

    // Network recovers
    env.fetchHook = null;
    env.capturedRequests.length = 0;

    // Click stop button again (Retry)
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Retry request MUST be targeted remote stop with original session_id!
    const retryReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(retryReqs.length, 1, "Must send exactly 1 stop request on retry");
    assert.strictEqual(retryReqs[0].body.enabled, false);
    assert.strictEqual(retryReqs[0].body.source, 'remote', "Retry MUST NOT fall back to source: camera");
    assert.strictEqual(retryReqs[0].body.session_id, 'sess_phone_net_outage', "Retry MUST use preserved session_id");
    assert.strictEqual(env.elements['visionBadge'].textContent, '未启用', "Badge must update to '未启用' upon backend confirmation");
    console.log("  -> PASS: Network outage properly handled: notice shown, session_id preserved, retry remained remote stop.");
  }

  // 7. Backend returns HTTP 200 with running: true on stop -> retry retains session_id
  {
    console.log("Test 7: Phone stop returns HTTP 200 running: true -> badge shows '运行中' -> retry retains session_id without falling back to PC...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_still_running',
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    const visionStopBtn = env.eventListeners['visionStop:click'];

    // Start phone camera
    await visionStartBtn({ preventDefault: () => {} });
    assert.strictEqual(env.elements['visionBadge'].textContent, '运行中');

    // Backend returns running: true on stop
    env.capturedRequests.length = 0;
    env.fetchHook = async (url, opts, body) => {
      if (url.includes('/api/pro/vision') && body.enabled === false) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            running: true,
            source: 'remote',
            mode: 'pet',
            session_id: 'sess_phone_still_running'
          })
        };
      }
    };

    // Click stop button
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Badge shows actual state '运行中', notice indicates '停止未确认'
    assert.strictEqual(env.elements['visionBadge'].textContent, '运行中', "Badge must show actual state '运行中'");
    assert(env.elements['toast'].textContent.includes('停止未确认'), "Toast must indicate '停止未确认'");

    // Backend stop now succeeds (running: false)
    env.fetchHook = null;
    env.capturedRequests.length = 0;

    // Click stop button again (Retry)
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Retry request MUST be targeted remote stop with original session_id!
    const retryReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(retryReqs.length, 1, "Must send exactly 1 stop request on retry");
    assert.strictEqual(retryReqs[0].body.enabled, false);
    assert.strictEqual(retryReqs[0].body.source, 'remote', "Retry MUST NOT fall back to source: camera");
    assert.strictEqual(retryReqs[0].body.session_id, 'sess_phone_still_running', "Retry MUST use preserved session_id");
    assert.strictEqual(env.elements['visionBadge'].textContent, '未启用', "Badge must update to '未启用' upon backend confirmation");
    console.log("  -> PASS: Backend still running properly handled: actual state displayed, session_id preserved, retry remained remote stop.");
  }

  // 8. Permission Denied and Rollback Network Outage -> Retry
  {
    console.log("Test 8: Permission denied and rollback stop network outage -> retry retains session_id without falling back to PC...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_rollback_net_fail',
      userMediaThrows: 'NotAllowedError: Permission denied',
    });

    // Simulate network error during rollback stop
    env.fetchHook = async (url, opts, body) => {
      if (url.includes('/api/pro/vision') && body.enabled === false) {
        throw new TypeError('Failed to fetch (rollback network down)');
      }
    };

    const visionStartBtn = env.eventListeners['visionStart:click'];
    const visionStopBtn = env.eventListeners['visionStop:click'];

    // Start fails with permission denied and rollback fails with network outage
    await visionStartBtn({ preventDefault: () => {} });

    // Assert: Badge indicates "停止未确认" because rollback stop could not be confirmed
    assert.strictEqual(env.elements['visionBadge'].textContent, '停止未确认');

    // Network recovers
    env.fetchHook = null;
    env.capturedRequests.length = 0;

    // User clicks stop to retry stopping the session
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Retry request MUST be targeted remote stop with original session_id!
    const retryReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(retryReqs.length, 1, "Must send exactly 1 stop request on retry");
    assert.strictEqual(retryReqs[0].body.enabled, false);
    assert.strictEqual(retryReqs[0].body.source, 'remote', "Retry MUST NOT fall back to source: camera");
    assert.strictEqual(retryReqs[0].body.session_id, 'sess_rollback_net_fail', "Retry MUST use preserved session_id");
    assert.strictEqual(env.elements['visionBadge'].textContent, '未启用', "Badge must update to '未启用' upon backend confirmation");
    console.log("  -> PASS: Permission denied with rollback network outage properly handled: session_id preserved, retry remained remote stop.");
  }

  // 9. HTTP 200 but missing 'running' field -> Retry
  {
    console.log("Test 9: Phone stop returns HTTP 200 without 'running' field -> notice '停止未确认' -> retry retains session_id without falling back to PC...");
    const env = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_phone_missing_running_field',
    });

    const visionStartBtn = env.eventListeners['visionStart:click'];
    const visionStopBtn = env.eventListeners['visionStop:click'];

    // Start phone camera
    await visionStartBtn({ preventDefault: () => {} });
    assert.strictEqual(env.elements['visionBadge'].textContent, '运行中');

    // Backend returns HTTP 200 with {} (missing running)
    env.capturedRequests.length = 0;
    env.fetchHook = async (url, opts, body) => {
      if (url.includes('/api/pro/vision') && body.enabled === false) {
        return {
          ok: true,
          status: 200,
          json: async () => ({})
        };
      }
    };

    // Click stop button
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Badge shows "停止未确认", notice indicates "停止未确认"
    assert.strictEqual(env.elements['visionBadge'].textContent, '停止未确认', "Badge must show '停止未确认' when running field is missing");
    assert(env.elements['toast'].textContent.includes('停止未确认'), "Toast must indicate '停止未确认'");

    // Backend stop now returns explicit running: false
    env.fetchHook = null;
    env.capturedRequests.length = 0;

    // Click stop button again (Retry)
    await visionStopBtn({ preventDefault: () => {} });

    // Assert: Retry request MUST be targeted remote stop with original session_id!
    const retryReqs = env.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(retryReqs.length, 1, "Must send exactly 1 stop request on retry");
    assert.strictEqual(retryReqs[0].body.enabled, false);
    assert.strictEqual(retryReqs[0].body.source, 'remote', "Retry MUST NOT fall back to source: camera");
    assert.strictEqual(retryReqs[0].body.session_id, 'sess_phone_missing_running_field', "Retry MUST use preserved session_id");
    assert.strictEqual(env.elements['visionBadge'].textContent, '未启用', "Badge must update to '未启用' upon backend confirmation");
    console.log("  -> PASS: Missing running field properly handled: unconfirmed state displayed, session_id preserved, retry remained remote stop.");
  }

  // 10. HTTP non-localhost insecure context rejected & rolled back vs HTTPS secure context accepted
  {
    console.log("Test 10: HTTP non-localhost rejected vs HTTPS secure context accepted...");
    const httpEnv = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_http_lan_insecure',
      protocol: 'http:',
      host: '192.168.43.10:8080',
      isSecureContext: false,
    });
    await httpEnv.eventListeners['visionStart:click']({ preventDefault: () => {} });
    const httpReqs = httpEnv.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(httpReqs.length, 2, "HTTP non-localhost must trigger start + targeted rollback stop");
    assert.strictEqual(httpReqs[1].body.enabled, false);
    assert.strictEqual(httpReqs[1].body.session_id, 'sess_http_lan_insecure');

    const httpsEnv = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_https_secure',
      protocol: 'https:',
      host: '192.168.43.10:8443',
      isSecureContext: true,
    });
    await httpsEnv.eventListeners['visionStart:click']({ preventDefault: () => {} });
    const httpsReqs = httpsEnv.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(httpsReqs.length, 1, "HTTPS secure context must succeed with 1 start request");
    assert.strictEqual(httpsEnv.elements['visionBadge'].textContent, '运行中');
    console.log("  -> PASS: Non-localhost HTTP safely rejected & rolled back; HTTPS accepted.");
  }

  // 11. Async Native requestFrontCamera lifecycle + stale session callback isolation + honest device ACK semantics
  {
    console.log("Test 11: Async requestFrontCamera lifecycle, epoch isolation & honest device ACK semantics...");
    const asyncEnv = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_async_002',
      AmadeusNative: {
        hasNativeCamera: () => true,
        requestFrontCamera: (reqId, uploadUrl, mode, visionToken) => {
          asyncEnv._lastReq = { reqId, uploadUrl, mode, visionToken };
          // Simulate UI-thread async approval on next microtask
          Promise.resolve().then(() => {
            asyncEnv.context.window.onNativeCameraStatus({
              request_id: reqId,
              status: 'started',
              state: 'camera_opened',
              session_id: 'sess_async_002',
              epoch: 42,
            });
          });
          return JSON.stringify({ status: 'pending', request_id: reqId });
        },
        stopFrontCamera: () => {},
      },
    });
    await asyncEnv.eventListeners['visionStart:click']({ preventDefault: () => {} });
    assert.strictEqual(asyncEnv.elements['visionBadge'].textContent, '运行中');
    assert(asyncEnv._lastReq.uploadUrl.includes('session_id=sess_async_002'));

    // Stale frame/observation from older session/epoch MUST be ignored
    asyncEnv.elements['phoneCameraImg'].src = '';
    asyncEnv.context.window.onNativeCameraFrame('U1RBTEU=', 'sess_old_001', 41);
    assert.strictEqual(asyncEnv.elements['phoneCameraImg'].src, '', "Stale session frame must be ignored");

    // Current session/epoch frame updates preview honestly
    asyncEnv.context.window.onNativeCameraFrame('TkVX', 'sess_async_002', 42);
    assert.strictEqual(asyncEnv.elements['phoneCameraImg'].src, 'data:image/jpeg;base64,TkVX');

    // Observation where ESP32 has NOT acknowledged command vs acknowledged command
    asyncEnv.context.window.onNativeCameraObservation({
      upload_accepted: true,
      observation_fresh: true,
      device_command_attempted: true,
      device_command_acknowledged: false,
      observation: { present: true },
    }, 'sess_async_002', 42);
    assert(asyncEnv.elements['phoneDetectionInfo'].textContent.includes('灯板未确认'));

    asyncEnv.context.window.onNativeCameraObservation({
      upload_accepted: true,
      observation_fresh: true,
      device_command_attempted: true,
      device_command_acknowledged: true,
      observation: { present: true },
    }, 'sess_async_002', 42);
    assert(asyncEnv.elements['phoneDetectionInfo'].textContent.includes('device_command_acknowledged'));
    console.log("  -> PASS: Async requestFrontCamera, epoch isolation, and device ACK semantics verified.");
  }

  // 12. Async Native requestFrontCamera user denial rolls back session cleanly
  {
    console.log("Test 12: Async requestFrontCamera denial rolls back targeted session...");
    const denyEnv = createEnvironment({
      cameraSource: 'phone',
      nextSessionId: 'sess_async_deny',
      AmadeusNative: {
        hasNativeCamera: () => true,
        requestFrontCamera: (reqId, uploadUrl, mode, visionToken) => {
          Promise.resolve().then(() => {
            denyEnv.context.window.onNativeCameraStatus({
              request_id: reqId,
              status: 'denied',
              reason: 'user_denied',
              session_id: 'sess_async_deny',
            });
          });
          return JSON.stringify({ status: 'pending', request_id: reqId });
        },
        stopFrontCamera: () => {},
      },
    });
    await denyEnv.eventListeners['visionStart:click']({ preventDefault: () => {} });
    const reqs = denyEnv.capturedRequests.filter(r => r.url.includes('/api/pro/vision'));
    assert.strictEqual(reqs.length, 2);
    assert.strictEqual(reqs[1].body.enabled, false);
    assert.strictEqual(reqs[1].body.session_id, 'sess_async_deny');
    console.log("  -> PASS: Async camera denial cleanly rolled back targeted session.");
  }

  // Feed the same nested status envelope as ArcadeSession.read_status().
  const liveGame = (gid, state, mode = 32) => ({
    status: 'ok', source: 'esp32_hardware', simulated: false,
    game_status: { game_id: gid, state, score: 123, source: 'esp32_hardware' },
    hardware_reply: { mode, arcade: { active: true, game_id: gid, state } },
  });
  function gameEnvironment(reply, options = {}) {
    const intervals = {};
    const env = createEnvironment({
      hash: '#interaction',
      setInterval: (fn, ms) => { intervals[ms] = fn; return ms; },
      clearInterval: ms => { delete intervals[ms]; },
      fetchHook: async url => {
        if (url === '/api/arcade') return { ok: true, status: 200, json: async () => reply };
      },
      ...options,
    });
    env.intervals = intervals;
    env.arcadeActions = () => env.capturedRequests.filter(r => r.url === '/api/arcade').map(r => r.body.action);
    env.visionCalls = () => env.capturedRequests.filter(r => r.url === '/api/pro/vision').map(r => r.body);
    return env;
  }
  console.log("Test 13: Attaching to running and paused cartridges preserves the HUD and heartbeat...");
  for (const [gid, state, mode, control, cameraSource] of [
    [41, 1, 32, 'gesture_game', 'pc'], [41, 2, 32, 'gaze_game', 'phone'],
    [33, 1, 32, 'gaze_game', 'pc'], [33, 2, 32, 'gesture_game', 'phone'],
    [33, 1, 19, 'gesture_game', 'phone'], [41, 1, 21, 'gaze_game', 'pc'],
  ]) {
    const env = gameEnvironment(liveGame(gid, state, mode), { cameraSource });
    env.elements.visionMode.value = control;
    await env.eventListeners['visionStart:click']();
    assert.deepStrictEqual(env.visionCalls().map(b => b.mode), [control], env.elements.toast?.textContent);
    assert.match(env.elements.arcadeGameTitle.textContent, gid === 33 ? /贪吃蛇/ : /俄罗斯方块/);
    assert.match(env.elements.marioScoreStat.textContent, /00123/);
    assert.match(env.elements.arcadePauseBtn.textContent, state === 2 ? /继续/ : /暂停/);
    for (let i = 0; i < 4; i++) await env.intervals[300]();
    assert.deepStrictEqual(env.arcadeActions(), ['status', ...Array(4).fill('heartbeat')]);
  }

  console.log("Test 14: No implicit launch on missing, inactive, simulated, unsupported or unavailable games...");
  const inactive = liveGame(41, 1);
  inactive.hardware_reply.arcade.active = false;
  for (const reply of [
    { status: 'error', error: 'device_offline' }, { status: 'ok' },
    { ...liveGame(41, 1), source: 'simulator', simulated: true },
    liveGame(1, 1), liveGame(21, 1), liveGame(33, 0), liveGame(41, 3),
    liveGame(33, 4), liveGame(41, 1, 19), liveGame(41, 1, 17), inactive,
  ]) {
    const env = gameEnvironment(reply);
    env.elements.visionMode.value = 'gesture_game';
    await env.eventListeners['visionStart:click']();
    assert.deepStrictEqual(env.arcadeActions(), ['status']);
    assert.deepStrictEqual(env.visionCalls(), []);
    assert.match(env.elements.toast.textContent, /街机菜单.*#033.*#041/);
    assert.strictEqual(env.intervals[300], undefined);
  }
  const directCommands = [];
  const direct = gameEnvironment(null, { protocol: 'file:', AmadeusNative: {
    sendUdpAsync: raw => { directCommands.push(JSON.parse(JSON.parse(raw).command).cmd); },
  } });
  direct.elements.visionMode.value = 'gaze_game';
  await direct.eventListeners['visionStart:click']();
  assert.match(direct.elements.toast.textContent, /连接电脑服务/);
  assert.deepStrictEqual(direct.visionCalls(), []);
  assert.ok(!directCommands.includes('arcade')); // App initialization may poll device status.

  console.log("Test 15: Denying camera permission rolls back only the vision session...");
  const denied = gameEnvironment(liveGame(41, 2), { userMediaThrows: 'denied' });
  denied.elements.visionMode.value = 'gesture_game';
  await denied.eventListeners['visionStart:click']();
  assert.deepStrictEqual(denied.visionCalls().map(b => b.enabled), [true, false]);
  assert.deepStrictEqual(denied.arcadeActions(), ['status']);
  assert.match(denied.elements.arcadePauseBtn.textContent, /继续/);

  console.log("Test 16: A refused mode change keeps browser frames bound to the original session...");
  const switching = gameEnvironment(liveGame(33, 0));
  await switching.eventListeners['visionStart:click']();
  switching.elements.visionMode.value = 'gesture_game';
  await switching.eventListeners['visionMode:change']();
  assert.strictEqual(switching.elements.visionMode.value, 'pet');
  assert.deepStrictEqual(switching.arcadeActions(), ['status']);
  assert.deepStrictEqual(switching.visionCalls().map(b => b.mode), ['pet']);
  switching.elements.phoneCameraHidden.toBlob = resolve => resolve('{}');
  switching.elements.visionMode.value = 'gaze_game'; // New selection, still awaiting approval
  await switching.intervals[150]();
  assert.ok(switching.capturedRequests.some(r => r.url.includes('/api/pro/camera/frame?mode=pet&')));

  console.log("Test 17: An overlapping heartbeat invalidates a status read, then the next read attaches safely...");
  const running = gameEnvironment(liveGame(41, 1), {
    cameraSource: 'pc',
    setTimeout: (fn, ms) => { if (ms === 50) fn(); return 1; },
  });
  running.elements.visionMode.value = 'gesture_game';
  await running.eventListeners['visionStart:click']();
  const respond = running.fetchHook;
  running.fetchHook = async (url, opts, body) => {
    if (url === '/api/arcade' && body.action === 'status') {
      running.fetchHook = respond;
      await running.intervals[300]();
    }
    return respond(url, opts, body);
  };
  running.elements.visionMode.value = 'gaze_game';
  await running.eventListeners['visionMode:change']();
  await running.intervals[300]();
  assert.deepStrictEqual(running.arcadeActions(), ['status', 'status', 'heartbeat', 'status', 'heartbeat']);
  assert.deepStrictEqual(running.visionCalls().map(b => b.mode), ['gesture_game', 'gaze_game']);

  const ok = data => ({ ok: true, status: 200, json: async () => data });
  const tick = () => new Promise(resolve => setImmediate(resolve));
  function deferred() {
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    return { promise, resolve };
  }
  function phoneSession(id) {
    return { running: true, source: 'remote', session_id: id, mode: 'pet', vision_token: 'token-' + id };
  }

  for (const facing of ["user", "environment"]) {
    let requested, stopped = 0;
    const track = {getSettings: () => ({facingMode: facing}), stop: () => stopped++};
    const stream = {getTracks: () => [track], getVideoTracks: () => [track]};
    const env = gameEnvironment(null, {
      mediaDevices: {getUserMedia: async options => { requested = options.video; return stream; }},
      fetchHook: async (url, options) => {
        if (url === "/api/pro/vision") {
          return ok(JSON.parse(options.body).enabled ? phoneSession("front") : {running: false});
        }
      },
    });
    await tick();
    await env.eventListeners["visionStart:click"]();
    assert.strictEqual(requested.facingMode.exact, "user");
    assert.strictEqual(env.elements.phoneCameraVideo.srcObject === stream, facing === "user");
    assert.strictEqual(Boolean(env.intervals[150]), facing === "user");
    assert.strictEqual(stopped, facing === "user" ? 0 : 1);
    if (facing === "user") await env.eventListeners["visionStop:click"]();
  }

  console.log("Test 18: External stop and replacement release only the old capture...");
  for (const native of [false, true]) for (const replace of [false, 'remote', 'camera']) {
    let stops = 0;
    let status = phoneSession('A');
    const env = gameEnvironment(null, {
      mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop: () => stops++ }] }) },
      AmadeusNative: native ? {
        hasNativeCamera: () => true, startFrontCamera: () => true, stopFrontCamera: () => stops++,
      } : null,
      fetchHook: async url => {
        if (url === '/api/pro/vision') return ok(phoneSession('A'));
        if (url === '/api/pro/status') return ok({ vision: status, music: {} });
      },
    });
    await tick();
    await env.eventListeners['visionStart:click']();
    await env.eventListeners['refreshStatus:click']();
    assert.strictEqual(stops, 0);
    status = replace ? { ...phoneSession('B'), source: replace } : { running: false };
    await env.eventListeners['refreshStatus:click']();
    assert.strictEqual(stops, 1);
    assert.strictEqual(env.intervals[150], undefined);
    assert.strictEqual(env.elements.phoneCameraVideo.srcObject, null);
    assert.strictEqual(env.visionCalls().length, 1); // No write against the new session.
    assert.strictEqual(env.elements.visionBadge.textContent, replace ? '运行中' : '未启用');
    if (replace) {
      for (let i = 0; i < 2; i++) await env.eventListeners['visionStop:click']();
      assert.strictEqual(stops, 1);
      assert.strictEqual(env.visionCalls().length, 1);
      assert.strictEqual(env.elements.visionBadge.textContent, '运行中');
      assert.notStrictEqual(env.elements.visionSummary.textContent, '摄像头未启用');
    }
  }

  console.log("Test 19: Stop, hide or unload during a pending start wins over a late reply...");
  for (const phase of ['game', 'start', 'permission', 'play', 'hidden', 'pagehide']) {
    const gate = deferred();
    let opens = 0, stops = 0;
    const env = gameEnvironment(null, {
      mediaDevices: { getUserMedia: async () => {
        opens++;
        if (phase === 'permission') await gate.promise;
        return { getTracks: () => [{ stop: () => stops++ }] };
      } },
      fetchHook: async (url, opts, body) => {
        if (url === '/api/arcade') { await gate.promise; return ok(liveGame(41, 1)); }
        if (url === '/api/pro/vision' && body.enabled) {
          if (!['permission', 'play'].includes(phase)) await gate.promise;
          return ok(phoneSession('A'));
        }
      },
    });
    if (phase === 'game') env.elements.visionMode.value = 'gesture_game';
    if (phase === 'play') env.context.document.getElementById('phoneCameraVideo').play = () => gate.promise;
    const pending = env.eventListeners['visionStart:click']();
    await tick();
    assert.strictEqual(env.visionCalls().length, phase === 'game' ? 0 : 1, phase);
    if (phase === 'hidden') {
      env.context.document.hidden = true;
      env.eventListeners['document:visibilitychange']();
    } else if (phase === 'pagehide') env.eventListeners['window:pagehide']();
    else await env.eventListeners['visionStop:click']();
    gate.resolve();
    await pending;
    assert.strictEqual(opens, ['permission', 'play'].includes(phase) ? 1 : 0, phase);
    assert.strictEqual(stops, opens, phase);
    assert.strictEqual(env.intervals[150], undefined);
    assert.strictEqual(env.elements.visionBadge.textContent, '未启用', phase);
    assert.deepStrictEqual(env.visionCalls().filter(x => !x.enabled).map(x => x.session_id),
      phase === 'game' ? [] : ['A'], phase);
  }

  console.log("Test 20: A failed or unreadable stop reply preserves the scoped retry...");
  for (const failure of [
    { ok: true, status: 200, json: async () => { throw Error('truncated'); } },
    { ok: false, status: 503, json: async () => ({ running: false }) },
    ok({ status: 'error', running: false }),
  ]) {
    const attempts = [];
    const env = gameEnvironment(null, {
      fetchHook: async (url, opts, body) => {
        if (url !== '/api/pro/vision') return;
        if (body.enabled) return ok(phoneSession('A'));
        attempts.push([body.session_id, opts.headers['X-Vision-Token']]);
        return attempts.length === 1 ? failure : ok({ running: false });
      },
    });
    await env.eventListeners['visionStart:click']();
    await env.eventListeners['visionStop:click']();
    assert.strictEqual(env.elements.visionBadge.textContent, '停止未确认');
    assert.strictEqual(env.intervals[150], undefined);
    await env.eventListeners['visionStop:click']();
    assert.strictEqual(env.elements.visionBadge.textContent, '未启用');
    assert.deepStrictEqual(attempts, [['A', 'token-A'], ['A', 'token-A']]);
  }

  console.log("Test 21: A status read issued for A cannot close B...");
  const oldStatus = deferred();
  let starts = 0;
  const replacement = gameEnvironment(null, {
    fetchHook: async (url, opts, body) => {
      if (url === '/api/pro/vision' && body.enabled) return ok(phoneSession(++starts === 1 ? 'A' : 'B'));
    },
  });
  await tick();
  await replacement.eventListeners['visionStart:click']();
  const originalHook = replacement.fetchHook;
  replacement.fetchHook = (url, ...args) => url === '/api/pro/status' ? oldStatus.promise : originalHook(url, ...args);
  const refresh = replacement.eventListeners['refreshStatus:click']();
  await tick();
  await replacement.eventListeners['visionStop:click']();
  await replacement.eventListeners['visionStart:click']();
  oldStatus.resolve(ok({ vision: { running: false }, music: {} }));
  await refresh;
  assert.strictEqual(replacement.elements.visionBadge.textContent, '运行中');
  assert.ok(replacement.intervals[150]);
  await replacement.eventListeners['visionStop:click']();
  assert.deepStrictEqual(replacement.visionCalls().filter(x => !x.enabled).map(x => x.session_id), ['A', 'B']);

  console.log("Test 22: An interrupted native permission request cannot roll back the next session...");
  let request, nativeStops = 0;
  const native = gameEnvironment(null, {
    AmadeusNative: {
      hasNativeCamera: () => true,
      requestFrontCamera: id => { request = id; return { status: 'pending' }; },
      stopFrontCamera: () => nativeStops++,
    },
  });
  const pending = native.eventListeners['visionStart:click']();
  await tick();
  assert.ok(request);
  await native.eventListeners['visionStop:click']();
  await pending;
  native.context.window.onNativeCameraStatus({ request_id: request, status: 'started' });
  assert.strictEqual(nativeStops, 1);
  assert.deepStrictEqual(native.visionCalls().map(x => x.enabled), [true, false]);
  assert.strictEqual(native.elements.visionBadge.textContent, '未启用');

  console.log("Test 23: Retry only the late session if its cleanup reply is lost...");
  const startGate = deferred();
  const cleanup = gameEnvironment(null, {
    fetchHook: async (url, opts, body) => {
      if (url !== '/api/pro/vision') return;
      if (body.enabled) { await startGate.promise; return ok(phoneSession('late')); }
      if (cleanup.visionCalls().length === 2) return { ok: false, status: 503, json: async () => ({}) };
      return ok({ running: false });
    },
  });
  const starting = cleanup.eventListeners['visionStart:click']();
  await tick();
  await cleanup.eventListeners['visionStop:click']();
  startGate.resolve();
  await starting;
  assert.strictEqual(cleanup.elements.visionBadge.textContent, '停止未确认');
  await cleanup.eventListeners['visionStop:click']();
  assert.strictEqual(cleanup.elements.visionBadge.textContent, '未启用');
  assert.deepStrictEqual(cleanup.visionCalls().slice(1).map(x => x.session_id), ['late', 'late']);
  assert.strictEqual(cleanup.intervals[150], undefined);

  console.log("Test 24: A refused phone start must not stop another page's PC camera...");
  for (const reply of [
    { ok: false, status: 400, json: async () => ({ error: 'PC camera active' }) },
    ok({ ...phoneSession('PC'), source: 'camera' }),
  ]) {
    let opens = 0;
    const env = gameEnvironment(null, {
      mediaDevices: { getUserMedia: async () => { opens++; throw Error('unexpected capture'); } },
      fetchHook: async url => {
        if (url === '/api/pro/vision') return reply;
        if (url === '/api/pro/status') return ok({ vision: { ...phoneSession('PC'), source: 'camera' }, music: {} });
      },
    });
    await tick();
    await env.eventListeners['visionStart:click']();
    await env.eventListeners['visionStop:click']();
    await env.eventListeners['refreshStatus:click']();
    await env.eventListeners['visionStop:click']();
    assert.strictEqual(opens, 0);
    assert.strictEqual(env.visionCalls().length, 1);
    assert.strictEqual(env.elements.visionBadge.textContent, '运行中');
  }
  console.log("Test 25: A refused switch on the PC owner's page keeps its stop available...");
  const owner = gameEnvironment(null, {
    cameraSource: 'pc',
    fetchHook: async (url, opts, body) => {
      if (url === '/api/pro/vision' && body.source === 'remote') {
        return { ok: false, status: 400, json: async () => ({ error: 'PC camera active' }) };
      }
    },
  });
  await owner.eventListeners['visionStart:click']();
  owner.elements.cameraSource.value = 'phone';
  await owner.eventListeners['visionStart:click']();
  await owner.eventListeners['visionStop:click']();
  assert.deepStrictEqual(owner.visionCalls().map(x => [x.source, x.enabled]),
    [['camera', true], ['remote', true], ['camera', false]]);
  assert.strictEqual(owner.elements.visionBadge.textContent, '未启用');
  console.log("Test 26: Stop during a phone handoff targets this page's confirmed PC session...");
  for (const scenario of ['refused', 'preflight', 'retry', 'replaced', 'mode', 'late']) {
    const gate = deferred();
    let pcStarts = 0, pcStops = 0;
    const env = gameEnvironment(null, {
      cameraSource: 'pc',
      fetchHook: async (url, opts, body) => {
        if (url === '/api/arcade') {
          await gate.promise;
          return ok(liveGame(41, 1));
        }
        if (url !== '/api/pro/vision') return;
        if (body.enabled && body.source === 'camera')
          return ok({ ...phoneSession('pc-' + ++pcStarts), source: 'camera' });
        if (body.enabled) {
          await gate.promise;
          if (scenario === 'late') return ok(phoneSession('late'));
          return { ok: false, status: 400, json: async () => ({ error: 'PC camera active' }) };
        }
        if (body.source === 'camera') {
          pcStops++;
          if (scenario === 'retry' && pcStops === 1) throw Error('stop reply lost');
          if (scenario === 'replaced') return ok({ ...phoneSession('other'), source: 'camera' });
        }
        return ok({ running: false });
      },
    });
    await env.eventListeners['visionStart:click']();
    if (scenario === 'mode') {
      env.elements.visionMode.value = 'fingertip';
      await env.eventListeners['visionMode:change']();
    }
    env.elements.cameraSource.value = 'phone';
    if (scenario === 'preflight') env.elements.visionMode.value = 'gesture_game';
    const switching = env.eventListeners['visionStart:click']();
    await tick();
    await env.eventListeners['visionStop:click']();
    assert.strictEqual(pcStops, 1, scenario);
    gate.resolve();
    await switching;
    if (scenario === 'retry') {
      assert.strictEqual(env.elements.visionBadge.textContent, '停止未确认');
      await env.eventListeners['visionStop:click']();
    }
    const stops = env.visionCalls().filter(x => !x.enabled);
    const expected = [['camera', 'pc-' + pcStarts]];
    if (scenario === 'retry') expected.push(expected[0]);
    if (scenario === 'late') expected.push(['remote', 'late']);
    assert.deepStrictEqual(stops.map(x => [x.source, x.session_id]), expected, scenario);
    assert.strictEqual(env.elements.visionBadge.textContent, scenario === 'replaced' ? '运行中' : '未启用');
    assert.strictEqual(env.intervals[150], undefined);
  }

  console.log("Test 27: Cancelling a pending phone request cannot claim another page's PC stopped...");
  {
    const gate = deferred();
    const env = gameEnvironment(null, {
      fetchHook: async url => {
        if (url === '/api/pro/status') return ok({ vision: { ...phoneSession('other'), source: 'camera' }, music: {} });
        if (url === '/api/pro/vision') {
          await gate.promise;
          return { ok: false, status: 400, json: async () => ({ error: 'PC camera active' }) };
        }
      },
    });
    await tick();
    const switching = env.eventListeners['visionStart:click']();
    await tick();
    await env.eventListeners['visionStop:click']();
    assert.notStrictEqual(env.elements.toast.textContent, '摄像头已停止');
    gate.resolve();
    await switching;
    await env.eventListeners['refreshStatus:click']();
    await env.eventListeners['visionStop:click']();
    assert.strictEqual(env.visionCalls().length, 1);
    assert.strictEqual(env.elements.visionBadge.textContent, '运行中');
  }

  console.log("Test 28: Stop between server-side PC mode change and the start reply cleans up the new ID...");
  for (const action of ['mode', 'restart']) {
    const reply = deferred();
    let active = null;
    const env = gameEnvironment(null, {
      cameraSource: 'pc',
      fetchHook: async (url, opts, body) => {
        if (url !== '/api/pro/vision') return;
        if (body.enabled) {
          const id = active ? 'pc-2' : 'pc-1';
          active = id;
          if (id === 'pc-2') await reply.promise;
          return ok({ ...phoneSession(id), source: 'camera' });
        }
        if (body.session_id === active) active = null;
        return ok({ running: Boolean(active), source: active ? 'camera' : 'none', session_id: active });
      },
    });
    await env.eventListeners['visionStart:click']();
    env.elements.visionMode.value = 'fingertip';
    const pending = env.eventListeners[action === 'mode' ? 'visionMode:change' : 'visionStart:click']();
    await tick();
    assert.strictEqual(active, 'pc-2');
    await env.eventListeners['visionStop:click']();
    reply.resolve();
    await pending;
    assert.strictEqual(active, null);
    assert.deepStrictEqual(env.visionCalls().filter(x => !x.enabled).map(x => x.session_id), ['pc-1', 'pc-2']);
    assert.strictEqual(env.elements.visionBadge.textContent, '未启用');
  }
  console.log("Test 29: Rejected selection cannot discard a successful PC session or adopt another page's ID...");
  for (const scenario of ['reject-first', 'reject-last', 'success', 'other-page', 'retry', 'server-reject']) {
    const first = deferred(), second = deferred();
    let active = null, failed = false;
    const session = (id, mode) => ({ ...phoneSession(id), source: 'camera', mode });
    const env = gameEnvironment(null, {
      cameraSource: 'pc',
      fetchHook: async (url, opts, body) => {
        if (url === '/api/pro/status') return ok({ vision: active || { running: false }, music: {} });
        if (url === '/api/arcade') { await second.promise; return ok(liveGame(33, 0)); }
        if (url !== '/api/pro/vision') return;
        if (body.enabled) {
          if (body.mode === 'sandbox' && scenario === 'server-reject')
            return { ok: false, status: 400, json: async () => ({ error: 'refused' }) };
          const reply = active = session(body.mode, body.mode);
          if (body.mode === 'fingertip') await first.promise;
          return ok(reply);
        }
        if (scenario === 'retry' && !failed) { failed = true; throw Error('unknown stop result'); }
        if (body.session_id === active?.session_id) active = null;
        return ok(active || { running: false });
      },
    });
    const change = name => {
      env.elements.visionMode.value = name;
      return env.eventListeners['visionMode:change']();
    };
    await tick();
    await env.eventListeners['visionStart:click']();
    const earlier = change('fingertip');
    await tick();
    const later = change(['success', 'server-reject'].includes(scenario) ? 'sandbox' : 'gesture_game');
    await tick();
    if (scenario === 'reject-last') { first.resolve(); await earlier; }
    second.resolve();
    await later;
    first.resolve();
    await earlier;
    const expected = scenario === 'success' ? 'sandbox' : 'fingertip';
    assert.strictEqual(env.elements.visionMode.value, expected, scenario);
    if (scenario === 'other-page') active = session('new-pc', 'pet');
    await env.eventListeners['refreshStatus:click']();
    await env.eventListeners['visionStop:click']();
    if (scenario === 'retry') assert.strictEqual(env.elements.visionBadge.textContent, '停止未确认');
    await env.eventListeners['visionStop:click']();
    const stops = env.visionCalls().filter(x => !x.enabled);
    assert.ok(stops.length && stops.every(x => x.session_id === expected), scenario);
    assert.strictEqual(active?.session_id, scenario === 'other-page' ? 'new-pc' : undefined);
    assert.strictEqual(env.elements.visionBadge.textContent, active ? '运行中' : '未启用');
  }
  console.log("Test 30: Reload retains only the originating page's stop intent");
  {
    const storage = new Map();
    const sessionStorage = { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v) };
    const page = createEnvironment({ cameraSource: 'pc', sessionStorage });
    await page.eventListeners['visionStart:click']();
    const start = page.capturedRequests.find(r => r.url === '/api/pro/vision').body;
    const inherited = new Map(storage);
    const other = createEnvironment({ cameraSource: 'pc', sessionStorage: {
      getItem: k => inherited.get(k), removeItem: k => inherited.delete(k),
    } });
    assert.ok(!inherited.has("kurisu.pc.intent"));
    await other.eventListeners['visionStop:click']();
    assert.ok(!other.capturedRequests.some(r => r.url === '/api/pro/vision'));
    const reload = createEnvironment({ cameraSource: 'pc', sessionStorage, navigation: 'reload' });
    await reload.eventListeners['visionStop:click']();
    const stop = reload.capturedRequests.find(r => r.url === '/api/pro/vision').body;
    assert.strictEqual(stop.pc_page, start.pc_page);
    assert.ok(stop.pc_order > start.pc_order && stop.session_id);
  }
  console.log("Test 31: Native stop is bound to the current session and capture epoch");
  {
    let server = {running:true, mode:"pet", source:"remote", session_id:"native-current", fresh:false};
    const env = gameEnvironment(null, {
      cameraSource:'phone', nextSessionId:'native-current',
      fetchHook: async url => {
        if (url === '/api/status') return {ok:true,status:200,json:async()=>({status:'online',is_connected:true})};
        if (url === '/api/pro/status') return {ok:true,status:200,json:async()=>({vision:server,music:{}})};
      },
      AmadeusNative: {
        hasNativeCamera: () => true,
        requestFrontCamera: id => {
          Promise.resolve().then(() => env.context.window.onNativeCameraStatus({
            request_id:id, status:'started', session_id:'native-current', epoch:7
          }));
          return JSON.stringify({status:'pending'});
        },
        stopFrontCamera() {}
      }
    });
    await tick();
    await env.eventListeners['visionStart:click']();
    const status = env.context.window.onNativeCameraStatus;
    status({state:'stopped',session_id:'earlier',epoch:7});
    status({state:'stopped',session_id:'native-current',epoch:6});
    status({state:'stopped'});
    assert.strictEqual(env.visionCalls().length,1);
    await env.eventListeners['refreshStatus:click']();
    await tick();
    assert.ok(!env.elements.visionSummary.textContent.includes('实时传输中'));
    server = {...server,fresh:true};
    await env.eventListeners['refreshStatus:click']();
    await tick();
    assert.ok(env.elements.visionSummary.textContent.includes('实时传输中'));
    status({state:'stopped',session_id:'native-current',epoch:7});
    status({state:'stopped',session_id:'native-current',epoch:7});
    await tick();
    assert.deepStrictEqual(env.visionCalls().map(c=>c.enabled),[true,false]);
    assert.strictEqual(env.visionCalls()[1].session_id,'native-current');
    assert.strictEqual(env.elements.visionBadge.textContent,'未启用');
  }
  console.log("Test 32: A failed phone takeover before polling retains this page's PC session");
  {
    const env=gameEnvironment(null, {
      cameraSource:'pc', nextSessionId:'owned-pc',
      fetchHook: async (url, opts, body) => {
        if (url==='/api/pro/vision' && body.enabled && body.source==='remote')
          return {ok:false,status:400,json:async()=>({error:'local camera active'})};
      }
    });
    await tick();
    const ui=env.elements, events=env.eventListeners;
    ui.visionMode.value='pet';
    await events['visionStart:click']();
    ui.cameraSource.value='phone';
    await events['cameraSource:change']();
    await events['visionStart:click']();
    ui.cameraSource.value='pc';
    await events['cameraSource:change']();
    ui.visionMode.value='fingertip';
    await events['visionMode:change']();
    const eventsSent=env.visionCalls();
    assert.deepStrictEqual(eventsSent.map(e=>e.source),['camera','remote','camera']);
    assert.strictEqual(eventsSent[2].pc_switch,true);
    assert.strictEqual(eventsSent[2].pc_page,eventsSent[0].pc_page);
    assert.strictEqual(eventsSent[2].mode,'fingertip');
    await events['visionStop:click']();
  }
  console.log("Test 33: PC camera explicit rejection clears intent and distinguishes not-started, cancelled and stopped...");
  {
    // 33a. Never started -> Stop sends nothing and does not claim stopped.
    const idleEnv = gameEnvironment(null, { cameraSource: 'pc' });
    await idleEnv.eventListeners['visionStop:click']();
    assert.strictEqual(idleEnv.visionCalls().length, 0);
    assert.strictEqual(idleEnv.elements.toast.textContent, '本页没有待停止的视觉会话');

    // 33b. Explicit HTTP rejection, HTTP 200 error & status:error NACK -> intent cleared before and after reload.
    for (const rejectMode of ['http400', 'http200error', 'http200statusError']) {
      const storage = new Map();
      const sessionStorage = {
        getItem: k => storage.get(k),
        setItem: (k, v) => storage.set(k, v),
        removeItem: k => storage.delete(k),
      };
      const env = gameEnvironment(null, {
        cameraSource: 'pc',
        sessionStorage,
        fetchHook: async (url, opts, body) => {
          if (url !== '/api/pro/vision') return;
          if (body.enabled) {
            if (rejectMode === 'http400') return { ok: false, status: 400, json: async () => ({ error: 'camera busy' }) };
            if (rejectMode === 'http200statusError') return ok({ status: 'error', running: false, error: 'camera busy' });
            return ok({ running: false, error: 'camera busy' });
          }
        },
      });
      await env.eventListeners['visionStart:click']();
      assert.strictEqual(JSON.parse(storage.get('kurisu.pc.intent')).active, false, rejectMode);
      await env.eventListeners['visionStop:click']();
      assert.strictEqual(env.visionCalls().length, 1, rejectMode);
      assert.strictEqual(env.elements.toast.textContent, '本页没有待停止的视觉会话', rejectMode);

      const reload = gameEnvironment(null, { cameraSource: 'pc', sessionStorage, navigation: 'reload' });
      await reload.eventListeners['visionStop:click']();
      assert.strictEqual(reload.visionCalls().length, 0, rejectMode + ' reload');
      assert.strictEqual(reload.elements.toast.textContent, '本页没有待停止的视觉会话', rejectMode + ' reload');
    }

    // 33c. Network timeout / unreadable reply preserves targeted pending cancellation and distinguishes cancelled vs another-page running.
    for (const [failKind, otherRunning] of [
      ['timeout', false],
      ['timeout', true],
      ['network', false],
      ['truncated200', false],
    ]) {
      const storage = new Map();
      const sessionStorage = {
        getItem: k => storage.get(k),
        setItem: (k, v) => storage.set(k, v),
        removeItem: k => storage.delete(k),
      };
      const timeoutErr = Error('timed out');
      timeoutErr.name = 'AbortError';
      const env = gameEnvironment(null, {
        cameraSource: 'pc',
        sessionStorage,
        fetchHook: async (url, opts, body) => {
          if (url !== '/api/pro/vision') return;
          if (body.enabled) {
            if (failKind === 'timeout') throw timeoutErr;
            if (failKind === 'network') throw new TypeError('Failed to fetch');
            return { ok: true, status: 200, json: async () => { throw new SyntaxError('truncated'); } };
          }
          return otherRunning
            ? ok({ running: true, source: 'camera', session_id: 'other-tab' })
            : ok({ running: false, source: 'none', session_id: null });
        },
      });
      await env.eventListeners['visionStart:click']();
      assert.strictEqual(JSON.parse(storage.get('kurisu.pc.intent')).active, true, failKind);
      await env.eventListeners['visionStop:click']();
      const stops = env.visionCalls().filter(c => !c.enabled);
      assert.strictEqual(stops.length, 1, failKind);
      assert.strictEqual(stops[0].session_id, 'pending', failKind);
      if (otherRunning) {
        assert.ok(env.elements.toast.textContent.includes('停止未确认'));
        assert.strictEqual(env.elements.visionBadge.textContent, '运行中');
      } else {
        assert.strictEqual(env.elements.toast.textContent, '已取消电脑摄像头启动请求', failKind);
        assert.strictEqual(env.elements.visionBadge.textContent, '未启用', failKind);
      }
    }

    // 33d. Existing confirmed session or earlier pending request keeps intent when a newer request is rejected.
    {
      const storage = new Map();
      const sessionStorage = {
        getItem: k => storage.get(k),
        setItem: (k, v) => storage.set(k, v),
        removeItem: k => storage.delete(k),
      };
      const gate = deferred();
      let calls = 0;
      const env = gameEnvironment(null, {
        cameraSource: 'pc',
        sessionStorage,
        fetchHook: async (url, opts, body) => {
          if (url !== '/api/pro/vision') return;
          if (body.enabled) {
            calls++;
            if (calls === 1) {
              await gate.promise;
              return { ok: false, status: 400, json: async () => ({ error: 'first failed' }) };
            }
            return { ok: false, status: 400, json: async () => ({ error: 'second failed' }) };
          }
          return ok({ running: false });
        },
      });
      const first = env.eventListeners['visionStart:click']();
      await tick();
      env.elements.visionMode.value = 'fingertip';
      env.elements.visionStart.disabled = false;
      delete env.elements.visionStart.dataset.busy;
      // Second start while first is still pending gets rejected immediately; intent stays active for first.
      await env.eventListeners['visionStart:click']();
      assert.strictEqual(JSON.parse(storage.get('kurisu.pc.intent')).active, true);
      // Once first also rejects and no session/pending remains, intent clears.
      gate.resolve();
      await first;
      assert.strictEqual(JSON.parse(storage.get('kurisu.pc.intent')).active, false);
      await env.eventListeners['visionStop:click']();
      assert.strictEqual(env.visionCalls().filter(c => !c.enabled).length, 0);
    }

    // 33e. Stopping while PC start is pending sends pending and reports cancelled (not stopped).
    {
      const gate = deferred();
      const env = gameEnvironment(null, {
        cameraSource: 'pc',
        fetchHook: async (url, opts, body) => {
          if (url !== '/api/pro/vision') return;
          if (body.enabled) {
            await gate.promise;
            return { ok: false, status: 400, json: async () => ({ error: 'aborted' }) };
          }
          return ok({ running: false, source: 'none', session_id: null });
        },
      });
      const starting = env.eventListeners['visionStart:click']();
      await tick();
      await env.eventListeners['visionStop:click']();
      assert.strictEqual(env.elements.toast.textContent, '已取消电脑摄像头启动请求');
      gate.resolve();
      await starting;
      await env.eventListeners['visionStop:click']();
      assert.strictEqual(env.elements.toast.textContent, '本页没有待停止的视觉会话');
    }

    // 33f. Confirmed PC start followed by rejected switch keeps confirmed stop semantics ("摄像头已停止").
    {
      let calls = 0;
      const env = gameEnvironment(null, {
        cameraSource: 'pc',
        fetchHook: async (url, opts, body) => {
          if (url !== '/api/pro/vision') return;
          if (body.enabled) {
            calls++;
            if (calls === 1) return ok({ ...phoneSession('pc-confirmed'), source: 'camera' });
            return { ok: false, status: 400, json: async () => ({ error: 'switch rejected' }) };
          }
          return ok({ running: false });
        },
      });
      await env.eventListeners['visionStart:click']();
      env.elements.visionMode.value = 'fingertip';
      await env.eventListeners['visionMode:change']();
      await env.eventListeners['visionStop:click']();
      assert.strictEqual(env.elements.toast.textContent, '摄像头已停止');
    }
  }
  // Calibration points belong to one capture. A failed ninth point is retryable.
  {
    let sid = "remote_a", reject = true, submitted = 0;
    const ui = createEnvironment({ hash: "#interaction", fetchHook: async (url, _, data) => {
      if (url === "/api/pro/status") return ok({ vision: {
        running: true, source: "remote", session_id: sid, fresh: true,
        calibration_context: { session_id: sid, profile: { rotation: 0 } },
        calibration_frame_current: true, observation: { present: true, iris_x: .2, iris_y: .4 }
      }, music: {} });
      if (url === "/api/pro/calibrate") {
        submitted++;
        assert.strictEqual(data.calibration_context.session_id, sid);
        assert.strictEqual(data.samples.length, 9);
        if (reject) return { ok: false, status: 400, json: async () => ({ error: "bad fit" }) };
        return ok({ rms_training_error: .01 });
      }
    } });
    const { document } = ui.context;
    let dot = false;
    document.body.append = el => { dot = true; el.remove = () => { dot = false; }; };
    const click = key => ui.eventListeners[key + ":click"]();
    const sample = async n => { for (let k = 0; k < n; ++k) await click("sampleGaze"); };
    await tick(); // Let the initial status poll finish.
    await click("refreshStatus");
    await click("calibrate");
    await sample(4);
    assert.ok(dot);
    sid = "remote_b";
    await sample(1);
    assert.ok(!dot);
    assert.strictEqual(submitted, 0);
    await click("refreshStatus");
    await click("calibrate");
    await sample(9);
    assert.ok(!dot);
    assert.strictEqual(submitted, 1);
    await sample(1);
    assert.match(ui.elements.toast.textContent, /请先开始/);
    reject = false;
    await click("calibrate");
    await sample(9);
    assert.strictEqual(submitted, 2);
    assert.match(ui.elements.calibration.textContent, /已完成/);
    assert.ok(!dot);
  }
  console.log("ALL 34 JS VISION CAMERA LIFECYCLE TESTS PASSED!");
}

module.exports = { createEnvironment };
if (require.main === module) runTests().catch(err => {
  console.error("Test failed:", err);
  process.exit(1);
});
