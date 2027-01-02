/* One responsive client for browser and Android; all live pixels come from frame readback. */
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const $$ = (selector) => [...document.querySelectorAll(selector)];
  const names = {
    overview: "概览",
    lights: "灯光",
    music: "音乐",
    interaction: "互动",
    settings: "设置",
  };
  const state = {
    page: "overview",
    online: false,
    board: false,
    simulated: false,
    mode: null,
    frame: null,
    game: null,
    libraryOffset: 0,
    libraryQuery: "",
    libraryTotal: 0,
    libraryRequest: 0,
    music: {},
    socket: null,
    ownChat: null,
  };
  const modes = [
    [0, "关闭灯光", "安静，留给夜晚", "solid", "○"],
    [1, "绯红", "一抹坚定的红", "solid", "●"],
    [2, "深蓝", "沉入一片蓝", "solid", "●"],
    [3, "青绿", "清新一点", "solid", "●"],
    [4, "彩虹漫游", "缓缓流动的色彩", "ambient", "◒"],
    [5, "极光", "把北境带到桌面", "ambient", "≋"],
    [6, "流星", "留住一瞬的光", "ambient", "↗"],
    [7, "满天繁星", "属于你的星空", "ambient", "✦"],
    [8, "色彩呼吸", "让颜色慢慢变化", "ambient", "◉"],
    [9, "雨滴", "听见落雨的节奏", "ambient", "⋮"],
    [10, "水面波纹", "一圈圈荡开", "ambient", "◎"],
    [11, "微笑", "今天也要开心", "character", "⌣"],
    [12, "难过", "也允许低落一会儿", "character", "⌢"],
    [13, "平静", "给思绪留白", "character", "—"],
    [14, "表情轮换", "每一种心情", "character", "☺"],
    [15, "16 列频谱", "看见音乐的频率", "ambient", "▥"],
    [16, "助手反馈", "对话时的光", "interactive", "◈"],
    [17, "牧濑红莉栖", "一直在你身边", "character", "✧"],
    [23, "篝火", "一点暖意", "ambient", "♨"],
    [24, "代码雨", "实验室的另一面", "ambient", "⠿"],
    [26, "指尖追踪", "光跟着手指走", "interactive", "⌖"],
    [27, "光球抓投", "捏住，然后放开", "interactive", "◌"],
    [28, "世界线", "熟悉的彩蛋数字", "interactive", "％"],
    [29, "像素画布", "把灵感画下来", "interactive", "▦"],
    [30, "音乐光环", "声音在光里绽放", "ambient", "◉"],
    [31, "环境微光", "让房间柔和一点", "ambient", "☼"],
  ];
  const modeName = (n) =>
    modes.find((m) => m[0] === n)?.[1] ||
    (n === 25 ? "专注倒计时" : n === 32 ? "街机" : "尚未读取");
  const colors = {
    5: ["#273831", "#9bc6b0"],
    7: ["#292b40", "#a5a9e2"],
    10: ["#24343e", "#87bdcf"],
    17: ["#3e2826", "#e9a18b"],
    1: ["#402626", "#ed8064"],
    2: ["#25304b", "#99afec"],
    3: ["#243b32", "#8dc9a3"],
    23: ["#422d23", "#dcb18b"],
  };
  let toastTimer,
    matrix3d,
    pollTimer,
    lastGeneral = 0,
    lastPro = 0,
    polling = false,
    lastError = "",
    lastMusicError = "",
    libraryDirty = true;
  function notice(message) {
    if (message === "stale_arcade") message = "对局已切换，本次操作已取消。";
    $("toast").textContent = message;
    $("toast").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => ($("toast").hidden = true), 6500);
  }
  const nativeMode = location.protocol === "file:";
  const deviceHealth = new window.DeviceHealth();
  const nativeDevice = nativeMode ? window.nativeDeviceApi(window.arcadeNativeExchange(window.AmadeusNative)) : null;
  let arcadeBinding = null;
  let arcadeService = null;
  let arcadeOnline = false;
  let previewService = false;
  const arcadeTransport = new window.ArcadeTransport(nativeMode ? window.arcadeNativeExchange(window.AmadeusNative) :
    async (command, id, policy) => {
      const path = command.cmd === "frame" ? "/api/arcade/frame" : "/api/arcade";
      const data = command.cmd === "frame" ? undefined : { ...command };
      // Bind queued HTTP controls to the service and selection that produced
      // this gamepad. Native commands keep their existing wire format.
      if (data && arcadeService) data.service_id = arcadeService;
      if (data && arcadeBinding && !["status", "select"].includes(data.action)) {
        data.expected_game = arcadeBinding;
      }
      const reply = await httpApi(path, data, data ? "POST" : "GET", 3000);
      if (!reply || reply.status === "error") throw Error(reply?.error || "请求失败");
      return reply;
    });
  async function api(path, data, method = "POST", timeout = 15000) {
    if (path === "/api/arcade" || path.startsWith("/api/arcade/")) return arcadeRequest(path, data);
    if (nativeMode) {
      return nativeDevice(path, data, method);
    }
    return httpApi(path, data, method, timeout);
  }
  try {
    const params = new URLSearchParams(location.search);
    const pairFromQuery = (params.get("pair") || "").trim();
    if (pairFromQuery) {
      sessionStorage.setItem("kurisu_access_token", pairFromQuery);
      try { localStorage.setItem("kurisu_access_token", pairFromQuery); } catch (_) { }
      params.delete("pair");
      const cleanQuery = params.toString();
      history.replaceState(null, "", location.pathname + (cleanQuery ? "?" + cleanQuery : "") + location.hash);
    } else if (!sessionStorage.getItem("kurisu_access_token")) {
      const savedToken = localStorage.getItem("kurisu_access_token");
      if (savedToken) sessionStorage.setItem("kurisu_access_token", savedToken);
    }
  } catch (_) { }
  const pairStorage = {
    getItem: (k) => {
      try { return sessionStorage.getItem(k) || localStorage.getItem(k); } catch (_) { return sessionStorage.getItem(k); }
    },
    setItem: (k, v) => {
      sessionStorage.setItem(k, v);
      try { localStorage.setItem(k, v); } catch (_) { }
    }
  };
  function getAccessToken() {
    try {
      return (
        (typeof pairStorage !== "undefined" && pairStorage.getItem("kurisu_access_token")) ||
        localStorage.getItem("kurisu_access_token") ||
        sessionStorage.getItem("kurisu_access_token") ||
        state.token ||
        ""
      );
    } catch (_) {
      return state.token || "";
    }
  }
  async function promptPairingToken() {
    const dialog = $("pairDialog"), form = $("pairForm"), input = $("pairTokenInput");
    if (!dialog || typeof dialog.showModal !== "function" || !form || !input) {
      return window.prompt("请输入电脑服务的配对令牌（见电脑端 web-admin-token 文件）");
    }
    return new Promise((resolve) => {
      const finish = (val) => {
        form.onsubmit = null;
        if ($("closePairDialog")) $("closePairDialog").onclick = null;
        if ($("cancelPairBtn")) $("cancelPairBtn").onclick = null;
        dialog.oncancel = null;
        input.value = "";
        if (dialog.open) dialog.close();
        resolve(val);
      };
      input.value = "";
      form.onsubmit = (e) => { e.preventDefault(); finish(input.value.trim()); };
      if ($("closePairDialog")) $("closePairDialog").onclick = () => finish("");
      if ($("cancelPairBtn")) $("cancelPairBtn").onclick = () => finish("");
      dialog.oncancel = () => finish("");
      dialog.showModal();
      setTimeout(() => input.focus(), 30);
    });
  }
  const pairedHttp = window.createPairedHttp({
    fetch: (...args) => fetch(...args), storage: pairStorage,
    prompt: promptPairingToken
  });
  const httpApi = (path, data, method = "POST", timeout = 15000) =>
    pairedHttp(path, {
      method, body: data === undefined ? undefined : JSON.stringify(data),
      headers: data === undefined ? {} : { "Content-Type": "application/json" }
    }, timeout);
  function bind(id, fn) {
    $(id).addEventListener("click", async (e) => {
      const b = e.currentTarget;
      if (b.disabled || b.dataset.busy) return;
      b.dataset.busy = "1";
      b.disabled = true;
      try {
        await fn(e);
      } catch (error) {
        notice(error.message);
      } finally {
        delete b.dataset.busy;
        if (id === "pauseResumeMusic" || id === "stopMusic" ||
            id === "previousMusic" || id === "nextMusic") {
          syncMusicButtons();
        } else {
          b.disabled = b.hasAttribute("data-hardware") && !state.board;
        }
      }
    });
  }
  function markHardware() {
    $$("[data-hardware]").forEach((b) => {
      b.disabled = !state.board || b.dataset.busy === "1";
    });
  }
  function navigate(page, anchor) {
    if (!names[page]) page = "overview";
    if (state.arcadeActive && state.page === "interaction" && page !== "interaction") releaseArcadeControls();
    if (state.page === "interaction" && page !== "interaction") cancelCalibration();
    state.page = page;
    $$(".page").forEach((p) => {
      p.hidden = p.id !== "page-" + page;
      p.classList.toggle("active", !p.hidden);
    });
    $$("[data-page]").forEach((b) => {
      b.classList.toggle("active", b.dataset.page === page);
      if (b.dataset.page === page) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    $("pageTitle").textContent = names[page];
    document.title = `${names[page]} · Amadeus 光影实验室`;
    if (location.hash !== "#" + page)
      history.replaceState(null, "", "#" + page);
    window.scrollTo({ top: 0, behavior: "instant" });
    if (anchor) $(anchor)?.scrollIntoView({ block: "start" });
    if (page === "music" && state.online && libraryDirty)
      loadLibrary().catch((e) => notice(e.message));
    if (page === "lights" && state.frame) renderFrame(state.frame);
  }
  function route() {
    const hash = location.hash.slice(1);
    const aliases = {
      musicLibrary: "music",
      comm: "overview",
      matrix: "lights",
      arcade: "interaction",
      system: "settings",
      mario: "interaction",
      marioContainer: "interaction",
    };
    navigate(aliases[hash] || hash);
    if (hash === "mario" || hash === "marioContainer") {
      setTimeout(() => launchArcadeGame(1), 80);
    }
  }
  $$("[data-page]").forEach(
    (b) => (b.onclick = () => navigate(b.dataset.page)),
  );
  $$("[data-go]").forEach(
    (b) => (b.onclick = () => navigate(b.dataset.go, b.dataset.anchor)),
  );
  window.addEventListener("hashchange", route);
  $("todayLabel").textContent = new Intl.DateTimeFormat("zh-CN", {
    month: "long",
    day: "numeric",
    weekday: "long",
  }).format(new Date());
  function connection(s) {
    // A cached board status must never authorize a microphone after disconnect.
    syncDictation(s);
    if (!nativeMode) {
      const wasOnline = arcadeOnline;
      arcadeOnline = !!s;
      const service = s?.arcade_service || null;
      if (s && (previewService !== !!s.simulated ||
          (arcadeService && service !== arcadeService))) {
        detachGamepad();
      }
      if (!s && (wasOnline || state.arcadeActive || arcadeTransport.pending)) {
        // Keep the pause barrier across a transient disconnect. A fresh
        // status from the same round is not permission to resume input.
        arcadeTransport.detach();
        clearInterval(arcadeHeartbeatTimer);
        clearArcadeInputSources();
        if (state.arcadeActive) updateArcadeBlockedBadge("detached");
      }
      if (s) {
        arcadeService = service;
        previewService = !!s.simulated;
        if (!wasOnline && arcadeTransport.blocked && state.arcadeActive) updateArcadeBlockedBadge();
      }
    }
    s = deviceHealth.observe(s);
    state.controlRetrying = !!s?.control_retrying;
    if (!s?.is_connected || state.controlRetrying || !s.wake_available)
      $("musicVoiceHint").textContent = "可通过网页选歌或发送文字指令。";
    state.online = !!s;
    state.simulated = !!s?.simulated;
    state.board = !!s?.is_connected;
    const text = !s
      ? (nativeMode ? "灯板未连接" : "电脑服务未连接")
      : s.simulated
        ? "演示模式"
        : s.is_connected
          ? (s.control_retrying ? "正在重连设备" : "设备已连接")
          : "服务在线 · 灯板离线";
    $("connectionText").textContent = text;
    $$("[data-connection]").forEach((e) => (e.textContent = text));
    document.body.classList.toggle("connected", state.board);
    $("connectionPill").classList.toggle(
      "offline",
      !state.board || state.simulated,
    );
    $("offlineBanner").hidden = state.board && !state.simulated;
    $("offlineText").textContent = state.simulated
      ? "当前处于演示模式。"
      : state.online
        ? "电脑服务在线，灯板尚未连接。请检查灯板电源与 Wi-Fi。"
        : (nativeMode ? "正在搜寻并连接灯板或电脑服务…" : "电脑服务未连接，请在连接设置中检查地址和网络。");
    $("serverStatus").textContent = state.online ? "服务在线" : "离线";
    $("serverAddress").textContent =
      nativeMode
        ? "手机直连灯板"
        : (s?.lan_url || location.origin);
    $("boardConnection").textContent = s?.simulated
      ? "演示模式"
      : s?.is_connected
        ? "Wi-Fi 已连接"
        : "未连接";
    const wakeReady = Boolean(s?.wake_detector_ready && s?.listener_healthy !== false);
    $("wakeState").textContent = wakeReady
      ? "唤醒检测器就绪"
      : (s?.listener_listening === false && s?.model_ready)
        ? "监听异常 / 未就绪"
        : "未就绪";
    $("audioTransport").textContent = s?.audio_transport
      ? s.audio_transport === "wifi"
        ? "Wi-Fi PCM"
        : s.audio_transport
      : "由电脑服务配置";
    $("voiceState").textContent = s?.simulated
      ? "可直接输入文字体验对话"
      : s?.wake_available && state.board && !s.control_retrying &&
        !state.musicPending && !state.musicUncertain
        ? "对板载麦克风说“助手”即可开始"
        : "可发送文字；板载语音状态见设置";
    if (nativeMode) $("voiceState").textContent = "灯光和街机可直连；AI对话需连接电脑服务";
    $("sendChat").disabled = nativeMode || !state.online || !!state.ownChat;
    markHardware();
    if (!state.board) {
      for (const id of ["previousMusic", "pauseResumeMusic", "nextMusic", "stopMusic"])
        if ($(id)) $(id).disabled = true;
      $$(".play-track").forEach((b) => (b.disabled = true));
    }
    if (!state.board) {
      $("homeFrameEmpty").hidden = $("lightFrameEmpty").hidden = false;
      $("homeFrameEmpty").textContent = $("lightFrameEmpty").textContent =
        "灯板未连接 · 预览暂停";
      $("frameTag").textContent = "预览暂停";
    }
    if (s) {
      const c = s.wifi?.last_command || {};
      const brightness = c.brightness ?? c.state?.brightness;
      syncRange("brightness", brightness, " / 60");
      syncRange("volume", s.volume ?? c.volume, "%");
      syncRange("musicVolume", s.volume ?? c.volume, "%");
    }
  }
  function syncRange(id, value, suffix = "") {
    if (!Number.isFinite(Number(value)) || value == null) return;
    const el = $(id);
    if (el && document.activeElement !== el && el.dataset.busy !== "1") {
      el.value = String(value);
      const valEl = $(id + "Value");
      if (valEl) valEl.textContent = value + suffix;
    }
  }
  function matrix2d(canvas, hex) {
    const c = canvas.getContext("2d"),
      size = canvas.width / 16;
    c.clearRect(0, 0, canvas.width, canvas.height);
    c.fillStyle = "#101217";
    c.fillRect(0, 0, canvas.width, canvas.height);
    for (let i = 0; i < 256; i++) {
      const rgb = [0, 1, 2].map((k) =>
        parseInt(hex?.slice(i * 6 + k * 2, i * 6 + k * 2 + 2) || "00", 16),
      );
      const view = rgb.map((v) =>
        v === 0
          ? 0
          : Math.round(255 * Math.pow(Math.min(1, (v * 3) / 255), 1 / 2.2)),
      );
      const x = (i % 16) * size + size / 2,
        y = Math.floor(i / 16) * size + size / 2;
      c.fillStyle = rgb.some((v) => v > 0)
        ? `rgb(${view.join(",")})`
        : "#22262e";
      c.shadowColor = c.fillStyle;
      c.shadowBlur = rgb.some((v) => v > 0) ? size * 0.45 : 0;
      c.beginPath();
      c.arc(x, y, size * 0.24, 0, Math.PI * 2);
      c.fill();
    }
    c.shadowBlur = 0;
  }
  function renderFrame(f) {
    if (!/^[0-9a-f]{1536}$/i.test(f.pixels || "")) return;
    state.frame = f;
    state.mode = f.mode;
    matrix2d($("homeMatrix"), f.pixels);
    if (state.page === "lights") {
      matrix2d($("matrixCanvas"), f.pixels);
      if (matrix3d && !$("view").hidden) matrix3d.update(f.pixels);
    }
    const source = state.simulated
      ? "演示画面"
      : "实时画面";
    $("frameTag").textContent = state.simulated ? "演示画面" : "实时同步";
    $("homeFrameEmpty").hidden = $("lightFrameEmpty").hidden = true;
    $("frameSource").textContent = `${source} · 帧 ${f.frame_id ?? "—"}`;
    $("modeName").textContent = $("currentModeLabel").textContent = modeName(
      f.mode,
    );
    $$("[data-mode]").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.mode) === f.mode);
      b.setAttribute("aria-pressed", String(Number(b.dataset.mode) === f.mode));
    });
    state.game = state.arcadeActive ? "arcade" : null;
    $("gameState").textContent = state.arcadeActive ? ARCADE_TITLE_MAP[state.arcadeGid] || "街机" : "选择游戏开始";
    $$("[data-game]").forEach((b) =>
      b.classList.toggle("active", state.arcadeActive ? Number(b.dataset.arcadeId) === state.arcadeGid : b.dataset.game === state.game),
    );
    if ($("marioContainer")) {
      $("marioContainer").style.display = state.arcadeActive ? "flex" : "none";
    }
    if (f.brightness != null) syncRange("brightness", f.brightness, " / 60");
    $("countdownState").textContent =
      f.mode === 25 ? "计时画面显示中" : "尚未开始 / 已结束";
  }
  async function setMode(mode) {
    if ([19, 20, 21, 22].includes(mode)) return launchArcadeGame(mode < 21 ? 33 : 41);
    if (state.arcadeActive) {
      await api("/api/arcade", { action: "exit" });
      detachGamepad();
    }
    await api("/api/mode", { mode });
    notice(`已切换至：${modeName(mode)}`);
    lastPro = 0;
  }
  function modeClick(e) {
    const b = e.currentTarget;
    if (b.disabled || b.dataset.busy) return;
    b.dataset.busy = "1";
    b.disabled = true;
    setMode(Number(b.dataset.mode))
      .catch((e) => notice(e.message))
      .finally(() => {
        delete b.dataset.busy;
        markHardware();
      });
  }
  function renderEffects() {
    const category = $("effectCategory").value;
    $("effectGrid").replaceChildren();
    for (const m of modes.filter(
      (m) => category === "all" || m[3] === category,
    )) {
      const b = document.createElement("button");
      b.className = "effect-card";
      b.dataset.mode = m[0];
      b.setAttribute("data-hardware", "");
      const [bg, fg] = colors[m[0]] || ["#302b33", "#c8a3b4"];
      b.style.setProperty("--scene-bg", bg);
      b.style.setProperty("--scene-color", fg);
      const icon = document.createElement("span");
      icon.className = "effect-icon";
      icon.textContent = m[4];
      const title = document.createElement("strong");
      title.textContent = m[1];
      const sub = document.createElement("small");
      sub.textContent = m[2];
      b.append(icon, title, sub);
      b.addEventListener("click", modeClick);
      b.classList.toggle("active", state.mode === m[0]);
      $("effectGrid").append(b);
    }
    markHardware();
  }
  for (const n of [7, 5, 10, 17]) {
    const m = modes.find((m) => m[0] === n),
      b = document.createElement("button");
    b.className = "scene-card";
    b.dataset.mode = n;
    b.setAttribute("data-hardware", "");
    const [bg, fg] = colors[n];
    b.style.setProperty("--scene-bg", bg);
    b.style.setProperty("--scene-color", fg);
    const icon = document.createElement("span");
    icon.className = "scene-icon";
    icon.textContent = m[4];
    const copy = document.createElement("span"),
      title = document.createElement("strong"),
      sub = document.createElement("small"),
      arrow = document.createElement("span");
    title.textContent = m[1];
    sub.textContent = m[2];
    arrow.className = "scene-arrow";
    arrow.textContent = "↗";
    copy.append(title, sub);
    b.append(icon, copy, arrow);
    $("quickScenes").append(b);
  }
  $$("[data-mode]").forEach((b) => b.addEventListener("click", modeClick));
  $("effectCategory").onchange = renderEffects;
  renderEffects();
  let volumeDebounce = null;
  function handleVolumeInput(val) {
    const num = Number(val);
    if (!Number.isFinite(num)) return;
    const vEl = $("volume");
    if (vEl) vEl.value = String(num);
    const vvEl = $("volumeValue");
    if (vvEl) vvEl.textContent = num + "%";
    const mvEl = $("musicVolume");
    if (mvEl) mvEl.value = String(num);
    const mvvEl = $("musicVolumeValue");
    if (mvvEl) mvvEl.textContent = num + "%";

    clearTimeout(volumeDebounce);
    volumeDebounce = setTimeout(async () => {
      try {
        await api("/api/volume", { volume: num });
      } catch (_) { }
    }, 70);
  }

  async function handleVolumeCommit(val) {
    const num = Number(val);
    if (!Number.isFinite(num)) return;
    clearTimeout(volumeDebounce);
    try {
      await api("/api/volume", { volume: num });
      notice("扬声器音量已确认 (" + num + "%)");
    } catch (error) {
      notice(error.message);
    } finally {
      lastGeneral = 0;
    }
  }

  $("brightness").oninput = () =>
    ($("brightnessValue").textContent = $("brightness").value + " / 60");
  $("brightness").onchange = async () => {
    const e = $("brightness");
    e.dataset.busy = "1";
    try {
      await api("/api/cmd", { cmd: "brightness", val: Number(e.value) });
      notice("灯光亮度已确认");
    } catch (error) {
      notice(error.message);
    } finally {
      delete e.dataset.busy;
      lastGeneral = 0;
    }
  };

  for (const volId of ["volume", "musicVolume"]) {
    const el = $(volId);
    if (el) {
      el.oninput = (e) => handleVolumeInput(e.target.value);
      el.onchange = (e) => handleVolumeCommit(e.target.value);
    }
  }
  async function timer(seconds) {
    if (!Number.isInteger(seconds) || seconds < 1 || seconds > 86400)
      throw Error("计时范围为 1–86400 秒");
    const selection = arcadeSelection;
    await api("/api/cmd", { cmd: "countdown", seconds });
    if (state.arcadeActive && !state.arcadeSimulated && selection === arcadeSelection) detachGamepad();
    notice("倒计时已确认");
  }
  $$("[data-timer]").forEach(
    (b) =>
    (b.onclick = () =>
      timer(Number(b.dataset.timer)).catch((e) => notice(e.message))),
  );
  $("timerForm").onsubmit = (e) => {
    e.preventDefault();
    if (state.board)
      timer(Number($("seconds").value)).catch((e) => notice(e.message));
  };
  bind("stopTimer", async () => {
    await api("/api/cmd", { cmd: "stop_countdown" });
    notice("已停止倒计时");
  });
  $$("[data-preview]").forEach(
    (b) =>
    (b.onclick = () => {
      try {
        const three = b.dataset.preview === "3d";
        if (three && !matrix3d) matrix3d = new Matrix3D($("view"));
        $("view").hidden = !three;
        $("matrixCanvas").hidden = three;
        $("exposureControl").hidden = !three;
        $$("[data-preview]").forEach((x) => {
          x.classList.toggle("active", x === b);
          x.setAttribute("aria-pressed", String(x === b));
        });
        if (state.frame) renderFrame(state.frame);
      } catch (e) {
        notice(e.message);
      }
    }),
  );
  $("previewExposure").oninput = () => {
    if (matrix3d) {
      matrix3d.exposure = Number($("previewExposure").value);
      matrix3d.draw();
    }
  };
  function addMessage(role, text, musicAttempt) {
    const d = document.createElement("div");
    d.className = "chat-message " + role;
    const name = document.createElement("span"),
      p = document.createElement("p");
    name.textContent = role === "user" ? "你" : "红莉栖";
    p.textContent = text;
    if (musicAttempt && text.startsWith("已提交")) p.dataset.musicAttempt = musicAttempt;
    d.append(name, p);
    $("chatLog").append(d);
    while ($("chatLog").children.length > 80)
      $("chatLog").firstElementChild.remove();
    $("chatLog").scrollTop = $("chatLog").scrollHeight;
  }
  $("startConversation").onclick = () => {
    $("conversationCard").scrollIntoView({
      behavior: "smooth",
      block: "center",
    });
    $("chatInput").focus({ preventScroll: true });
  };
  $$("[data-prompt]").forEach(
    (b) =>
    (b.onclick = () => {
      $("chatInput").value = b.dataset.prompt;
      $("chatInput").focus();
    }),
  );
  $("chatForm").onsubmit = async (e) => {
    e.preventDefault();
    const message = $("chatInput").value.trim();
    if (!message || state.ownChat || !state.online) return;
    state.ownChat = message;
    $("sendChat").disabled = true;
    $("chatInput").value = "";
    addMessage("user", message);
    $("chatStatus").textContent = "正在处理，请稍候…";
    try {
      const r = await api("/api/chat", { message }, "POST", 120000);
      addMessage("assistant", r.reply || "暂时没有收到回复", r.music_attempt);
      if (r.model_error) {
        $("chatStatus").textContent = "模型状态：" + r.model_error;
      } else if (r.translation_error) {
        $("chatStatus").textContent = "翻译状态：" + r.translation_error;
      } else if (r.tts_error) {
        $("chatStatus").textContent = "语音合成状态：" + r.tts_error;
      } else {
        $("chatStatus").textContent = "回复已收到";
      }
    } catch (error) {
      $("chatStatus").textContent = error.message;
      notice(error.message);
    } finally {
      state.ownChat = null;
      $("sendChat").disabled = !state.online;
      lastPro = 0;
    }
  };
  // Optional browser dictation remains separate from the validated board microphone.
  const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
  let dictation = null;
  let dictationAllowed = false;
  function syncDictation(service) {
    const button = $("browserMic");
    dictationAllowed = Speech && window.isSecureContext && !nativeMode &&
      !navigator.userAgent.includes("AmadeusAndroid") && !document.hidden &&
      service?.status === "online" && service.simulated === false;
    button.hidden = button.disabled = !dictationAllowed;
    if (!dictationAllowed && dictation) {
      const previous = dictation;
      dictation = null;
      button.setAttribute("aria-pressed", "false");
      $("chatStatus").textContent = "";
      try { previous.abort(); } catch (_) { /* Already ended. */ }
    }
  }
  $("browserMic").onclick = () => {
    const button = $("browserMic");
    if (!dictationAllowed || document.hidden) return;
    if (dictation) {
      dictation.stop();
      return;
    }
    try {
      const current = new Speech();
      dictation = current;
      current.lang = "zh-CN";
      current.interimResults = false;
      current.onresult = (e) => {
        if (dictation !== current) return;
        $("chatInput").value = e.results[0][0].transcript;
        $("chatStatus").textContent = "语音已填入，点击发送才会执行。";
      };
      current.onerror = (e) => {
        if (dictation !== current) return;
        $("chatStatus").textContent = "浏览器语音输入不可用：" + e.error;
      };
      current.onend = () => {
        if (dictation !== current) return;
        dictation = null;
        button.setAttribute("aria-pressed", "false");
      };
      current.start();
      button.setAttribute("aria-pressed", "true");
      $("chatStatus").textContent = "浏览器语音输入中；识别服务由浏览器提供。";
    } catch (error) {
      dictation = null;
      notice(error.message);
    }
  };
  function openSocket() {
    if (location.protocol === "file:" || state.socket) return;
    const ws = new WebSocket(
      (location.protocol === "https:" ? "wss:" : "ws:") +
      "//" +
      location.host +
      "/ws",
    );
    state.socket = ws;
    ws.onmessage = (e) => {
      try {
        const v = JSON.parse(e.data);
        if (v.type === "chat_reply" && v.user !== state.ownChat) {
          if (v.user) addMessage("user", v.user);
          addMessage("assistant", v.text || "", v.music_attempt);
        }
        if (["mode_changed", "countdown_started"].includes(v.type)) lastPro = 0;
      } catch (_) {
        /* Ignore malformed telemetry. */
      }
    };
    ws.onerror = () => ws.close();
    ws.onclose = () => {
      if (state.socket === ws) state.socket = null;
    };
  }
  const time = (s) =>
    `${String(Math.floor(Math.max(0, s || 0) / 60)).padStart(2, "0")}:${String(Math.floor(Math.max(0, s || 0) % 60)).padStart(2, "0")}`;
  function syncMusicButtons() {
    const m = state.music;
    const waiting = !state.board || state.musicPending || state.musicUncertain || m.transitioning;
    const toggle = $("pauseResumeMusic");
    toggle.disabled = !!(waiting || toggle.dataset.busy || (!m.running && !m.paused && !m.current));
    $("stopMusic").disabled = !state.board || !!$("stopMusic").dataset.busy ||
      (!m.running && !m.paused && !m.stop_pending);
    for (const id of ["previousMusic", "nextMusic"])
      $(id).disabled = !state.board || !!$(id).dataset.busy || !m.queue_count;
  }

  async function musicChange(request) {
    // Only a non-overlapping command can publish its own reply. Otherwise
    // the next poll after all writers have settled decides the visible state.
    const revision = state.musicRevision = (state.musicRevision || 0) + 1;
    state.musicPending = (state.musicPending || 0) + 1;
    const single = state.musicPending === 1;
    state.musicUncertain = true;
    syncMusicButtons();
    if (!state.simulated && !nativeMode)
      $("voiceState").textContent = "正在确认收音状态，可发送文字。";
    $("musicVoiceHint").textContent = "正在等待播放状态确认。";
    try {
      const result = await request();
      if (single && revision === state.musicRevision && typeof result.running === "boolean" &&
          !result.transitioning) {
        state.musicUncertain = false;
        updateMusic(result);
      }
      return revision === state.musicRevision ? result : null;
    } finally {
      // A general status read can also have started while the write was in flight.
      if (--state.musicPending === 0) state.musicRevision++;
      lastPro = 0;
      syncMusicButtons();
    }
  }

  function updateMusic(m = {}) {
    state.music = m;
    if (state.seekGesture && (m.transitioning || state.seekGesture.token !== m.seek_token)) {
      state.seekGesture = null;
      state.seekingMusic = false;
      notice("播放状态已改变，本次定位未执行。");
    }
    const canWake = state.board && !state.controlRetrying && !state.musicUncertain &&
      !m.transitioning && m.wake_available;
    if (!state.simulated && typeof m.wake_available === "boolean")
      $("voiceState").textContent = canWake
        ? "对板载麦克风说“助手”即可开始"
        : "可发送文字；板载语音状态见设置";
    $$(".track-row").forEach((row) => {
      row.classList.toggle("active", row.dataset.track === m.current?.id);
      row.querySelector("button").disabled = !state.board;
    });
    const current = m.current;
    $("nowPlaying").textContent =
      m.transitioning ? "正在更新播放状态…" :
        current?.title || (m.running || m.paused ? "临时音源" : "选一首喜欢的歌");
    $("nowArtist").textContent = current
      ? current.artist || current.filename || "本地曲库"
      : "由板载扬声器播放，灯光随音乐律动";
    $("playerState").textContent = m.stop_pending
      ? "STOP UNCONFIRMED"
      : m.transitioning ? "UPDATING PLAYBACK"
      : m.running
        ? state.simulated
          ? "SIMULATED PLAYBACK"
          : m.sending ? "SENDING AUDIO" : "PREPARING AUDIO"
        : m.paused
          ? "PAUSED"
          : current
            ? "PLAYBACK STOPPED"
            : "READY WHEN YOU ARE";
    document
      .querySelector(".music-player")
      .classList.toggle("playing", !!m.running);
    if (!state.seekingMusic) {
      $("musicProgress").max = Math.max(1, m.duration || 0);
      $("musicProgress").value = m.position || 0;
      $("musicTime").textContent = time(m.position) + " / " + time(m.duration);
    }
    for (const [id, value] of [
      ["musicOrder", m.order],
      ["musicRepeat", m.repeat],
    ])
      if (value && document.activeElement !== $(id)) $(id).value = value;
    const visual = $("musicVisual");
    visual.disabled = !!(m.paused || m.stop_pending);
    visual.title = visual.disabled ? "续播后可切换音乐灯效" : "";
    if ((m.running || m.paused) && typeof m.visual_fluid === "boolean" && !state.changingVisual)
      visual.value = m.visual_fluid ? "fluid" : "spectrum";
    const boost = $("musicBoost");
    const gain = Number(m.gain);
    if (boost && gain > 0 && gain <= 5 && document.activeElement !== boost) {
      const preset = Array.from(boost.options).find((o) => !o.dataset.custom && Number(o.value) === gain);
      let custom = boost.querySelector("option[data-custom]");
      if (preset) {
        custom?.remove();
        boost.value = preset.value;
      } else {
        if (!custom) {
          custom = document.createElement("option");
          custom.dataset.custom = "true";
          boost.appendChild(custom);
        }
        custom.value = String(gain);
        custom.textContent = "自定义 " + gain;
        boost.value = custom.value;
      }
    }
    $("previousMusic").disabled = $("nextMusic").disabled =
      !state.board || !m.queue_count;
    if ($("pauseResumeMusic")) {
      $("pauseResumeMusic").disabled = !state.board || !!m.transitioning ||
        (!m.running && !m.paused && !m.current);
      const icon = $("pauseResumeIcon");
      if (icon) icon.setAttribute("href", m.running ? "#i-pause" : "#i-play");
      $("pauseResumeMusic").setAttribute("aria-label", m.running ? "暂停音乐" : "继续播放");
    }
    $("stopMusic").disabled = !state.board || (!m.running && !m.paused && !m.stop_pending);
    $("musicVoiceHint").textContent = m.transitioning || m.stop_pending
      ? "正在等待播放状态确认。"
      : m.running
      ? canWake && m.voice_wake
        ? "播放中先说“助手”，音乐停止后可说“下一首”或继续点歌。"
        : "播放中可通过网页切歌；当前没有启用音乐唤醒监听。"
      : canWake
        ? "对板子说“助手”，再说“播放＋歌名”“播放某位歌手的歌”或“单曲循环”。"
        : "可通过网页选歌或发送文字指令。";
    if (m.transitioning) return;
    const l = m.library || {};
    if (l.catalog_revision && l.catalog_revision !== state.catalogRevision) {
      // Another client may have rescanned the same directory. Retire both
      // the visible rows and any search still returning the previous page.
      state.catalogRevision = l.catalog_revision;
      state.libraryRequest++;
      state.libraryOffset = 0;
      libraryDirty = true;
      $("libraryTracks").replaceChildren();
      $("libraryPageState").textContent = "正在更新曲目…";
      $("libraryPreviousPage").disabled = $("libraryNextPage").disabled = true;
    }
    $("libraryCount").textContent = l.count ?? "—";
    $("librarySettingsCount").textContent = l.root
      ? `${l.count || 0} 首`
      : "未配置";
    const message =
      l.error ||
      (l.scanning
        ? "正在扫描曲库…"
        : l.root
          ? `共 ${l.count || 0} 首 · 音乐原文件保持原位`
          : "尚未配置曲库，请到设置中添加电脑上的音乐文件夹");
    $("libraryState").textContent = $("librarySettingsState").textContent =
      message;
    if (document.activeElement !== $("libraryRoot") && l.root)
      $("libraryRoot").value = l.root;
    if (m.error && m.music_attempt && !m.stop_pending) {
      for (const p of $$("#chatLog [data-music-attempt]")) {
        if (p.dataset.musicAttempt !== m.music_attempt) continue;
        p.textContent += "。播放未确认：" + m.error;
        delete p.dataset.musicAttempt;
      }
    }
    if (m.error && m.error !== lastMusicError) notice(m.error);
    lastMusicError = m.error || "";
  }
  async function loadLibrary() {
    const serial = ++state.libraryRequest,
      query = state.libraryQuery,
      offset = state.libraryOffset;
    $("libraryPageState").textContent = "正在读取…";
    const r = await api(
      "/api/pro/library?" +
      new URLSearchParams({ q: query, offset: String(offset), limit: "30" }),
      undefined,
      "GET",
    );
    if (serial !== state.libraryRequest) return;
    if (offset && (r.catalog_revision !== state.catalogRevision || offset >= r.total)) {
      state.libraryOffset = 0;
      libraryDirty = true;
      $("libraryTracks").replaceChildren();
      return loadLibrary();
    }
    state.catalogRevision = r.catalog_revision;
    state.libraryTotal = r.total;
    libraryDirty = !!r.scanning;
    $("libraryTracks").replaceChildren();
    for (const [index, t] of r.items.entries()) {
      const row = document.createElement("div");
      row.className = "track-row";
      row.dataset.track = t.id;
      row.classList.toggle("active", state.music.current?.id === t.id);
      const number = document.createElement("span");
      number.className = "track-index";
      number.textContent = String(offset + index + 1).padStart(2, "0");
      const meta = document.createElement("div");
      meta.className = "track-meta";
      const title = document.createElement("strong"),
        artist = document.createElement("small");
      title.textContent = t.title;
      artist.textContent = t.artist || t.filename || "本地音乐";
      meta.append(title, artist);
      const b = document.createElement("button");
      b.className = "play-track";
      b.setAttribute(
        "aria-label",
        "播放 " + (t.artist ? t.artist + " — " : "") + t.title,
      );
      b.innerHTML = '<svg><use href="#i-play"/></svg>';
      b.disabled = !state.board;
      b.onclick = async () => {
        b.disabled = true;
        try {
          const result = await musicChange(() => api("/api/pro/music", {
            track_id: t.id,
            visual: $("musicVisual").value,
            scope: query,
          }));
          if (result) notice(result.error || (state.simulated ? "模拟点播已提交" : "已提交播放请求：" + t.title));
          lastPro = 0;
        } catch (e) {
          notice(e.message);
        } finally {
          b.disabled = !state.board;
        }
      };
      row.append(number, meta, b);
      $("libraryTracks").append(row);
    }
    if (!r.items.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = r.scanning
        ? "曲库正在扫描，请稍候刷新"
        : r.error ||
        (!r.root
          ? "先到设置添加你的电脑音乐文件夹"
          : "没有找到匹配的歌曲，试试歌名或歌手的一部分");
      $("libraryTracks").append(empty);
    }
    $("libraryCount").textContent = r.count ?? 0;
    $("libraryPageState").textContent =
      `匹配 ${r.total} 首${r.total ? " · " + (offset + 1) + "–" + (offset + r.items.length) : ""}`;
    $("libraryPreviousPage").disabled = offset === 0;
    $("libraryNextPage").disabled = offset + 30 >= r.total;
    if (document.activeElement !== $("libraryRoot"))
      $("libraryRoot").value = r.root || "";
  }
  $("librarySearchForm").onsubmit = (e) => {
    e.preventDefault();
    state.libraryQuery = $("libraryQuery").value.trim();
    state.libraryOffset = 0;
    loadLibrary().catch((e) => notice(e.message));
  };
  bind("clearLibrarySearch", () => {
    state.libraryQuery = "";
    state.libraryOffset = 0;
    $("libraryQuery").value = "";
    return loadLibrary();
  });
  bind("libraryPreviousPage", () => {
    state.libraryOffset = Math.max(0, state.libraryOffset - 30);
    return loadLibrary();
  });
  bind("libraryNextPage", () => {
    state.libraryOffset += 30;
    return loadLibrary();
  });
  async function scanLibrary(configure = false) {
    const r = await musicChange(() => api(
      "/api/pro/library",
      configure
        ? { action: "configure", root: $("libraryRoot").value.trim() }
        : { action: "scan" },
      "POST",
      60000,
    ));
    if (!r) return;
    if (r.error) throw Error(r.error);
    state.libraryOffset = 0;
    await loadLibrary();
    notice(`曲库已更新，共 ${r.count || 0} 首`);
    lastPro = 0;
  }
  bind("configureLibrary", () => scanLibrary(true));
  bind("rescanLibrary", () => scanLibrary());
  bind("rescanLibrarySettings", () => scanLibrary());
  for (const [id, action] of [
    ["previousMusic", "previous"],
    ["nextMusic", "next"],
    ["stopMusic", "stop"],
  ])
    bind(id, async () => {
      await musicChange(() => api("/api/pro/music", { action }));
    });
  if ($("pauseResumeMusic")) {
    bind("pauseResumeMusic", async () => {
      const action = state.music.running ? "pause" : "resume";
      const result = await musicChange(() => api("/api/pro/music", { action }));
      if (result) notice(result.error || (action === "pause" ? "音乐已暂停" : "已提交续播请求"));
    });
  }
  const progEl = $("musicProgress");
  if (progEl) {
    const calcSeekSeconds = (e) => {
      const dur = state.seekGesture?.duration;
      if (!dur || dur <= 0) return null;
      const rect = progEl.getBoundingClientRect();
      if (!rect.width) return null;
      const clientX = e.touches?.[0]?.clientX ?? e.changedTouches?.[0]?.clientX ?? e.clientX;
      const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
      return Math.round(ratio * dur * 10) / 10;
    };
    progEl.addEventListener("pointerdown", (e) => {
      if (!state.board || state.seekingMusic) return;
      const {seek_token: token, duration} = state.music;
      if (state.musicPending || state.musicUncertain || !token || !(duration > 0)) {
        notice("当前播放状态不可定位，本次定位未执行。");
        return;
      }
      state.seekGesture = {token, duration, pointer: e.pointerId};
      state.seekingMusic = true;
      try { progEl.setPointerCapture(e.pointerId); } catch (_) { }
      const sec = calcSeekSeconds(e);
      if (sec !== null) {
        progEl.value = sec;
        $("musicTime").textContent = time(sec) + " / " + time(state.music.duration);
      }
    });
    progEl.addEventListener("pointermove", (e) => {
      if (state.seekGesture?.pointer !== e.pointerId || !state.seekingMusic) return;
      const sec = calcSeekSeconds(e);
      if (sec !== null) {
        progEl.value = sec;
        $("musicTime").textContent = time(sec) + " / " + time(state.music.duration);
      }
    });
    const finishSeek = async (e) => {
      const gesture = state.seekGesture;
      if (!gesture || gesture.pointer !== e.pointerId) return;
      const sec = calcSeekSeconds(e);
      state.seekGesture = null;
      state.seekingMusic = false;
      if (sec === null || !state.board || state.musicUncertain || state.musicPending ||
          gesture.token !== state.music.seek_token) {
        lastPro = 0;
        notice("播放状态已改变，本次定位未执行。");
        return;
      }
      try {
        const result = await musicChange(() => api("/api/pro/music", {
          action: "seek", position: sec, seek_token: gesture.token,
        }));
        if (result) notice(result.error || ("已请求跳转至 " + time(result.position)));
      } catch (err) {
        notice(err.message);
      }
    };
    progEl.addEventListener("pointerup", finishSeek);
    progEl.addEventListener("pointercancel", (e) => {
      if (!state.seekGesture || state.seekGesture.pointer !== e.pointerId) return;
      state.seekGesture = null;
      state.seekingMusic = false;
      progEl.value = state.music.position || 0;
      $("musicTime").textContent = time(state.music.position) + " / " + time(state.music.duration);
    });
  }
  for (const id of ["musicOrder", "musicRepeat"])
    $(id).onchange = () =>
      api("/api/pro/music", {
        action: "options",
        order: $("musicOrder").value,
        repeat: $("musicRepeat").value,
      }).catch((e) => notice(e.message));
  if ($("musicBoost")) {
    $("musicBoost").onchange = () => {
      const val = Number($("musicBoost").value);
      api("/api/pro/music", { action: "gain", gain: val })
        .then(() => notice("已设置增益 " + val + "×，下次播放、续播或跳转播放时生效"))
        .catch((e) => notice(e.message));
    };
  }
  $("musicVisual").onchange = async () => {
    const visual = $("musicVisual");
    if (visual.disabled || !state.music.running) return;
    const fluid = visual.value === "fluid";
    state.changingVisual = true;
    try {
      await api("/api/mode", { mode: fluid ? 30 : 15 });
      lastPro = 0;
    } catch (e) {
      visual.value = state.music.visual_fluid ? "fluid" : "spectrum";
      notice(e.message);
    } finally {
      state.changingVisual = false;
    }
  };
  bind("playUrl", async () => {
    const url = new URL($("musicUrl").value);
    if (!["http:", "https:"].includes(url.protocol))
      throw Error("请输入 HTTP(S) 音频直链");
    await api("/api/pro/music", {
      url: url.href,
      visual: $("musicVisual").value,
    });
    notice("音源已提交");
    lastPro = 0;
  });
  $("musicFile").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      if (!state.board) throw Error("请先连接灯板");
      if (file.size > 20 * 1024 * 1024) throw Error("临时上传不能超过 20 MiB");
      const result = await musicChange(() => pairedHttp("/api/pro/music-upload?visual=" +
        encodeURIComponent($("musicVisual").value), { method: "POST", body: file }));
      if (result) notice(state.simulated ? "模拟音源已提交" : "已提交播放请求");
      lastPro = 0;
    } catch (error) {
      notice(error.message);
    } finally {
      e.target.value = "";
    }
  };
  function drawMarioFrame(canvas, hex) {
    if (!canvas || !hex || hex.length < 1536) return;
    const ctx = canvas.getContext("2d");
    const sz = canvas.width / 16;
    ctx.fillStyle = "#0c1017";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    for (let i = 0; i < 256; i++) {
      const r = parseInt(hex.slice(i * 6, i * 6 + 2), 16) || 0;
      const g = parseInt(hex.slice(i * 6 + 2, i * 6 + 4), 16) || 0;
      const b = parseInt(hex.slice(i * 6 + 4, i * 6 + 6), 16) || 0;
      const x = (i % 16) * sz;
      const y = Math.floor(i / 16) * sz;
      if (r === 0 && g === 0 && b === 0) {
        ctx.fillStyle = "#121822";
        ctx.fillRect(x + 1, y + 1, sz - 2, sz - 2);
      } else {
        ctx.fillStyle = `rgb(${r},${g},${b})`;
        ctx.fillRect(x + 1, y + 1, sz - 2, sz - 2);
      }
    }
  }

  // =========================================================================
  // 统一 100 款点阵街机游戏核心控制器 (ESP32 唯一权威来源，全链路响应式联动)
  // =========================================================================
  const ARCADE_CATALOG_100 = [
    [1, "A", "超级马里奥", "Super Mario Bros."],
    [2, "A", "涂鸦跳跃", "Doodle Jump"],
    [3, "A", "空中冲刺", "Celeste Dash"],
    [4, "A", "重力翻转", "VVVVVV Flip"],
    [5, "A", "挖洞夺金", "Lode Runner"],
    [6, "A", "泡泡捕敌", "Bubble Bobble"],
    [7, "A", "深井射击", "Downwell"],
    [8, "A", "蓄力跳跃", "Jump King"],
    [9, "B", "飞翔小鸟", "Flappy Bird 16"],
    [10, "B", "堆叠大师", "Stack Master"],
    [11, "B", "恐龙跑酷", "Dino Runner"],
    [12, "B", "旋盘投刀", "Knife Hit"],
    [13, "B", "摆锤投球", "Pendulum Drop"],
    [14, "B", "轨道跃迁", "Orbit Hop"],
    [15, "C", "闪灯记忆", "Simon Says"],
    [16, "C", "打地鼠", "Whack-A-Mole"],
    [17, "C", "四轨节奏", "Rhythm Lanes"],
    [18, "C", "红灯绿灯", "Red Light Green"],
    [19, "C", "猜球杯", "Shell Shuffle"],
    [20, "D", "双人乒乓", "Pong 1972"],
    [21, "D", "经典打砖块", "Breakout 1976"],
    [22, "D", "迷你弹珠台", "Mini Pinball"],
    [23, "D", "空气曲棍球", "Air Hockey"],
    [24, "D", "弹珠撞靶", "Peggle Bounce"],
    [25, "D", "滚珠平衡迷宫", "Tilt Labyrinth"],
    [26, "E", "太空侵略者", "Space Invaders 1978"],
    [27, "E", "小行星", "Asteroids"],
    [28, "E", "导弹指挥官", "Missile Command"],
    [29, "E", "百足蜈蚣", "Centipede"],
    [30, "E", "打鸭子", "Duck Hunt"],
    [31, "E", "双向射击", "Robotron 2084"],
    [32, "E", "横向防卫", "Defender"],
    [33, "F", "经典贪吃蛇", "Classic Snake"],
    [34, "F", "吃豆人", "Pac-Man 1980"],
    [35, "F", "落石夺宝", "Boulder Dash"],
    [36, "F", "地下充气战", "Dig Dug"],
    [37, "F", "染色跳格", "Q*bert"],
    [38, "F", "炸弹人", "Bomberman 1983"],
    [39, "F", "迷雾探索迷宫", "Fog Maze"],
    [40, "F", "镜像双人迷宫", "Mirror Twins"],
    [41, "G", "俄罗斯方块", "Tetris"],
    [42, "G", "彩球连锁", "Puyo Puyo"],
    [43, "G", "2048滑块", "Neon 2048"],
    [44, "G", "宝石迷阵", "Bejeweled"],
    [45, "G", "同色消块", "SameGame"],
    [46, "G", "合成大西瓜", "Suika Merge"],
    [47, "G", "九宫拼块", "Blockudoku"],
    [48, "G", "三合镇", "Triple Town"],
    [49, "H", "灭灯谜题", "Lights Out"],
    [50, "H", "四色迷你数独", "Color Sudoku"],
    [51, "H", "同色连线", "Flow Free"],
    [52, "H", "管道旋转接水", "Pipe Connect"],
    [53, "H", "汉诺塔", "Tower of Hanoi"],
    [54, "I", "推箱子", "Sokoban 1982"],
    [55, "I", "镜面激光", "Mirror Laser"],
    [56, "I", "数字华容道", "15 Sliding Puzzle"],
    [57, "I", "移车出库", "Rush Hour"],
    [58, "I", "编程机器人", "Robo Programmer"],
    [59, "I", "割绳子", "Cut the Rope"],
    [60, "I", "传送门谜题", "Portal Grid"],
    [61, "J", "四子棋", "Connect Four"],
    [62, "J", "黑白棋", "Reversi"],
    [63, "J", "五子棋", "Gomoku"],
    [64, "J", "西洋跳棋", "Checkers"],
    [65, "J", "点格棋", "Dots and Boxes"],
    [66, "J", "海战棋", "Battleship"],
    [67, "J", "围墙棋", "Quoridor"],
    [68, "K", "颜色密码", "Mastermind"],
    [69, "K", "Nim取石子", "Nim Strategy"],
    [70, "K", "连通染色", "Flood-It"],
    [71, "K", "单人孔明棋", "Peg Solitaire"],
    [72, "K", "Hex连通棋", "Hex Connection"],
    [73, "K", "飞行棋", "Ludo Race"],
    [74, "L", "变道赛车", "Highway Racer 1979"],
    [75, "L", "滑雪绕旗", "Alpine Slalom"],
    [76, "L", "迷你高尔夫", "Mini Golf"],
    [77, "L", "保龄球", "Ten-Pin Bowling"],
    [78, "L", "棒球击打", "Home Run Derby"],
    [79, "L", "足球点球", "Penalty Shootout"],
    [80, "M", "Tron光线摩托", "Tron Light Cycles"],
    [81, "M", "Qix圈地", "Qix Territory"],
    [82, "M", "坦克抛物线对轰", "Tank Artillery"],
    [83, "M", "路径塔防", "Path Tower Defense"],
    [84, "M", "节点征服", "Node Conquest"],
    [85, "M", "旅鼠拯救", "Lemmings Rescue"],
    [86, "N", "小农场", "Tiny Harvest"],
    [87, "N", "交通灯管理", "Traffic Control"],
    [88, "N", "机场降落引导", "Flight Control"],
    [89, "N", "消防灭火", "Fire Brigade"],
    [90, "N", "传送带工厂", "Conveyor Factory"],
    [91, "O", "电线迷宫", "Steady Wire Loop"],
    [92, "O", "水果忍者", "Fruit Ninja"],
    [93, "O", "黑洞吞噬", "Hole.io"],
    [94, "O", "钩爪摆荡", "Grapple Swing"],
    [95, "O", "旋转避壁", "Super Hexagon"],
    [96, "O", "冰面滑行迷宫", "Ice Slide Maze"],
    [97, "P", "青蛙过河", "Frogger 1981"],
    [98, "P", "月球着陆", "Lunar Lander"],
    [99, "P", "自动攻击生存", "Pixel Survivor"],
    [100, "P", "翻牌配对", "Memory Match"],
    [101, "A", "微光纪元", "MicroLight"]
  ];
  const ARCADE_TITLE_MAP = Object.fromEntries(ARCADE_CATALOG_100.map(([id, , zh, en]) => [id, `[#${String(id).padStart(3, "0")}] ${zh} (${en})`]));
  let arcadeHeartbeatTimer = null;
  let arcadeSelection = 0;
  let activeControlType = 3;

  function filterArcadeCatalog() {
    const cat = $("arcadeCategoryFilter")?.value || "all";
    const q = ($("arcadeSearchInput")?.value || "").trim().toLowerCase();
    let visible = 0;
    $$("#arcadeGameGrid [data-arcade-id]").forEach((btn) => {
      const gid = parseInt(btn.dataset.arcadeId, 10);
      const item = ARCADE_CATALOG_100[gid - 1];
      const available = ArcadeTransport.registeredIds.includes(gid);
      btn.disabled = !available;
      const guide = window.ARCADE_GAME_GUIDES?.[gid];
      btn.title = guide?.help || "游玩说明尚未加载";
      if (!btn.querySelector(".arcade-game-description")) {
        const name = document.createElement("strong"); name.textContent = btn.textContent;
        const description = document.createElement("span"); description.className = "arcade-game-description";
        description.textContent = guide?.help || "游玩说明尚未加载";
        btn.replaceChildren(name, description);
      }
      btn.dataset.available = String(available);
      const matchCat = cat === "all" || btn.dataset.arcadeCat === cat;
      const hay = `${btn.dataset.arcadeId} ${gid} ${item ? item[2] + " " + item[3] : btn.textContent} ${guide?.help || ""}`.toLowerCase();
      const show = matchCat && (!q || hay.includes(q));
      btn.hidden = !show;
      if (show) visible++;
    });
    if ($("arcadeVisibleCount")) {
      $("arcadeVisibleCount").textContent = `${visible} / ${ARCADE_CATALOG_100.length} 目录 · ${ArcadeTransport.registeredIds.length} 已接入（实机待验）`;
    }
  }
  if ($("arcadeCategoryFilter")) $("arcadeCategoryFilter").onchange = filterArcadeCatalog;
  if ($("arcadeSearchInput")) $("arcadeSearchInput").oninput = filterArcadeCatalog;
  filterArcadeCatalog();

  // Both layouts use the visible text as the accessible button name.
  function setPadActions(guide, labelA, labelB, buttonB, display) {
    if (labelA) labelA.textContent = guide?.a || "确认";
    if (labelB) labelB.textContent = guide?.b || "";
    if (buttonB) buttonB.style.display = guide?.b ? display : "none";
  }

  function updateGamepadLayout(controlType, gid) {
    const tapStage = $("arcadeTapStage");
    const dpad = $("arcadeDpad");
    const actions = $("arcadeActions");
    const trackStage = $("arcadeTrackStage");
    const versus = $("arcadeVersusStage");
    const keyUp = $("marioKeyUp");
    const keyDown = $("marioKeyDown");
    const keyLeft = $("marioKeyLeft");
    const keyRight = $("marioKeyRight");
    const keyB = $("marioKeyB");
    const btnA_sub = document.querySelector("#marioKeyA .btn-sub");
    const btnB_sub = document.querySelector("#marioKeyB .btn-sub");
    const tapBtn = $("arcadeTapBig");

    if (tapStage) tapStage.style.display = "none";
    if (dpad) dpad.style.display = "grid";
    if (actions) actions.style.display = "flex";
    if (trackStage) trackStage.style.display = "none";
    if (versus) versus.style.display = "none";
    if (keyUp) keyUp.style.visibility = "visible";
    if (keyDown) keyDown.style.visibility = "visible";
    if (keyLeft) keyLeft.style.visibility = "visible";
    if (keyRight) keyRight.style.visibility = "visible";
    if (keyB) keyB.style.display = "inline-flex";

    const ct = Number(controlType !== undefined ? controlType : 3);
    activeControlType = ct;
    const gNum = Number(gid || state.arcadeGid || 1);
    const help = document.querySelector(".mario-help");
    const selectedGuide = window.ARCADE_GAME_GUIDES?.[gNum];
    if (help) help.textContent = selectedGuide?.help || "游玩说明尚未加载，请刷新页面。";

    if (ct === 0) {
      // CTRL_TAP_SINGLE (#009 Flappy, #010 Stack, #012 Knife Hit, #013 Pendulum, #014 Orbit Hop, #018 Red/Green Light)
      if (tapStage) tapStage.style.display = "flex";
      if (dpad) dpad.style.display = "none";
      if (actions) actions.style.display = "none";
      if (tapBtn) {
        const tapLabels = {
          9: "🕊️ 拍翅轻点 (TAP)",
          10: "🧱 切削放置 (TAP)",
          12: "🗡️ 投掷飞刀 (TAP)",
          13: "🎯 释放摆球 (TAP)",
          14: "🪐 切换轨道 (TAP)",
          18: "🚦 按住前进 · 松开急停 (HOLD)"
        };
        tapBtn.textContent = tapLabels[gNum] || "👆 单键触控 (TAP)";
      }
    } else if (ct === 1) {
      // CTRL_TWO_BUTTON (#002 Doodle Jump, #021 Breakout, #074 Highway Racer, #075 Slalom Ski, #095 Super Hexagon)
      if (keyUp) keyUp.style.visibility = gNum === 74 ? "visible" : "hidden";
      if (keyDown) keyDown.style.visibility = gNum === 74 ? "visible" : "hidden";
      if (actions) actions.style.display = selectedGuide?.a ? "flex" : "none";
    } else if (ct === 2) {
      // CTRL_DPAD_4WAY
      if (actions) actions.style.display = "none";
    } else if (ct === 4) {
      // CTRL_MULTI_TRACK (#015 Simon, #017 Rhythm Lanes, #070 Flood-It)
      if (dpad) dpad.style.display = "none";
      if (actions) actions.style.display = "none";
      if (trackStage) trackStage.style.display = "grid";
      const t1 = $("arcadeTrack1"), t2 = $("arcadeTrack2"), t3 = $("arcadeTrack3"), t4 = $("arcadeTrack4");
      if (gNum === 17) {
        if (t1) t1.textContent = "轨 1";
        if (t2) t2.textContent = "轨 2";
        if (t3) t3.textContent = "轨 3";
        if (t4) t4.textContent = "轨 4";
      } else {
        if (t1) t1.textContent = "1 · 红";
        if (t2) t2.textContent = "2 · 绿";
        if (t3) t3.textContent = "3 · 蓝";
        if (t4) t4.textContent = "4 · 黄";
      }
    } else if (ct === 5) {
      // CTRL_VERSUS_DUAL (#020 Pong)
      if (dpad) dpad.style.display = "none";
      if (actions) actions.style.display = "none";
      if (versus) versus.style.display = "flex";
    }
    if (ct === 1 || ct === 3) {
      setPadActions(selectedGuide, btnA_sub, btnB_sub, keyB, "inline-flex");
    }
    if (ct === 0 && tapBtn && selectedGuide?.a) tapBtn.textContent = selectedGuide.a;
  }

  function updateFsGamepadLayout(controlType, gid) {
    const gNum = Number(gid || state.arcadeGid || 1);
    const ct = Number(controlType !== undefined ? controlType : 3);
    const dpad = $("fsDpad");
    const lrStage = $("fsLrStage");
    const tapLeft = $("fsTapLeft");
    const tapRight = $("fsTapRight");
    const actions = $("fsActions");
    const tracks = $("fsTracks");
    const pongP1 = $("fsPongP1");
    const pongP2 = $("fsPongP2");
    const guide = window.ARCADE_GAME_GUIDES?.[gNum];
    const tip = $("fsGuideText");
    if (tip) tip.textContent = guide?.help || "按键操控灯板";

    const keyASub = $("fsKeyASub");
    const keyBSub = $("fsKeyBSub");
    const btnB = $("fsKeyB");

    if (dpad) dpad.style.display = "none";
    if (lrStage) lrStage.style.display = "none";
    if (tapLeft) tapLeft.style.display = "none";
    if (tapRight) tapRight.style.display = "none";
    if (actions) actions.style.display = "none";
    if (tracks) tracks.style.display = "none";
    if (pongP1) pongP1.style.display = "none";
    if (pongP2) pongP2.style.display = "none";

    if (ct === 0) {
      if (tapLeft) tapLeft.style.display = "flex";
      if (tapRight) tapRight.style.display = "flex";
      const tapBigL = $("fsTapBigLeft");
      const tapBigR = $("fsTapBigRight");
      const label = guide?.a || "👆 点击控制";
      if (tapBigL) tapBigL.textContent = label;
      if (tapBigR) tapBigR.textContent = label;
    } else if (ct === 1) {
      if (gNum === 74) {
        if (dpad) dpad.style.display = "grid";
      } else if (lrStage) {
        lrStage.style.display = "flex";
      }
      if (actions && guide?.a) actions.style.display = "flex";
    } else if (ct === 2) {
      if (dpad) dpad.style.display = "grid";
    } else if (ct === 4) {
      if (tracks) tracks.style.display = "flex";
    } else if (ct === 5) {
      if (pongP1) pongP1.style.display = "flex";
      if (pongP2) pongP2.style.display = "flex";
    } else {
      if (dpad) dpad.style.display = "grid";
      if (actions) actions.style.display = "flex";
    }
    if (ct === 1 || ct === 3) {
      setPadActions(guide, keyASub, keyBSub, btnB, "flex");
    }
  }

  let arcadeSettingsDirty = false;
  for (const id of ["arcadeDifficulty", "arcadeSoundEnabled", "arcadeSoundVolume"])
    $(id)?.addEventListener("input", () => { arcadeSettingsDirty = true; });
  if ($("arcadeApplySettings")) $("arcadeApplySettings").onclick = async () => {
    const button = $("arcadeApplySettings"); button.disabled = true;
    try {
      const data = { action: "config", sound_enabled: $("arcadeSoundEnabled").checked, sound_volume: Number($("arcadeSoundVolume").value) };
      if (!$("arcadeDifficulty").disabled) data.difficulty = Number($("arcadeDifficulty").value);
      const reply = await api("/api/arcade", data); arcadeSettingsDirty = false; updateArcadeHud(reply.game_status, reply.source);
      notice("设置已保存");
    } catch (error) { notice(error.message); } finally { button.disabled = false; }
  };

  function updateArcadeSyncBadges(kind, source) {
    if (!state.arcadeActive) return;
    const hardware = source ? ["esp32_hardware", "hardware_pwm"].includes(source) : !state.arcadeSimulated;
    const label = {
      error: "⚠️ 通信失败 · 请确认状态",
      waiting: "⏸ 已暂停 · 等待恢复",
      paused: "⏸ 已主动暂停",
      detached: "连接已恢复 · 请继续或重选",
    }[kind];
    const [rgb, color] = kind === "error" ? ["239, 68, 68", "#ef4444"]
      : label || !hardware ? ["234, 179, 8", "#eab308"] : ["34, 197, 94", "#22c55e"];
    const setPill = (el, text, alpha) => {
      if (!el) return;
      el.textContent = label || text;
      el.style.backgroundColor = `rgba(${rgb}, ${alpha})`;
      el.style.color = color;
    };
    setPill($("marioSyncBadge"), hardware ? "🟢 灯板已连接" : "🟡 离线演示", 0.2);
    setPill($("fsSyncBadge"), hardware ? "🟢 灯板同步" : "🟡 离线模式", 0.18);
  }

  function updateArcadeBlockedBadge(reason = arcadeTransport.blockReason) {
    if (!nativeMode && !arcadeOnline) return updateArcadeSyncBadges("error");
    updateArcadeSyncBadges(reason === "paused" ? "waiting" : reason);
  }

  function updateArcadeHud(status, source) {
    if (!status) return;
    const difficulty = $("arcadeDifficulty");
    if (difficulty) {
      difficulty.disabled = !status.difficulty_supported || [1, 2].includes(status.state);
      if (!arcadeSettingsDirty) {
        difficulty.value = String(status.difficulty ?? 1);
        $("arcadeSoundEnabled").checked = status.sound_enabled === true;
        $("arcadeSoundVolume").value = String(status.sound_volume ?? 25);
      }
      $("arcadeSettingsStatus").textContent = status.difficulty_supported
        ? "可在待机或结算画面切换游戏难度。"
        : "当前游戏采用固定标准难度。";
    }
    if (status.game_id === 20 && [1, 2].includes(status.player_count)) {
      state.pongPlayers = status.player_count;
      const toggle = $("pongAiToggleBtn");
      if (toggle) toggle.textContent = status.player_count === 1 ? "单人 AI · 切为双人" : "本地双人 · 切为 AI";
    }
    const stateLabels = {
      0: "待机",
      1: "游戏中",
      2: "已暂停",
      3: "游戏结束",
      4: "通关胜利",
    };
    const stCode = Number(status.state !== undefined ? status.state : 0);
    const stateLabel = status.state_name || stateLabels[stCode] || "待机";
    const tag = $("marioStateTag");
    if (tag) {
      tag.textContent = stateLabel;
      tag.classList.remove("state-code-0", "state-code-1", "state-code-2", "state-code-3", "state-code-4");
      tag.classList.add(`state-code-${[0, 1, 2, 3, 4].includes(stCode) ? stCode : 0}`);
      tag.style.backgroundColor = "";
      tag.style.color = "";
    }

    if ($("marioScoreStat")) {
      const s = String(status.score || 0).padStart(5, "0");
      $("marioScoreStat").textContent = `得分: ${s}`;
    }
    if ($("arcadeHighScoreStat")) {
      const hs = String(status.high_score || 0).padStart(5, "0");
      $("arcadeHighScoreStat").textContent = `最高: ${hs}`;
    }
    if ($("marioLivesStat")) {
      const lives = status.lives !== undefined ? status.lives : 3;
      $("marioLivesStat").textContent = `❤️ ×${lives}`;
    }
    if ($("marioProgressStat")) {
      $("marioProgressStat").textContent = `🏁 ${status.progress || 0}%`;
    }
    if ($("marioProgFill")) {
      $("marioProgFill").style.width = `${Math.min(100, Math.max(0, status.progress || 0))}%`;
    }
    if ($("arcadeControlStat")) {
      const cType = Number(status.control_type !== undefined ? status.control_type : 3);
      const ctNames = {
        0: "单键点按",
        1: "双键控制",
        2: "四向十字键",
        3: "十字键 + A/B",
        4: "四轨按键",
        5: "双人同屏"
      };
      $("arcadeControlStat").textContent = ctNames[cType] || `模式 ${cType}`;
    }

    updateGamepadLayout(status.control_type, status.game_id || state.arcadeGid);

    if ($("arcadePauseBtn")) {
      $("arcadePauseBtn").textContent = stCode === 2 ? "▶ 继续游戏" : "⏸ 暂停游戏";
    }

    // 全屏横屏手柄 HUD 同步
    if ($("fsGameTitle")) {
      $("fsGameTitle").textContent = ARCADE_TITLE_MAP[status.game_id || state.arcadeGid] || `街机 #${status.game_id || state.arcadeGid || 1}`;
    }
    if ($("fsStateStat")) {
      $("fsStateStat").textContent = stateLabel;
    }
    if ($("fsScoreStat")) {
      $("fsScoreStat").textContent = `得分: ${String(status.score || 0).padStart(5, "0")}`;
    }
    if ($("fsHighScoreStat")) {
      $("fsHighScoreStat").textContent = `最高: ${String(status.high_score || 0).padStart(5, "0")}`;
    }
    if ($("fsLivesStat")) {
      $("fsLivesStat").textContent = `❤️ ×${status.lives !== undefined ? status.lives : 3}`;
    }
    if ($("fsProgressStat")) {
      $("fsProgressStat").textContent = `🏁 ${status.progress || 0}%`;
    }
    if ($("fsPauseBtn")) {
      $("fsPauseBtn").textContent = stCode === 2 ? "▶ 继续" : "⏸ 暂停";
    }
    if (arcadeTransport.blocked && (arcadeTransport.blockReason !== "paused" || [1, 2].includes(stCode))) {
      updateArcadeBlockedBadge();
    } else if (stCode === 2) {
      updateArcadeSyncBadges("paused");
    } else {
      updateArcadeSyncBadges("source", source || status.source);
    }
    updateFsGamepadLayout(status.control_type, status.game_id || state.arcadeGid);
  }

  function detachGamepad() {
    arcadeTransport.detach();
    clearArcadeInputSources();
    clearInterval(arcadeHeartbeatTimer);
    arcadeBinding = null;
    state.arcadeActive = false;
    state.arcadeSimulated = false;
    state.arcadeGid = null;
    for (const id of ["arcadeGameTitle", "fsGameTitle", "arcadePreviewStatus",
                      "marioStateTag", "fsStateStat", "marioSyncBadge", "fsSyncBadge"]) {
      if ($(id)) $(id).textContent = "";
    }
    for (const canvas of [$("marioCanvas"), $("fsMiniCanvas")]) {
      if (canvas) canvas.getContext("2d")?.clearRect(0, 0, canvas.width, canvas.height);
    }
    state.game = null;
    $("gameState").textContent = "选择游戏开始";
    $("marioContainer").style.display = "none";
    if ($("fullscreenGamepadOverlay")?.style.display === "flex") exitFullscreenGamepad();
    $$("[data-arcade-id], [data-game]").forEach(btn => btn.classList.remove("active"));
  }

  function checkGamepadDisplay(reply, requireMode = false) {
    const game = reply.hardware_reply?.arcade ?? reply.game_status;
    const mode = reply.hardware_reply?.mode ?? reply.mode;
    const gid = state.arcadeGid;
    const matches = mode === 32 || (gid === 33 && mode === 19) || (gid === 41 && mode === 21);
    if ((mode != null && !matches) || game?.active === false || (game && game.game_id !== gid)) {
      detachGamepad();
      const message = "灯板已切换，请重新选择游戏";
      notice(message);
      throw Error(message);
    }
    if (requireMode && (!matches || !game || reply.simulated)) throw Error("无法确认灯板当前对局，请重试");
  }

  async function arcadeRequest(path, data) {
    const action = data?.action ?? "frame";
    const checkBefore = ["start", "resume", "reset"].includes(action);
    if (!nativeMode && state.arcadeActive && !arcadeOnline) throw Error("请等待服务重新连接");
    if (!state.arcadeActive && ["key", "input", "heartbeat", "exit", "stop", "players"].includes(action))
      throw Error("请先选择游戏");
    if (checkBefore || action === "pause") {
      if (!state.arcadeActive || state.page !== "interaction") throw Error("请先选择游戏");
      if (checkBefore) {
        const epoch = arcadeTransport.epoch;
        const current = await readArcadeStatus();
        if (!state.arcadeActive || epoch !== arcadeTransport.epoch || state.page !== "interaction") throw Error("stale_request");
        if (state.arcadeSimulated) {
          const game = current.game_status;
          if (!current.simulated || game?.game_id !== state.arcadeGid ||
              !sameSelection(game)) {
            detachGamepad();
            throw Error("对局已切换，请重新选择游戏");
          }
        } else {
          checkGamepadDisplay(current, true);
        }
      }
    }
    const binding = arcadeBinding;
    let reply;
    try {
      reply = await arcadeTransport.call(path, data);
    } catch (error) {
      if (nativeMode && error.code === "ack_timeout" && binding === arcadeBinding) {
        lastGeneral = 0;
        if (state.arcadeActive && error.observedStatus?.game_status) {
          checkGamepadDisplay(error.observedStatus, true);
          updateArcadeHud(error.observedStatus.game_status, error.observedStatus.source);
        }
      }
      if (error.message === "stale_arcade" && binding === arcadeBinding) {
        detachGamepad();
        lastGeneral = 0;
      }
      throw error;
    }
    const snapshot = action === "frame" ? reply.status : reply.game_status;
    if (!nativeMode && state.arcadeActive && action !== "select" &&
        ((typeof reply.simulated === "boolean" && state.arcadeSimulated !== reply.simulated) ||
         (binding && snapshot?.service_id !== binding.service_id))) {
      detachGamepad();
      lastGeneral = 0;
      throw Error("stale_source");
    }
    // The cartridge can stay loaded even after the board switches away from it.
    if (state.arcadeActive && !state.arcadeSimulated &&
        (checkBefore || ["heartbeat", "input", "key", "frame", "pause"].includes(action))) {
      checkGamepadDisplay(reply, checkBefore);
    }
    if (action === "start" && reply.game_status?.state !== 1) throw Error("未确认游戏开始，请检查当前对局");
    if (action === "resume" && reply.game_status?.state !== 1) throw Error("未确认游戏恢复，请检查当前对局");
    return reply;
  }

  function sameSelection(game) {
    return arcadeBinding && game?.service_id === arcadeBinding.service_id &&
      game.selection === arcadeBinding.selection && game.game_id === arcadeBinding.game_id;
  }

  function showArcadeGame(gid, res) {
    const game = res.game_status;
    if (!nativeMode && ((arcadeService && game?.service_id !== arcadeService) ||
        (typeof res.simulated === "boolean" && res.simulated !== previewService))) {
      lastGeneral = 0;
      throw Error("stale_service");
    }
    arcadeBinding = game?.service_id ? {
      service_id: game.service_id, selection: game.selection,
      game_id: gid, simulated: !!res.simulated
    } : null;
    const gameTitle = ARCADE_TITLE_MAP[gid] || `街机游戏 #${gid}`;
    ++arcadeSelection;
    clearArcadeInputSources();
    state.arcadeActive = true;
    state.arcadeSimulated = !!res.simulated;
    state.arcadeGid = gid;
    state.game = "arcade";
    $("arcadeGameTitle").textContent = gameTitle;
    $("gameState").textContent = gameTitle;
    $("marioContainer").style.display = "flex";
    $$("[data-arcade-id]").forEach(btn => btn.classList.toggle("active", Number(btn.dataset.arcadeId) === gid));

    updateArcadeHud(res.game_status, res.source);
    startArcadeHeartbeat();
    return gameTitle;
  }

  async function launchArcadeGame(gameId, event) {
    const idMap = {
      mario: 1, flappy: 9, stack: 10, pong: 20, breakout: 21,
      space_invaders: 26, snake: 33, pacman: 34, bomberman: 38,
      tetris: 41, sokoban: 54, highway: 74, frogger: 97,
      "001": 1, "033": 33, "041": 41,
      1: 1, 33: 33, 41: 41
    };
    const gid = idMap[gameId] || parseInt(gameId, 10);
    if (!ArcadeTransport.registeredIds.includes(gid)) {
      notice("此目标游戏尚未接入当前固件");
      return;
    }

    arcadeSettingsDirty = false;
    navigate("interaction");

    try {
      const res = await api("/api/arcade", { action: "select", game_id: gid });
      if (res && res.status === "ok") {
        const gameTitle = showArcadeGame(gid, res);
        if (event) focusGameAfterClick(event, "marioCanvas");
        notice(`已载入 ${gameTitle}`);
      } else {
        throw new Error(res?.message || res?.error || "载入游戏失败");
      }
    } catch (e) {
      notice(`街机选卡失败: ${e.message}`);
      if (arcadeTransport.blocked) updateArcadeBlockedBadge();
    }
  }

  function startArcadeHeartbeat() {
    if (arcadeHeartbeatTimer) clearInterval(arcadeHeartbeatTimer);
    if (arcadeTransport.blocked) {
      updateArcadeBlockedBadge();
      return;
    }
    let busy = false;
    arcadeHeartbeatTimer = setInterval(async () => {
      if (busy || document.hidden || state.page !== "interaction") return;
      if (!state.arcadeActive) {
        clearInterval(arcadeHeartbeatTimer);
        return;
      }
      if (arcadeTransport.blocked || arcadeTransport.suspending) {
        clearInterval(arcadeHeartbeatTimer);
        if (arcadeTransport.blocked) updateArcadeBlockedBadge();
        return;
      }
      try {
        busy = true;
        const hb = await api("/api/arcade", { action: "heartbeat" });
        if (hb && hb.game_status) {
          updateArcadeHud(hb.game_status, hb.source);
        }
      } catch (err) {
        if (/^stale_/.test(err.message) || state.page !== "interaction") return;
        if (err.code === "arcade_blocked" && err.blockReason !== "error") {
          clearInterval(arcadeHeartbeatTimer);
          updateArcadeBlockedBadge(err.blockReason);
          return;
        }
        updateArcadeSyncBadges("error");
      } finally { busy = false; }
    }, 300);
  }

  $$("[data-arcade-id]").forEach((btn) => {
    btn.onclick = (e) => {
      e.preventDefault();
      launchArcadeGame(btn.dataset.arcadeId, e);
    };
  });

  $$("[data-game]").forEach((b) => {
    if (b.hasAttribute("data-arcade-id")) return;
    b.onclick = (e) => {
      e.preventDefault();
      launchArcadeGame(b.dataset.game, e);
    };
  });

  if ($("btnMarioGame")) {
    $("btnMarioGame").onclick = (e) => {
      e.preventDefault();
      launchArcadeGame("001", e);
    };
  }

  if ($("heroPlayMario")) {
    $("heroPlayMario").onclick = (e) => {
      e.preventDefault();
      navigate("interaction");
      launchArcadeGame("001", e);
    };
  }

  // 手机触屏手柄按键绑定
  const resetArcadeButtons = [];
  const arcadeKeySources = new Map();
  const keyboardSourceToKey = new Map();
  let arcadeInputSeq = 0;

  function getKeyboardSourceId(e) {
    if (e?.code) return `code:${e.code}`;
    const raw = typeof e?.key === "string" && e.key.length === 1 ? e.key.toLowerCase() : e?.key;
    return `key:${raw}`;
  }

  function pressArcadeKeySource(keyName, sourceId) {
    let sources = arcadeKeySources.get(keyName);
    if (!sources) {
      sources = new Set();
      arcadeKeySources.set(keyName, sources);
    }
    const wasEmpty = sources.size === 0;
    sources.add(sourceId);
    return wasEmpty;
  }

  function releaseArcadeKeySource(keyName, sourceId, shouldNotify = true) {
    const sources = arcadeKeySources.get(keyName);
    if (!sources || !sources.delete(sourceId)) return false;
    if (sources.size > 0) return false;
    arcadeKeySources.delete(keyName);
    return shouldNotify;
  }

  function clearArcadeInputSources() {
    arcadeKeySources.clear();
    keyboardSourceToKey.clear();
    resetArcadeButtons.forEach(reset => reset());
  }

  function releaseArcadeControls() {
    clearArcadeInputSources();
    clearInterval(arcadeHeartbeatTimer);
    // A single transition can produce blur, visibilitychange and pagehide.
    if (arcadeTransport.suspending || arcadeTransport.blockReason === "paused") return Promise.resolve();
    if (state.arcadeStopping || (!nativeMode && !arcadeOnline)) {
      if (state.arcadeActive && !state.arcadeStopping && !nativeMode && !arcadeOnline) {
        arcadeTransport.detach();
        updateArcadeBlockedBadge("detached");
      }
      return Promise.resolve();
    }
    const selection = arcadeSelection;
    return arcadeTransport.suspend().then(reply => {
      if (selection !== arcadeSelection) return;
      if (state.arcadeActive && reply?.game_status) {
        updateArcadeHud(reply.game_status, reply.source);
      } else if (state.arcadeActive && arcadeTransport.blocked) {
        updateArcadeBlockedBadge();
      }
    });
  }
  function bindArcadeTouchKey(btn, keyName) {
    if (!btn) return;
    const pointers = new Set();
    const sourceId = Symbol(`touch:${keyName}`);
    let pressToken = 0;
    resetArcadeButtons.push(() => {
      pointers.clear();
      ++pressToken;
      btn.classList.remove("pressed", "active");
    });
    btn.style.touchAction = "none";
    btn.addEventListener("pointerdown", e => {
      e.preventDefault();
      if (typeof btn.focus === "function" && document.activeElement !== btn) {
        btn.focus({ preventScroll: true });
      }
      if (pointers.has(e.pointerId)) return;
      pointers.add(e.pointerId); btn.setPointerCapture(e.pointerId);
      if (pointers.size !== 1) return;
      btn.classList.add("pressed", "active");
      if (navigator.vibrate) navigator.vibrate(10);
      const token = ++pressToken;
      if (!pressArcadeKeySource(keyName, sourceId)) return;
      api("/api/arcade", { action: "key", key: keyName, down: true }).catch(error => {
        if (pressToken !== token) return;
        pointers.clear();
        btn.classList.remove("pressed", "active");
        releaseArcadeKeySource(keyName, sourceId, false);
        notice(error.message);
      });
    });
    const release = e => {
      e.preventDefault();
      if (!pointers.delete(e.pointerId) || pointers.size) return;
      ++pressToken;
      btn.classList.remove("pressed", "active");
      if (!releaseArcadeKeySource(keyName, sourceId, true)) return;
      api("/api/arcade", { action: "key", key: keyName, down: false }).catch(error => notice(error.message));
    };
    btn.addEventListener("pointerup", release);
    btn.addEventListener("pointercancel", release);
    btn.addEventListener("lostpointercapture", release);
  }

  $$("[data-mario-key]").forEach((btn) => {
    // Start has its own checked click handler on both gamepads. A raw touch
    // would send a second start key before confirming the current display.
    if (btn.dataset.marioKey !== "start") bindArcadeTouchKey(btn, btn.dataset.marioKey);
  });

  // #092 水果忍者 (Fruit Ninja) 手机屏幕滑动切割手势直映射
  const arcadeScreenCanvas = $("marioCanvas");
  if (arcadeScreenCanvas) {
    let swipeOrigin = null;
    arcadeScreenCanvas.style.touchAction = "none";
    arcadeScreenCanvas.addEventListener("pointerdown", (e) => {
      if (!state.arcadeActive || state.arcadeGid !== 92) return;
      swipeOrigin = { x: e.clientX, y: e.clientY, id: e.pointerId, fired: false };
      try { arcadeScreenCanvas.setPointerCapture(e.pointerId); } catch (_) { }
    });
    arcadeScreenCanvas.addEventListener("pointermove", (e) => {
      if (!swipeOrigin || swipeOrigin.id !== e.pointerId || swipeOrigin.fired || state.arcadeGid !== 92) return;
      const dx = e.clientX - swipeOrigin.x;
      const dy = e.clientY - swipeOrigin.y;
      if (Math.hypot(dx, dy) >= 16) {
        swipeOrigin.fired = true;
        let mask = 16; // KEY_A slash
        if (Math.abs(dx) > 8) mask |= dx > 0 ? 2 : 1;
        if (Math.abs(dy) > 8) mask |= dy > 0 ? 8 : 4;
        api("/api/arcade", { action: "input", down: mask, pressed: mask }).catch(() => { });
        setTimeout(() => {
          if (state.arcadeActive && state.arcadeGid === 92) {
            api("/api/arcade", { action: "input", down: 0, pressed: 0 }).catch(() => { });
          }
        }, 90);
      }
    });
    const clearSwipe = () => { swipeOrigin = null; };
    arcadeScreenCanvas.addEventListener("pointerup", clearSwipe);
    arcadeScreenCanvas.addEventListener("pointercancel", clearSwipe);
  }

  if ($("pongAiToggleBtn")) {
    $("pongAiToggleBtn").onclick = async (e) => {
      e.preventDefault();
      try {
        clearArcadeInputSources();
        const reply = await api("/api/arcade", { action: "players", count: state.pongPlayers === 2 ? 1 : 2 });
        updateArcadeHud(reply.game_status, reply.source);
        notice(state.pongPlayers === 2 ? "已选择本地双人：P1 ↑/↓，P2 A/B" : "已选择单人 AI");
      } catch (err) {
        notice("Pong 模式切换失败: " + err.message);
      }
    };
  }

  if ($("marioStartBtn")) {
    $("marioStartBtn").onclick = async (e) => {
      e.preventDefault();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      try {
        const res = await api("/api/arcade", { action: "start" });
        if (res && res.game_status) updateArcadeHud(res.game_status, res.source);
        notice("街机已开始游玩");
        focusGameAfterClick(e, "marioCanvas");
        startArcadeHeartbeat();
      } catch (err) {
        notice(`启动失败: ${err.message}`);
      }
    };
  }

  if ($("arcadePauseBtn")) {
    $("arcadePauseBtn").onclick = async (e) => {
      e.preventDefault();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      try {
        const curTag = $("marioStateTag")?.textContent || "";
        const isPaused = curTag.includes("PAUSED") || curTag.includes("暂停") || (arcadeTransport.blocked && (curTag.includes("游戏中") || curTag.includes("PLAYING")));
        const act = isPaused ? "resume" : "pause";
        const res = await api("/api/arcade", { action: act });
        if (res && res.game_status) updateArcadeHud(res.game_status, res.source);
        notice(isPaused ? "游戏已恢复继续" : "游戏已暂停");
        if (isPaused) focusGameAfterClick(e, "marioCanvas");
        startArcadeHeartbeat();
      } catch (err) {
        notice(`操作失败: ${err.message}`);
      }
    };
  }

  if ($("marioResetBtn")) {
    $("marioResetBtn").onclick = async (e) => {
      e.preventDefault();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      try {
        const res = await api("/api/arcade", { action: "reset" });
        if (res && res.game_status) updateArcadeHud(res.game_status, res.source);
        notice("街机已重新开局");
      } catch (err) {
        notice(`重开失败: ${err.message}`);
      }
    };
  }

  if ($("marioStopBtn")) {
    $("marioStopBtn").onclick = async (e) => {
      e.preventDefault();
      if (state.arcadeStopping) return;
      state.arcadeStopping = true;
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      if (arcadeHeartbeatTimer) clearInterval(arcadeHeartbeatTimer);
      try { await api("/api/arcade", { action: "stop" }); }
      catch (error) { clearArcadeInputSources(); notice("本地按键已清除，设备退出未确认，请检查连接后重试。" + error.message); return; }
      finally { state.arcadeStopping = false; }
      detachGamepad();
      notice("已安全退出街机系统");
    };
  }

  function enterFullscreenGamepad() {
    const overlay = $("fullscreenGamepadOverlay");
    if (!overlay) return;
    if (document.activeElement === $("enterFullscreenPadBtn")) $("enterFullscreenPadBtn")?.blur?.();
    overlay.style.display = "flex";
    overlay.setAttribute("aria-hidden", "false");
    document.body.classList.add("fs-gamepad-active");
    if (navigator.vibrate) try { navigator.vibrate(20); } catch (_) { }
    try {
      const el = document.documentElement;
      if (el.requestFullscreen) {
        el.requestFullscreen().catch(() => { });
      } else if (el.webkitRequestFullscreen) {
        el.webkitRequestFullscreen();
      }
    } catch (_) { }
    try {
      if (screen.orientation && screen.orientation.lock) {
        screen.orientation.lock("landscape").catch(() => { });
      }
    } catch (_) { }
    updateFsGamepadLayout(activeControlType, state.arcadeGid);
  }

  function exitFullscreenGamepad() {
    const overlay = $("fullscreenGamepadOverlay");
    if (!overlay) return;
    if (typeof overlay.contains === "function" && overlay.contains(document.activeElement)) {
      document.activeElement?.blur?.();
    }
    overlay.style.display = "none";
    overlay.setAttribute("aria-hidden", "true");
    document.body.classList.remove("fs-gamepad-active");
    if (navigator.vibrate) try { navigator.vibrate(10); } catch (_) { }
    try {
      if (document.fullscreenElement && document.exitFullscreen) {
        document.exitFullscreen().catch(() => { });
      }
    } catch (_) { }
    try {
      if (screen.orientation && screen.orientation.unlock) {
        screen.orientation.unlock();
      }
    } catch (_) { }
  }

  if ($("enterFullscreenPadBtn")) {
    $("enterFullscreenPadBtn").onclick = (e) => {
      e.preventDefault();
      enterFullscreenGamepad();
    };
  }
  if ($("fsExitPadBtn")) {
    $("fsExitPadBtn").onclick = (e) => {
      e.preventDefault();
      exitFullscreenGamepad();
    };
  }
  if ($("fsStartBtn")) {
    $("fsStartBtn").onclick = async (e) => {
      e.preventDefault();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      try {
        const res = await api("/api/arcade", { action: "start" });
        if (res && res.game_status) updateArcadeHud(res.game_status, res.source);
        notice("街机已开始游玩");
        focusGameAfterClick(e, "fsMiniCanvas");
        startArcadeHeartbeat();
      } catch (err) {
        notice(`启动失败: ${err.message}`);
      }
    };
  }
  if ($("fsPauseBtn")) {
    $("fsPauseBtn").onclick = async (e) => {
      e.preventDefault();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      try {
        const curTag = $("marioStateTag")?.textContent || $("fsStateStat")?.textContent || "";
        const isPaused = curTag.includes("PAUSED") || curTag.includes("暂停") || (arcadeTransport.blocked && (curTag.includes("游戏中") || curTag.includes("PLAYING")));
        const act = isPaused ? "resume" : "pause";
        const res = await api("/api/arcade", { action: act });
        if (res && res.game_status) updateArcadeHud(res.game_status, res.source);
        notice(isPaused ? "游戏已恢复继续" : "游戏已暂停");
        if (isPaused) focusGameAfterClick(e, "fsMiniCanvas");
        startArcadeHeartbeat();
      } catch (err) {
        notice(`操作失败: ${err.message}`);
      }
    };
  }
  if ($("fsResetBtn")) {
    $("fsResetBtn").onclick = async (e) => {
      e.preventDefault();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (_) { }
      try {
        const res = await api("/api/arcade", { action: "reset" });
        if (res && res.game_status) updateArcadeHud(res.game_status, res.source);
        notice("街机已重新开局");
      } catch (err) {
        notice(`重开失败: ${err.message}`);
      }
    };
  }

  function focusGameAfterClick(event, canvasId) {
    // A keyboard-activated button retains focus. A pointer returns to the
    // playfield only if the user hasn't moved elsewhere while awaiting the ACK.
    if (event.detail > 0 && document.activeElement === event.target?.closest?.("button") &&
        state.arcadeActive && state.page === "interaction") {
      $(canvasId)?.focus?.({ preventScroll: true });
    }
  }

  function isArcadeControlFocused() {
    if (!state.arcadeActive || state.page !== "interaction" || document.hidden || targetDot) return false;
    const active = document.activeElement;
    if (!active || active === document.body || active === document.documentElement) return false;
    const tag = active.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || active.isContentEditable) return false;
    const fsOverlay = $("fullscreenGamepadOverlay");
    const fsOpen = Boolean(fsOverlay && fsOverlay.style?.display && fsOverlay.style.display !== "none");
    const inMario = typeof $("marioContainer")?.contains === "function" && $("marioContainer").contains(active);
    const inFs = fsOpen && typeof fsOverlay?.contains === "function" && fsOverlay.contains(active);
    if (!inMario && !inFs) return false;
    if (tag === "BUTTON" || tag === "A" || active.getAttribute?.("role") === "button") {
      return Boolean(active.dataset?.marioKey && active.dataset.marioKey !== "start");
    }
    return true;
  }

  function getArcadeKeyboardKey(rawKey, includeCommands) {
    const trackKeyMap = activeControlType === 4 ? { "1": "left", "2": "down", "3": "up", "4": "right" } : {};
    const keyMap = {
      ...trackKeyMap,
      ArrowLeft: "left", a: "left", A: "left",
      ArrowRight: "right", d: "right", D: "right",
      ArrowUp: "up", w: "up", W: "up",
      ArrowDown: "down", s: "down", S: "down",
      " ": "a", j: "a", J: "a",
      Shift: "b", k: "b", K: "b",
      ...(includeCommands ? { Enter: "start", r: "reset", R: "reset", p: "pause", P: "pause" } : {})
    };
    return keyMap[rawKey];
  }

  // 键盘事件全局适配 (WASD / 十字键 / 1-4 四轨键 / 空格 / Shift / Enter / R)
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || !isArcadeControlFocused()) return;
    const k = getArcadeKeyboardKey(e.key, true);
    if (k) {
      e.preventDefault();
      if (e.repeat) return;
      if (k === "reset" || k === "pause" || k === "start") {
        api("/api/arcade", { action: k }).then(res => {
          if (res?.game_status) updateArcadeHud(res.game_status, res.source);
          if (k === "start") startArcadeHeartbeat();
        }).catch(() => { });
      } else {
        const sourceId = getKeyboardSourceId(e);
        if (keyboardSourceToKey.has(sourceId)) return;
        const token = ++arcadeInputSeq;
        keyboardSourceToKey.set(sourceId, { key: k, token });
        if (!pressArcadeKeySource(k, sourceId)) return;
        api("/api/arcade", { action: "key", key: k, down: true }).catch(() => {
          if (keyboardSourceToKey.get(sourceId)?.token === token) {
            keyboardSourceToKey.delete(sourceId);
            releaseArcadeKeySource(k, sourceId, false);
          }
        });
      }
    }
  });

  window.addEventListener("keyup", (e) => {
    if (!state.arcadeActive || state.page !== "interaction") return;
    const sourceId = getKeyboardSourceId(e);
    const entry = keyboardSourceToKey.get(sourceId);
    if (!entry) return;
    keyboardSourceToKey.delete(sourceId);
    if (!releaseArcadeKeySource(entry.key, sourceId, true)) return;
    api("/api/arcade", { action: "key", key: entry.key, down: false }).catch(() => { });
  });

  // Disposable 4 Hz preview: prioritize commands over full-frame telemetry.
  let arcadeFrameBusy = false;
  setInterval(async () => {
    if (!arcadeFrameBusy && !document.hidden && state.page === "interaction" &&
        (nativeMode || arcadeOnline) && (state.arcadeActive || previewService) &&
        !state.arcadeStopping && $("marioCanvas")) {
      try {
        arcadeFrameBusy = true;
        const res = await api("/api/arcade/frame", undefined, "GET", 1500);
        // Chat and mode commands can start a simulation without clicking a tile.
        // Adopt the running cartridge without reselecting or restarting it.
        if (state.page !== "interaction" || document.hidden || state.arcadeStopping) return;
        if (previewService && !nativeMode) {
          const game = res?.status;
          const gid = game?.game_id;
          if (!res?.simulated || !res.running || !ArcadeTransport.registeredIds.includes(gid) ||
              !game.service_id || game.service_id !== arcadeService) {
            if (state.arcadeActive) detachGamepad();
            if (game?.service_id !== arcadeService) lastGeneral = 0;
            return;
          }
          // A repeated PLAYING frame must not undo a blur/pause or a failed input.
          if (!sameSelection(game) && (!arcadeBinding || game.selection > arcadeBinding.selection)) {
            arcadeTransport.adoptSelection();
            clearArcadeInputSources();
            arcadeSettingsDirty = false;
            showArcadeGame(gid, { ...res, game_status: game });
          }
          if (!sameSelection(game)) return;
        }
        if (res && res.hex) {
          if ($("marioCanvas")) {
            drawMarioFrame($("marioCanvas"), res.hex);
            $("arcadePreviewStatus").textContent = "实时画面 · 帧 " + (res.frame_id ?? "—");
          }
          if ($("fsMiniCanvas") && $("fullscreenGamepadOverlay")?.style.display !== "none") {
            drawMarioFrame($("fsMiniCanvas"), res.hex);
          }
        }
        if (res?.game_status || (res?.status && typeof res.status === "object")) updateArcadeHud(res.game_status || res.status, res.source);
      } catch (error) {
        if (!/^stale_|telemetry_busy/.test(error.message)) $("arcadePreviewStatus").textContent = "画面同步中…";
      } finally { arcadeFrameBusy = false; }
    }
  }, 250);

  let phoneStream = null;
  let phoneUploadTimer = null;
  let phoneUploading = false;
  let currentVisionSessionId = null;
  let activeVisionSource = null;
  let activeVisionMode = null;
  let phoneVisionEpoch = 0;
  // Intent changes before the first await. Capture epochs belong to actual streams.
  // Recover only this tab's own intent after reload. A new tab can inherit
  // sessionStorage from its opener, so never adopt that copy on navigation.
  const pcKey = "kurisu.pc.intent";
  let pcIntent;
  try {
    if (window.performance?.getEntriesByType?.("navigation")[0]?.type === "reload") {
      const saved = JSON.parse(sessionStorage.getItem(pcKey));
      if (/^[0-9a-f]{32}$/.test(saved?.page) && Number.isSafeInteger(saved.order))
        pcIntent = saved;
    } else {
      sessionStorage.removeItem(pcKey);
    }
  } catch (_) { /* Storage may be disabled. */ }
  function rememberPc(order, active, confirmed = false) {
    if (!pcIntent) {
      const bytes = new Uint8Array(16);
      window.crypto.getRandomValues(bytes);
      pcIntent = { page: Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("") };
    }
    pcIntent.order = order;
    pcIntent.active = active;
    pcIntent.confirmed = Boolean(active && confirmed);
    try { sessionStorage.setItem(pcKey, JSON.stringify(pcIntent)); } catch (_) {}
    return { pc_page: pcIntent.page, pc_order: order };
  }
  let visionOperation = pcIntent?.order || 0;
  let lastVisionStop = 0;
  let pendingPhoneStart = null;
  let pendingPhoneStop = null;
  // Only a successful start on this page can supply a PC stop target.
  let pagePcSessionId = null;
  let pcIntentUncertain = Boolean(pcIntent?.active);
  const pendingPcStarts = new Set();
  // UI selections may be rejected before they create a replacement session.
  let confirmedStart = 0;
  let rejectedMode = 0;
  let activeNativeEpoch = 0;
  let activeVisionToken = "";
  let pendingNativeCameraResolver = null;
  let pendingCameraRequestId = "";
  let currentPhoneRotation = 270;
  let previewGeneration = 0;
  let previewSession = null;
  let pcPreviewTimer = null;
  let pcPreviewBusy = false;
  let pcPreviewObjectUrl = "";

  function stopPcCameraPreview() {
    ++previewGeneration;
    previewSession = null;
    if (pcPreviewTimer) {
      clearInterval(pcPreviewTimer);
      pcPreviewTimer = null;
    }
    pcPreviewBusy = false;
    if (pcPreviewObjectUrl) {
      try { URL.revokeObjectURL(pcPreviewObjectUrl); } catch (_) { }
      pcPreviewObjectUrl = "";
    }
    if ($("cameraStreamWrapper")) {
      $("cameraStreamWrapper").style.display = "none";
    }
    if ($("cameraStreamImg")) {
      $("cameraStreamImg").src = "";
    }
  }

  function startPcCameraPreview(visionToken, session = pagePcSessionId) {
    if (session !== previewSession) stopPcCameraPreview();
    previewSession = session;
    const generation = previewGeneration;
    if (visionToken) activeVisionToken = visionToken;
    const wrapper = $("cameraStreamWrapper");
    const img = $("cameraStreamImg");
    const statusEl = $("cameraStreamStatus");
    if (wrapper) wrapper.style.display = "block";
    if (pcPreviewTimer) return;

    const fetchFrame = async () => {
      if (generation !== previewGeneration || pcPreviewBusy || !wrapper || wrapper.style.display === "none") return;
      pcPreviewBusy = true;
      try {
        const tok = getAccessToken();
        const vtok = activeVisionToken || "";
        const headers = {};
        if (vtok) headers["X-Vision-Token"] = vtok;
        if (tok) {
          headers["Authorization"] = `Bearer ${tok}`;
          headers["X-Access-Token"] = tok;
        }
        const resp = await fetch(`/api/pro/camera/frame?t=${Date.now()}`, {
          method: "GET",
          headers,
          cache: "no-store",
        });
        if (generation !== previewGeneration) return;
        if (resp.ok) {
          const blob = await resp.blob();
          if (generation !== previewGeneration) return;
          if (blob && blob.size > 0 && img) {
            const nextUrl = URL.createObjectURL(blob);
            const prevUrl = pcPreviewObjectUrl;
            pcPreviewObjectUrl = nextUrl;
            img.src = nextUrl;
            if (prevUrl) {
              try { URL.revokeObjectURL(prevUrl); } catch (_) { }
            }
            if (statusEl) statusEl.textContent = "💻 电脑摄像头实时";
          }
        } else if (resp.status === 404) {
          if (statusEl) statusEl.textContent = "⏳ 电脑摄像头画面准备中...";
        }
      } catch (_) {
      } finally {
        if (generation === previewGeneration) pcPreviewBusy = false;
      }
    };

    fetchFrame();
    pcPreviewTimer = setInterval(fetchFrame, 140);
  }

  // Frame reads share the same slot and a heartbeat can invalidate a read.
  async function readArcadeStatus() {
    for (let attempt = 0; ; attempt++) {
      try {
        return await api("/api/arcade", { action: "status" });
      } catch (err) {
        if (attempt >= 2 || !["telemetry_busy", "stale_reply"].includes(err.message)) throw err;
        await new Promise(resolve => setTimeout(resolve, 50));
      }
    }
  }

  async function ensureGameReadyForVisionMode(mode, operation = visionOperation) {
    if (mode !== "gesture_game" && mode !== "gaze_game") return;
    if (nativeMode) throw Error("体感游戏需要连接电脑服务，手机直连灯板时不可用。");
    const hint = "请先在街机菜单选择并启动 #033 贪吃蛇或 #041 俄罗斯方块，再启用体感游戏。";
    let reply;
    try {
      reply = await readArcadeStatus();
    } catch {
      throw Error("无法确认当前对局，请稍后重试。" + hint);
    }
    if (operation !== visionOperation) return;
    // Read the existing cartridge without selecting, restarting or resuming it.
    const game = reply?.game_status;
    const gid = game?.game_id;
    const board = reply?.hardware_reply;
    const legacyMode = gid === 33 ? 19 : 21;
    if (reply?.status !== "ok" || reply.simulated || reply.source !== "esp32_hardware" ||
        ![33, 41].includes(gid) || ![1, 2].includes(game.state) || board?.arcade?.active === false ||
        (board?.mode !== undefined && ![32, legacyMode].includes(board.mode))) {
      throw Error(hint);
    }
    showArcadeGame(gid, reply);
  }

  function releaseLocalPhoneCapture() {
    phoneVisionEpoch += 1;
    activeNativeEpoch = 0;
    pendingCameraRequestId = "";
    if (pendingNativeCameraResolver) {
      try {
        pendingNativeCameraResolver({ status: "cancelled", reason: "local_stop" });
      } catch (e) { }
      pendingNativeCameraResolver = null;
    }
    if (currentVisionSessionId && window.AmadeusNative?.stopFrontCamera) {
      try {
        if (window.AmadeusNative.stopFrontCamera.length >= 1) {
          window.AmadeusNative.stopFrontCamera(currentVisionSessionId);
        } else {
          window.AmadeusNative.stopFrontCamera();
        }
      } catch (e) { }
    }
    if (phoneUploadTimer) {
      clearInterval(phoneUploadTimer);
      phoneUploadTimer = null;
    }
    phoneUploading = false;
    if (phoneStream && phoneStream.getTracks) {
      try {
        phoneStream.getTracks().forEach((t) => t.stop());
      } catch (e) { }
    }
    phoneStream = null;
    const video = $("phoneCameraVideo");
    if (video) { video.srcObject = null; video.style.display = "none"; }
    const img = $("phoneCameraImg");
    if (img) { img.src = ""; img.style.display = "none"; }
    const wrapper = $("phoneCameraWrapper");
    if (wrapper) wrapper.style.display = "none";
    const overlay = $("phoneCameraOverlay");
    if (overlay) {
      const ctx = overlay.getContext("2d");
      ctx.clearRect(0, 0, overlay.width, overlay.height);
    }
  }

  async function requestPcStop(sessionId, order) {
    // A nonempty target also keeps an older server from treating cancellation
    // of a pending start as a global stop. Late cleanup always uses the exact ID.
    const command = { enabled: false, source: "camera", session_id: sessionId || "pending" };
    if (order && pcIntent?.active) Object.assign(command, rememberPc(order, true, Boolean(sessionId || pcIntent?.confirmed)));
    try {
      return await api("/api/pro/vision", command);
    } catch (err) {
      return { error: err.message || "网络请求失败", networkError: true };
    }
  }

  function clearRejectedPcIntent(operation) {
    if (pcIntent?.active && !pagePcSessionId && !pcIntentUncertain &&
        pendingPcStarts.size === 0 && operation >= lastVisionStop) {
      rememberPc(Math.max(visionOperation, operation), false, false);
    }
  }

  async function requestPcStart(mode, operation, switching = false) {
    rememberPc(operation, true, Boolean(pagePcSessionId || pcIntent?.confirmed));
    pendingPcStarts.add(operation);
    let res;
    try {
      res = await api("/api/pro/vision", {
        enabled: true, source: "camera", mode, camera: Number($("camera").value),
        pc_page: pcIntent.page, pc_order: operation,
        ...(switching ? { pc_switch: true } : {}),
      });
    } catch (err) {
      pendingPcStarts.delete(operation);
      const rejected = nativeMode || err?.rejected === true;
      if (rejected) {
        clearRejectedPcIntent(operation);
      } else if (operation >= lastVisionStop) {
        pcIntentUncertain = true;
      }
      throw err;
    }
    pendingPcStarts.delete(operation);
    if (res?.running === true && res.source === "camera" && res.session_id && !res.error) {
      if (operation > lastVisionStop && operation > confirmedStart) {
        // Track only this page's successful starts, even if a later selection
        // is still being checked. Polling alone never grants stop ownership.
        confirmedStart = operation;
        pagePcSessionId = res.session_id;
        pcIntentUncertain = false;
        rememberPc(Math.max(operation, pcIntent.order), true, true);
        activeVisionSource = "camera";
        activeVisionMode = mode;
        activeVisionToken = res.vision_token || "";
        if (rejectedMode === visionOperation) {
          $("visionMode").value = mode;
          $("visionSummary").textContent = `电脑摄像头互动：${mode} · 运行中`;
          startPcCameraPreview(activeVisionToken);
        }
      } else if (operation < lastVisionStop) {
        // The server may have issued a new ID before Stop reached the old one.
        // Only the matching start reply can authorize cleanup of that new ID.
        const update = visionOperation === lastVisionStop && operation > confirmedStart;
        if (update) {
          confirmedStart = operation;
          pagePcSessionId = res.session_id;
          pcIntentUncertain = false;
          rememberPc(visionOperation, true, true);
        }
        const result = await requestPcStop(res.session_id);
        if (update && visionOperation === lastVisionStop && pagePcSessionId === res.session_id) {
          stopPcCameraPreview();
          cancelCalibration();
          lastPro = 0;
          showVisionStopResult(result);
        }
      }
    } else if (res?.running === false || res?.error) {
      clearRejectedPcIntent(operation);
    } else if (operation >= lastVisionStop) {
      pcIntentUncertain = true;
    }
    return res;
  }

  async function requestPhoneStop(sessionId, token) {
    const command = { enabled: false, source: "remote", session_id: sessionId };
    try {
      if (!token || nativeMode) return await api("/api/pro/vision", command);
      return await pairedHttp("/api/pro/vision", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Vision-Token": token,
          "X-Vision-Session": sessionId,
        },
        body: JSON.stringify(command),
      });
    } catch (err) {
      return { error: err.message || "网络请求失败", networkError: true, unconfirmed: true };
    }
  }

  function forgetPhoneSession() {
    currentVisionSessionId = null;
    activeVisionSource = null;
    activeVisionToken = "";
  }

  function stopped(result) {
    return result?.running === false && !result.error;
  }

  async function stopPhoneCamera() {
    const sid = currentVisionSessionId;
    if (sid && pendingPhoneStop?.sid === sid && pendingPhoneStop.epoch === phoneVisionEpoch)
      return pendingPhoneStop.request;
    releaseLocalPhoneCapture();
    if (!sid) return { cancelled: true };
    const epoch = phoneVisionEpoch;
    const request = requestPhoneStop(sid, activeVisionToken);
    pendingPhoneStop = { sid, epoch, request };
    try {
      const result = await request;
      if (epoch === phoneVisionEpoch && sid === currentVisionSessionId && stopped(result)) {
        forgetPhoneSession();
      }
      return result;
    } finally {
      if (pendingPhoneStop?.request === request) pendingPhoneStop = null;
    }
  }

  async function startPhoneCamera(mode, operation) {
    if (currentVisionSessionId) {
      await stopPhoneCamera();
      if (operation !== visionOperation) return;
      if (currentVisionSessionId) throw Error("上一次停止未确认，请先重试停止");
    }
    const wrapper = $("phoneCameraWrapper");
    const video = $("phoneCameraVideo");
    const img = $("phoneCameraImg");
    const overlay = $("phoneCameraOverlay");
    const info = $("phoneDetectionInfo");
    const tok = getAccessToken();
    state.token = tok;

    // The server assigns the session ID used for capture and scoped cleanup.
    const vRes = await api("/api/pro/vision", {
      enabled: true,
      source: "remote",
      mode: mode,
    });
    if (!vRes || vRes.error || vRes.running !== true || vRes.source !== "remote" || !vRes.session_id) {
      throw Error(vRes && vRes.error ? vRes.error : "无法在服务端创建手机视觉会话");
    }
    const sessionId = vRes.session_id;
    if (operation !== visionOperation || document.hidden) {
      // The service created this session after stop. Never stop a replacement.
      const result = await requestPhoneStop(sessionId, vRes.vision_token);
      if (!stopped(result) && !currentVisionSessionId && pendingPhoneStart === operation &&
          (!activeVisionSource || state.vision?.session_id === sessionId)) {
        currentVisionSessionId = sessionId;
        activeVisionToken = vRes.vision_token || "";
        activeVisionSource = "remote";
        $("visionBadge").textContent = "停止未确认";
        $("visionSummary").textContent = "停止未确认，点击可重试";
      }
      return;
    }
    stopPcCameraPreview();
    const sessionEpoch = ++phoneVisionEpoch;
    currentVisionSessionId = sessionId;
    confirmedStart = operation;
    pagePcSessionId = null;
    pcIntentUncertain = false;
    if (pcIntent) rememberPc(operation, false, false);
    activeVisionSource = "remote";
    activeVisionMode = mode;
    activeVisionToken = vRes.vision_token || "";

    let hasLocalPreview = false;
    let hasUploadAccepted = false;

    const handleStatus = (st) => {
      if (!st || typeof st !== "object") return;
      if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
      if (st.session_id && st.session_id !== sessionId) return;
      if (st.epoch && activeNativeEpoch && Number(st.epoch) !== activeNativeEpoch) return;
      if (st.state === "stopped") {
        if (st.session_id === sessionId && Number(st.epoch) > 0) void suspendPhoneVision();
        return;
      }
      if (st.request_id && pendingNativeCameraResolver && st.request_id === pendingCameraRequestId) {
        const resolveFn = pendingNativeCameraResolver;
        pendingNativeCameraResolver = null;
        pendingCameraRequestId = "";
        resolveFn(st);
      }
      if (st.epoch && (st.status === "started" || st.state === "camera_opened")) {
        activeNativeEpoch = Number(st.epoch);
      }
      if (st.state === "camera_opened" || st.status === "started") {
        if (info) info.textContent = "📷 摄像头已打开 (camera_opened)";
      } else if (st.state === "upload_error") {
        if (info) info.textContent = `⚠️ 上传失败: ${st.detail || "网络/权限异常"}`;
      } else if (st.state === "local_error") {
        if (info) info.textContent = `⚠️ 本地相机帧异常: ${st.detail || ""}`;
      }
    };
    window.onNativeCameraStatus = handleStatus;

    window.onNativeCameraFrame = function (b64, sid, epoch) {
      if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
      if (sid && sid !== sessionId) return;
      if (epoch && activeNativeEpoch && Number(epoch) !== activeNativeEpoch) return;
      if (img) img.src = "data:image/jpeg;base64," + b64;
      if (!hasLocalPreview) {
        hasLocalPreview = true;
        if (info && !hasUploadAccepted) info.textContent = "🖼 本地预览已就绪 (local_preview_ready)";
      }
    };

    window.onNativeCameraObservation = function (res, sid, epoch) {
      if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
      if (sid && sid !== sessionId) return;
      if (epoch && activeNativeEpoch && Number(epoch) !== activeNativeEpoch) return;
      if (!res || res.error) {
        if (info) info.textContent = `⚠️ 服务端处理异常: ${(res && res.error) || "未知错误"}`;
        return;
      }
      hasUploadAccepted = true;
      const obs = res.observation || {};
      const fresh = Boolean(res.observation_fresh !== undefined ? res.observation_fresh : !obs.stale);
      const devAck = res.device_command_acknowledged === true;
      const devAttempted = Boolean(res.device_command_attempted);
      const devSuffix = devAttempted
        ? (devAck ? " · 灯板已确认 (device_command_acknowledged)" : " · ⚠️ 灯板未确认")
        : "";
      if (overlay && img) {
        overlay.width = img.clientWidth || 320;
        overlay.height = img.clientHeight || 240;
        const octx = overlay.getContext("2d");
        octx.clearRect(0, 0, overlay.width, overlay.height);

        if (obs.hand) {
          const h = obs.hand;
          const hx = h.x * overlay.width;
          const hy = h.y * overlay.height;
          octx.beginPath();
          octx.arc(hx, hy, 16, 0, Math.PI * 2);
          octx.fillStyle = h.pinch
            ? "rgba(255, 235, 59, 0.9)"
            : "rgba(76, 175, 80, 0.9)";
          octx.fill();
          octx.lineWidth = 3;
          octx.strokeStyle = "#fff";
          octx.stroke();

          if (info) {
            info.textContent = (h.pinch ? "✋ 捏合抓取" : "👆 食指追踪中") + (fresh ? " (observation_fresh)" : "") + devSuffix;
          }
        } else if (obs.present) {
          if (info) {
            info.textContent = (obs.identity ? `👤 识别: ${obs.identity}` : "👤 人脸就绪") + (fresh ? " (observation_fresh)" : "") + devSuffix;
          }
        } else {
          if (info) info.textContent = "📤 帧已被服务端接收 (upload_accepted) · 正在捕捉手势/人脸..." + devSuffix;
        }
      }
    };

    // 1. Android APK native hardware camera bridge
    if (window.AmadeusNative && window.AmadeusNative.hasNativeCamera && window.AmadeusNative.hasNativeCamera()) {
      if (video) video.style.display = "none";
      if (img) img.style.display = "block";
      if (wrapper) wrapper.style.display = "block";
      if (typeof window.AmadeusNative.setCameraRotation === "function") {
        try { window.AmadeusNative.setCameraRotation(currentPhoneRotation); } catch (_) { }
      }

      let serverBase = state.serverOrigin || (window.location && window.location.origin) || "";
      if (!serverBase || serverBase.startsWith("file:")) {
        const savedUrl = localStorage.getItem("server_url") || "";
        serverBase = savedUrl;
      }
      if (!serverBase || serverBase.startsWith("file:")) {
        await stopPhoneCamera();
        throw Error("手机直连灯板模式下无法使用视觉交互，体感视觉需要连接电脑服务");
      }
      serverBase = serverBase.replace(/\/+$/, "");
      const uploadUrl = `${serverBase}/api/pro/camera/frame?mode=${encodeURIComponent(mode)}&session_id=${encodeURIComponent(sessionId)}`;

      if (info) info.textContent = "⏳ 等待授权...";
      if (typeof window.AmadeusNative.requestFrontCamera === "function") {
        const reqId = `cam_${Date.now()}_${sessionEpoch}`;
        pendingCameraRequestId = reqId;
        const statusPromise = new Promise((resolve) => {
          pendingNativeCameraResolver = resolve;
          setTimeout(() => {
            if (pendingCameraRequestId === reqId && pendingNativeCameraResolver) {
              const r = pendingNativeCameraResolver;
              pendingNativeCameraResolver = null;
              pendingCameraRequestId = "";
              r({ request_id: reqId, status: "timeout", reason: "client_timeout" });
            }
          }, 32000);
        });
        let initAckRaw = "";
        try {
          initAckRaw = window.AmadeusNative.requestFrontCamera(reqId, uploadUrl, mode, activeVisionToken);
        } catch (err) {
          await stopPhoneCamera();
          throw Error("无法发起原生前置摄像头请求: " + (err.message || err));
        }
        let initAck = null;
        try { initAck = typeof initAckRaw === "string" ? JSON.parse(initAckRaw) : initAckRaw; } catch (_) { }
        if (initAck && (initAck.status === "denied" || initAck.status === "failed")) {
          await stopPhoneCamera();
          throw Error("硬件前置摄像头未授权或不可用: " + (initAck.reason || initAck.status));
        }
        const finalSt = await statusPromise;
        if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
        if (!finalSt || finalSt.status !== "started") {
          await stopPhoneCamera();
          const rsn = (finalSt && (finalSt.reason || finalSt.status)) || "cancelled";
          throw Error("前置摄像头启动未完成: " + rsn);
        }
        activeNativeEpoch = Number(finalSt.epoch || 0);
        if (typeof window.AmadeusNative.setCameraRotation === "function") {
          try { window.AmadeusNative.setCameraRotation(currentPhoneRotation); } catch (_) { }
        }
        if (info) info.textContent = "📷 摄像头已打开 (camera_opened)";
        phoneStream = { isNative: true, sessionId, epoch: sessionEpoch };
        return;
      }

      const started = window.AmadeusNative.startFrontCamera(uploadUrl, mode);
      if (!started) {
        await stopPhoneCamera();
        throw Error("硬件前置摄像头无法打开或未授予相机权限");
      }
      if (typeof window.AmadeusNative.setCameraRotation === "function") {
        try { window.AmadeusNative.setCameraRotation(currentPhoneRotation); } catch (_) { }
      }
      if (info) info.textContent = "📷 摄像头已打开 (camera_opened)";
      phoneStream = { isNative: true, sessionId, epoch: sessionEpoch };
      return;
    }

    // 2. WebRTC getUserMedia for secure browser contexts
    const locHost = (window.location && window.location.hostname) || "";
    const locProto = (window.location && window.location.protocol) || "";
    const isLocalHost = locHost === "localhost" || locHost === "127.0.0.1" || locHost === "::1";
    if (typeof window !== "undefined" && !window.isSecureContext && locProto !== "https:" && !isLocalHost) {
      await stopPhoneCamera();
      throw Error("手机浏览器在非安全上下文 (HTTP) 下禁止访问摄像头，请使用正式 APK 或通过 HTTPS / 电脑摄像头 访问");
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      await stopPhoneCamera();
      throw Error("当前浏览器运行环境未开放 WebRTC 权限，请使用最新版 APK 或选择【电脑摄像头】");
    }
    if (img) img.style.display = "none";
    if (video) video.style.display = "block";

    const canvas = $("phoneCameraHidden") || document.createElement("canvas");
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: {
          facingMode: { exact: "user" },
          width: { ideal: 480 },
          height: { ideal: 480 },
        },
        audio: false,
      });
    } catch (err) {
      if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
      await stopPhoneCamera();
      throw Error("未授予摄像头权限或摄像头无法打开: " + (err.message || err));
    }
    if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) {
      try { stream.getTracks().forEach((t) => t.stop()); } catch (_) { }
      return;
    }
    // Exact constraints are authoritative when the browser omits facingMode.
    // Check the selected track too, before binding a preview or starting uploads.
    try {
      const facing = stream.getVideoTracks?.()[0]?.getSettings?.().facingMode;
      if (facing && facing !== "user") throw Error("未获得前置摄像头，已停止采集");
    } catch (error) {
      stream.getTracks().forEach(track => { try { track.stop(); } catch (_) {} });
      await stopPhoneCamera();
      throw error;
    }
    phoneStream = stream;
    video.srcObject = stream;
    if (video.play) { await video.play().catch(() => { }); }
    if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
    if (wrapper) wrapper.style.display = "block";
    if (info) info.textContent = "📷 摄像头已打开 · 本地预览就绪 (local_preview_ready)";

    canvas.width = 256;
    canvas.height = 256;
    const ctx = canvas.getContext("2d");
    const vTokenSnapshot = activeVisionToken;

    phoneUploadTimer = setInterval(async () => {
      if (phoneUploading || !phoneStream || video.readyState < 2) return;
      if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
      phoneUploading = true;
      try {
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        const blob = await new Promise((res) =>
          canvas.toBlob(res, "image/jpeg", 0.65)
        );
        if (!blob || sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;

        // Keep uploads bound to the approved session if a mode switch fails.
        const url = `/api/pro/camera/frame?mode=${encodeURIComponent(mode)}&session_id=${encodeURIComponent(sessionId)}`;

        const headers = {
          "Content-Type": "image/jpeg",
          "X-Vision-Mode": mode,
          "X-Vision-Session": sessionId,
          "X-Camera-Mirrored": "true",
        };
        if (vTokenSnapshot) headers["X-Vision-Token"] = vTokenSnapshot;
        if (tok) {
          headers["Authorization"] = "Bearer " + tok;
          headers["X-Access-Token"] = tok;
        }

        const response = await fetch(url, {
          method: "POST",
          headers,
          body: blob,
        });

        if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
        if (response.ok) {
          const res = await response.json();
          if (sessionEpoch !== phoneVisionEpoch || sessionId !== currentVisionSessionId) return;
          window.onNativeCameraObservation && window.onNativeCameraObservation(res, sessionId);
        } else {
          if (info) info.textContent = `⚠️ 上传被拒绝 (HTTP ${response.status})`;
        }
      } catch (e) {
        if (sessionEpoch === phoneVisionEpoch && info) {
          info.textContent = `⚠️ 帧上传失败: ${e.message || "网络异常"}`;
        }
      } finally {
        if (sessionEpoch === phoneVisionEpoch) phoneUploading = false;
      }
    }, 150);
  }

  if ($("cameraSource")) {
  $("cameraSource").addEventListener("change", () => {
    const src = $("cameraSource").value;
    if ($("pcCameraConfig")) {
      $("pcCameraConfig").style.display = src === "pc" ? "block" : "none";
    }
  });
}

bind("cameraDetectBtn", async () => {
  try {
    const r = await api("/api/pro/camera/devices", undefined, "GET");
    if (r?.simulated) {
      notice("演示模式不检测电脑摄像头，保留当前编号");
    } else if (r && r.devices && r.devices.length) {
      notice(`已检测到 ${r.devices.length} 个可用摄像头: ` + r.devices.map(d => `${d.name}`).join(", "));
      $("camera").value = r.devices[0].id;
    } else {
      notice("未检测到可用摄像头，保留当前编号");
    }
  } catch (e) {
    notice("摄像头探测: " + e.message);
  }
});

bind("visionStart", async () => {
  const src = $("cameraSource") ? $("cameraSource").value : "phone";
  const selectedMode = $("visionMode") ? $("visionMode").value : "fingertip";
  const operation = ++visionOperation;
  pendingPhoneStart = src === "phone" ? operation : null;
  try {
    await ensureGameReadyForVisionMode(selectedMode, operation);
  } catch (err) {
    if (pendingPhoneStart === operation) pendingPhoneStart = null;
    if (operation === visionOperation) notice(err.message);
    return;
  }
  if (operation !== visionOperation) {
    if (pendingPhoneStart === operation) pendingPhoneStart = null;
    return;
  }
  if (src === "phone") {
    try {
      await startPhoneCamera(selectedMode, operation);
      if (operation !== visionOperation || !phoneStream) return;
      notice("手机前置摄像头已开启，正在向灯板同步");
      $("visionBadge").textContent = "运行中";
      $("visionSummary").textContent = `手机前置互动：${selectedMode} · 等待首帧`;
    } catch (err) {
      if (operation !== visionOperation) return;
      if (currentVisionSessionId) {
        $("visionBadge").textContent = "停止未确认";
        $("visionSummary").textContent = "会话开启受阻且停止未确认，点击可重试";
      } else if (pagePcSessionId && activeVisionSource === "camera") {
        // A rejected takeover did not replace this page's confirmed PC session.
        if (activeVisionMode) $("visionMode").value = activeVisionMode;
      } else {
        activeVisionSource = null;
      }
      notice("前置摄像头启动提示: " + err.message);
    } finally {
      if (pendingPhoneStart === operation) pendingPhoneStart = null;
    }
  } else {
    await stopPhoneCamera();
    if (operation !== visionOperation) return;
    if (currentVisionSessionId) throw Error("手机视觉停止未确认，请先重试停止");
    const res = await requestPcStart(selectedMode, operation);
    if (operation !== visionOperation) return;
    if (!res || res.error || res.running !== true || res.source !== "camera" || !res.session_id) {
      if (!currentVisionSessionId && !pagePcSessionId) activeVisionSource = null;
      notice("摄像头启动提示: " + (res?.error || "电脑摄像头会话未确认"));
    } else {
      notice("已开启电脑摄像头互动");
      $("visionBadge").textContent = "运行中";
      $("visionSummary").textContent = `电脑摄像头互动：${selectedMode} · 运行中`;
      startPcCameraPreview(activeVisionToken);
    }
  }
  lastPro = 0;
  setTimeout(() => poll(), 500);
});
if ($("visionMode")) {
  $("visionMode").addEventListener("change", async () => {
    const newMode = $("visionMode").value;
    if (!activeVisionSource && !phoneStream && !state.vision?.running) return;
    if (pendingPhoneStart && !phoneStream) return;
    if (!pagePcSessionId && !currentVisionSessionId) return;
    const operation = ++visionOperation;
    pendingPhoneStart = currentVisionSessionId ? operation : null;
    try {
      await ensureGameReadyForVisionMode(newMode, operation);
      if (operation !== visionOperation) return;
      const isPhoneActive = Boolean(currentVisionSessionId || (phoneStream && phoneStream.isNative) || activeVisionSource === "remote");
      if (isPhoneActive) {
        if (!currentVisionSessionId) return;
        await startPhoneCamera(newMode, operation);
        if (operation !== visionOperation || !phoneStream) return;
        notice(`已切换手机前置互动方式：${newMode}`);
      } else if (activeVisionSource === "camera" || state.vision?.source === "camera") {
        const res = await requestPcStart(newMode, operation, true);
        if (operation !== visionOperation) return;
        if (!res || res.error || res.running !== true || res.source !== "camera" || !res.session_id) {
          throw Error(res?.error || "无法切换电脑摄像头互动方式");
        }
        $("visionSummary").textContent = `电脑摄像头互动：${newMode} · 运行中`;
        startPcCameraPreview(activeVisionToken);
        notice(`已切换电脑摄像头互动方式：${newMode}`);
      }
    } catch (err) {
      if (operation !== visionOperation) return;
      rejectedMode = operation;
      if (activeVisionSource && activeVisionMode && $("visionMode").value === newMode) {
        $("visionMode").value = activeVisionMode;
      }
      notice("切换互动方式提示: " + (err.message || err));
    } finally {
      if (pendingPhoneStart === operation) pendingPhoneStart = null;
    }
  });
}
bind("visionStop", async () => {
  const operation = ++visionOperation;
  lastVisionStop = operation;
  if (!pendingPhoneStart && !currentVisionSessionId && !pagePcSessionId && !pcIntent?.active) {
    lastPro = 0;
    notice(state.vision?.awaiting_first_frame ? "本机未采集，等待首帧的会话将在超时后自动结束" :
      state.vision?.running ? "本机未采集，其他视觉会话仍在运行" : "本页没有待停止的视觉会话");
    return;
  }
  // A pending phone request is not a handoff. Stop the confirmed PC session first.
  const pcTarget = pagePcSessionId;
  const isPhone = currentVisionSessionId || (!pcTarget && !pcIntent?.active && pendingPhoneStart);
  const wasPcConfirmed = Boolean(pcTarget || pcIntent?.confirmed);
  const res = isPhone ? await stopPhoneCamera() : await requestPcStop(pcTarget, operation);
  // A late PC start can already have triggered a more recent, scoped stop.
  if (operation !== visionOperation || (!isPhone && pcTarget !== pagePcSessionId)) return;
  stopPcCameraPreview();
  cancelCalibration();
  lastPro = 0;

  showVisionStopResult(res, !isPhone && !wasPcConfirmed);
});

function showVisionStopResult(res, pcPendingCancel = false) {
  if (res?.cancelled) {
    // No phone session was assigned. Do not report a server-side stop.
    if (!pagePcSessionId && !state.vision?.running) $("visionBadge").textContent = "未启用";
    notice("已取消手机摄像头启动请求");
    return;
  }
  if (stopped(res)) {
    pagePcSessionId = null;
    pcIntentUncertain = false;
    if (pcIntent) rememberPc(visionOperation, false, false);
    activeVisionToken = "";
    activeVisionSource = null;
    state.vision = res;
    $("visionBadge").textContent = "未启用";
    $("visionSummary").textContent = "摄像头未启用";
    notice(pcPendingCancel ? "已取消电脑摄像头启动请求" : "摄像头已停止");
  } else {
    const running = res?.running === true && !res.error;
    notice(running ? "停止未确认，服务端仍在运行" : "停止未确认");
    $("visionBadge").textContent = running ? "运行中" : "停止未确认";
    $("visionSummary").textContent = "停止未确认，点击可重试";
  }
}

if (window.AmadeusNative && typeof window.AmadeusNative.setCameraRotation === "function") {
  try { window.AmadeusNative.setCameraRotation(currentPhoneRotation); } catch (_) { }
}
if ($("rotatePhoneCameraBtn")) {
  $("rotatePhoneCameraBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    e.preventDefault();
    cancelCalibration();
    currentPhoneRotation = (currentPhoneRotation + 90) % 360;
    if (window.AmadeusNative && window.AmadeusNative.setCameraRotation) {
      window.AmadeusNative.setCameraRotation(currentPhoneRotation);
    }
    notice(`已顺时针旋转至: ${currentPhoneRotation}°`);
  });
}
bind("enroll", async () => {
  const name = $("identity").value.trim();
  if (!name) throw Error("请填写登记名称");
  await api("/api/pro/enroll", { name });
  notice("当前人脸已登记到电脑本地");
});
const targets = [
  [0.1, 0.1],
  [0.5, 0.1],
  [0.9, 0.1],
  [0.1, 0.5],
  [0.5, 0.5],
  [0.9, 0.5],
  [0.1, 0.9],
  [0.5, 0.9],
  [0.9, 0.9],
];
let calibration = null, targetDot = null;
function cancelCalibration(message = "校准已取消，请重新开始") {
  if (calibration) $("calibration").textContent = message;
  calibration = null;
  targetDot?.remove();
  targetDot = null;
}
function checkCalibration(vision) {
  if (!calibration) return false;
  if (!vision?.running || !vision.calibration_context?.session_id ||
      JSON.stringify(vision.calibration_context) !== JSON.stringify(calibration.context)) {
    cancelCalibration("摄像头或画面设置已变化，请重新校准");
    return false;
  }
  return true;
}
function calibrationText() {
  targetDot?.remove();
  const index = calibration.samples.length, target = targets[index];
  $("calibration").textContent = `注视橙色圆点，点击采集或按空格 (${index}/9)`;
  targetDot = document.createElement("div");
  targetDot.className = "calibration-dot";
  targetDot.style.left = target[0] * 100 + "%";
  targetDot.style.top = target[1] * 100 + "%";
  document.body.append(targetDot);
}
bind("calibrate", () => {
  if (!state.vision?.running) throw Error("请先启用视觉");
  calibration = { context: state.vision.calibration_context, samples: [] };
  calibrationText();
});
bind("sampleGaze", async () => {
  const run = calibration;
  if (!run || !targetDot) throw Error("请先开始九点校准");
  const { vision } = await api("/api/pro/status", undefined, "GET");
  if (run !== calibration || !checkCalibration(vision)) return;
  const o = vision.observation;
  if (!vision.fresh || !vision.calibration_frame_current || !o?.present ||
      !Number.isFinite(o.iris_x) || !Number.isFinite(o.iris_y))
    throw Error("请正对摄像头以识别人脸与视线");
  const samples = run.samples;
  samples.push([o.iris_x, o.iris_y, ...targets[samples.length]]);
  if (samples.length < targets.length) return calibrationText();

  const payload = { samples, calibration_context: run.context };
  try {
    // The phone's calibration belongs to its upload session, including when
    // the browser has a stale admin credential from an earlier installation.
    const r = currentVisionSessionId && activeVisionToken && !nativeMode
      ? await pairedHttp("/api/pro/calibrate", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Vision-Token": activeVisionToken,
          "X-Vision-Session": currentVisionSessionId,
        },
        body: JSON.stringify(payload),
      })
      : await api("/api/pro/calibrate", payload);
    if (run !== calibration) return;
    cancelCalibration("九点视线校准已完成");
    notice(`视线校准已完成（拟合误差 ${Number(r.rms_training_error).toFixed(4)}）`);
  } catch (error) {
    if (run !== calibration) return;
    cancelCalibration("未能确认校准结果，请重新开始九点校准");
    throw error;
  }
});
document.addEventListener("keydown", (e) => {
  if (
    e.code === "Space" &&
    targetDot &&
    !["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(
      document.activeElement.tagName,
    )
  ) {
    e.preventDefault();
    $("sampleGaze").click();
  }
});
async function listMemory() {
  const list = await api("/api/pro/memory", undefined, "GET");
  $("memories").replaceChildren();
  for (const item of list) {
    const p = document.createElement("p"),
      text = document.createElement("span"),
      b = document.createElement("button");
    text.textContent = item.text;
    b.textContent = "删除";
    b.className = "quiet";
    b.onclick = async () => {
      try {
        await api("/api/pro/memory", { id: item.id }, "DELETE");
        await listMemory();
      } catch (e) {
        notice(e.message);
      }
    };
    p.append(text, b);
    $("memories").append(p);
  }
  if (!list.length) $("memories").textContent = "还没有保存的记忆。";
}
bind("listMemory", listMemory);
bind("addMemory", async () => {
  const text = $("memoryText").value.trim();
  if (!text) throw Error("先写下想记住的内容");
  await api("/api/pro/memory", { text });
  $("memoryText").value = "";
  await listMemory();
  notice("记忆已保存");
});
bind("addDocument", async () => {
  const text = $("memoryText").value.trim();
  if (!text) throw Error("先填写参考资料");
  const r = await api("/api/pro/documents", { text });
  notice(`已导入 ${r.chunks} 段资料`);
});
const draft = new Uint8Array(768),
  editor = $("editor"),
  draftContext = editor.getContext("2d");
let drawing = false;
function drawDraft() {
  draftContext.fillStyle = "#111316";
  draftContext.fillRect(0, 0, 320, 320);
  for (let i = 0; i < 256; i++) {
    draftContext.fillStyle = `rgb(${draft.slice(i * 3, i * 3 + 3).join(",")})`;
    draftContext.fillRect((i % 16) * 20, Math.floor(i / 16) * 20, 19, 19);
  }
}
function paint(e) {
  const r = editor.getBoundingClientRect(),
    x = Math.floor(((e.clientX - r.left) / r.width) * 16),
    y = Math.floor(((e.clientY - r.top) / r.height) * 16);
  if (x < 0 || x > 15 || y < 0 || y > 15) return;
  for (let k = 0; k < 3; k++)
    draft[(y * 16 + x) * 3 + k] = parseInt(
      $("color").value.slice(1 + k * 2, 3 + k * 2),
      16,
    );
  drawDraft();
}
editor.onpointerdown = (e) => {
  drawing = true;
  editor.setPointerCapture(e.pointerId);
  paint(e);
};
editor.onpointermove = (e) => {
  if (drawing) paint(e);
};
editor.onpointerup = editor.onpointercancel = () => (drawing = false);
const draftHex = () =>
  Array.from(draft, (v) => v.toString(16).padStart(2, "0")).join("");
bind("clearCanvas", () => {
  draft.fill(0);
  drawDraft();
});
bind("sendCanvas", async () => {
  await api("/api/pro/canvas", { hex: draftHex() });
  notice("画布已确认");
});
bind("saveCanvas", () => {
  if (navigator.userAgent.includes("AmadeusAndroid")) {
    location.href = "amadeus://export?hex=" + draftHex();
    return;
  }
  const url = URL.createObjectURL(
    new Blob([JSON.stringify({ width: 16, height: 16, hex: draftHex() })], {
      type: "application/json",
    }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = "amadeus-canvas.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
});
$("loadCanvas").onchange = async (e) => {
  try {
    const file = e.target.files[0];
    if (!file) return;
    if (file.size > 16384) throw Error("画布文件过大");
    const d = JSON.parse(await file.text());
    if (d.width !== 16 || d.height !== 16 || !/^[0-9a-f]{1536}$/i.test(d.hex))
      throw Error("需要 16×16 RGB JSON 画布");
    for (let i = 0; i < 768; i++)
      draft[i] = parseInt(d.hex.slice(i * 2, i * 2 + 2), 16);
    drawDraft();
    notice("画布已导入，点击“应用到灯板”即可显示");
  } catch (error) {
    notice(error.message);
  } finally {
    e.target.value = "";
  }
};
function openConnection() {
  if (navigator.userAgent.includes("AmadeusAndroid")) {
    location.href = "amadeus://settings";
    return;
  }
  $("serverUrl").value = location.protocol === "file:" ? "" : location.origin;
  $("connectionDialog").showModal();
}
bind("openConnection", openConnection);
bind("connectionSettings", openConnection);
bind("closeConnection", () => $("connectionDialog").close());
$("serverForm").onsubmit = (e) => {
  e.preventDefault();
  try {
    const url = new URL($("serverUrl").value.trim());
    if (
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password
    )
      throw Error("请输入完整的 HTTP(S) 服务地址");
    location.assign(url.origin + "/");
  } catch (error) {
    notice(error.message);
  }
};
bind("runCeremony", async () => {
  await api("/api/ceremony", {});
  notice("已请求播放连接自检提示");
});
bind("refreshStatus", () => {
  lastGeneral = lastPro = 0;
  return poll();
});
bind("retryConnection", () => {
  pairedHttp.resetPairing();
  lastGeneral = lastPro = 0;
  return poll();
});
function updateVisionStatus(vision) {
  state.vision = vision;
  checkCalibration(vision);
  $("visionStatus").textContent = JSON.stringify(vision, null, 2);
  if (currentVisionSessionId && (!vision.running || vision.source === "camera" ||
      (vision.session_id && vision.session_id !== currentVisionSessionId))) {
    releaseLocalPhoneCapture();
    forgetPhoneSession();
    notice(vision.running ? "视觉会话已切换，本机采集已停止" : "摄像头已停止");
  }
  const waiting = vision.running && vision.source === "remote" && vision.awaiting_first_frame;
  $("visionBadge").textContent = waiting ? "等待首帧" : vision.running ? "运行中" : "未启用";
  if (vision.running) {
    if (!phoneStream && !currentVisionSessionId) {
      activeVisionSource = vision.source || "camera";
      activeVisionMode = vision.mode;
    }
  } else if (!phoneStream && !currentVisionSessionId) {
    activeVisionSource = null;
  }
  if (phoneStream) {
    const live = vision.source === "remote" && vision.fresh === true && !waiting;
    $("visionBadge").textContent = waiting ? "等待首帧" : live ? "运行中" : "等待新帧";
    $("visionSummary").textContent = `手机前置互动：${activeVisionMode} · ${waiting ? "等待首帧" : live ? "实时传输中" : "等待新帧"}`;
  } else if (currentVisionSessionId && !pendingPhoneStart) {
    $("visionSummary").textContent = "本机采集已停止，服务端停止未确认，点击可重试";
  } else if (waiting) {
    $("visionSummary").textContent = "手机会话等待首帧，超时将自动结束";
  } else {
    $("visionSummary").textContent =
      vision.error ||
      (vision.running
        ? `互动方式：${vision.mode}${vision.fresh === false ? " · 暂无新鲜观测" : ""}`
        : "摄像头未启用");
  }
  if (!phoneStream && $("cameraStreamWrapper")) {
    if (vision.running && vision.source !== "remote") {
      startPcCameraPreview(null, vision.session_id);
      if ($("cameraDetectionInfo")) {
        const obs = vision.observation || {};
        if (obs.hand) {
          $("cameraDetectionInfo").textContent = obs.hand.pinch ? "✋ 捏合抓取" : "👆 食指追踪";
        } else if (obs.present) {
          $("cameraDetectionInfo").textContent = obs.identity ? `👤 识别: ${obs.identity}` : "👤 人脸就绪";
        } else {
          $("cameraDetectionInfo").textContent = "正在捕捉手势/人脸...";
        }
      }
    } else {
      stopPcCameraPreview();
    }
  }
}

async function poll() {
  if (polling || document.hidden) return;
  polling = true;
  let stage = "service";
  try {
    const now = Date.now();
    if (!state.online || now - lastGeneral > 4000) {
      const revision = state.musicRevision;
      const s = await api("/api/status", undefined, "GET", 5000);
      if (revision === state.musicRevision && !state.musicPending) {
        state.general = s;
        connection(s);
        lastGeneral = now;
      }
      if (!nativeMode) openSocket();
    }
    if (nativeMode) {
      $("status").textContent = "APK 直连 ESP32：灯效、亮度、音量、倒计时和街机；AI、音乐和视觉需要电脑服务";
      if (state.board && state.page !== "settings" && (state.page !== "interaction" || !state.arcadeActive)) {
        stage = "frame"; renderFrame(await api("/api/pro/frame", undefined, "GET"));
      }
      lastError = ""; return;
    }
    stage = "features";
    if (!state.musicPending && now - lastPro > 1500) {
      const revision = state.musicRevision;
      const operation = visionOperation, epoch = phoneVisionEpoch;
      const p = await api("/api/pro/status", undefined, "GET", 6000);
      if (revision === state.musicRevision) $("status").textContent = JSON.stringify(p, null, 2);
      if (operation === visionOperation && epoch === phoneVisionEpoch &&
          typeof p.vision?.running === "boolean") {
        updateVisionStatus(p.vision);
      }
      if (revision === state.musicRevision) {
        state.musicUncertain = !!p.music.transitioning;
        updateMusic(p.music);
        lastPro = p.music.transitioning ? 0 : now;
      }
      if (state.page === "music" && libraryDirty) await loadLibrary();
    }
    stage = "frame";
    if (state.board && state.page !== "settings" && (state.page !== "interaction" || !state.arcadeActive)) {
      const f = await api("/api/pro/frame", undefined, "GET", 6000);
      renderFrame(f);
    }
    lastError = "";
  } catch (error) {
    if (error.message !== lastError) {
      lastError = error.message;
    }
    $("chatStatus").textContent = error.message;
    if (stage === "service") {
      connection(null);
      state.socket?.close();
    } else if (stage === "frame") {
      if (error.message === "telemetry_busy") return;
      $("frameTag").textContent = "同步中";
      $("frameSource").textContent = "正在同步灯板画面…";
    } else {
      $("status").textContent = "功能状态暂不可用：" + error.message;
      $("musicVoiceHint").textContent = "播放状态待确认。";
      $("voiceState").textContent = "可发送文字；板载语音状态见设置";
    }
  } finally {
    polling = false;
    clearTimeout(pollTimer);
    pollTimer = setTimeout(
      poll,
      state.online ? (state.page === "lights" ? 500 : 1000) : 4000,
    );
  }
}
async function suspendPhoneVision() {
  if (!pendingPhoneStart && !currentVisionSessionId) return;
  const operation = ++visionOperation;
  if (currentVisionSessionId) {
    $("visionBadge").textContent = "正在停止";
    $("visionSummary").textContent = "本机采集已停止，等待服务端确认";
  }
  const result = await stopPhoneCamera();
  if (operation === visionOperation) showVisionStopResult(result);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    syncDictation(null);
    cancelCalibration();
    suspendPhoneVision();
    if (state.arcadeActive && state.page === "interaction") releaseArcadeControls();
    clearInterval(arcadeHeartbeatTimer);
    clearTimeout(pollTimer);
    state.socket?.close();
  } else {
    lastGeneral = lastPro = 0;
    if (state.arcadeActive) {
      if (arcadeTransport.blocked || arcadeTransport.suspending) updateArcadeBlockedBadge(arcadeTransport.suspending ? "paused" : arcadeTransport.blockReason);
      else startArcadeHeartbeat();
    }
    poll();
  }
});
window.addEventListener("blur", () => { if (state.arcadeActive && state.page === "interaction") releaseArcadeControls(); });
window.addEventListener("pagehide", () => {
  suspendPhoneVision();
  if (state.arcadeActive && state.page === "interaction") releaseArcadeControls();
  clearInterval(arcadeHeartbeatTimer);
  clearTimeout(pollTimer);
  state.socket?.close();
  cancelCalibration();
  syncDictation(null);
});
function applyTheme(theme) {
  const norm = theme === "day" ? "day" : "night";
  const isDay = norm === "day";
  if (typeof document !== "undefined" && document && document.documentElement && document.documentElement.setAttribute) {
    document.documentElement.setAttribute("data-theme", norm);
    const metaThemeColor = document.querySelector('meta[name="theme-color"]');
    if (metaThemeColor) {
      metaThemeColor.setAttribute("content", isDay ? "#f5f2ee" : "#111316");
    }
  }
  const btn = $("toggleThemeBtn");
  if (btn) {
    btn.textContent = isDay ? "☀️" : "🌙";
    btn.title = isDay ? "切换为夜间模式" : "切换为日间模式";
  }
}
window.applyTheme = applyTheme;
let initialTheme = "night";
try {
  const nativeTheme = window.AmadeusNative && typeof window.AmadeusNative.getThemePreference === "function"
    ? window.AmadeusNative.getThemePreference()
    : "";
  if (nativeTheme === "day" || nativeTheme === "night") {
    initialTheme = nativeTheme;
    localStorage.setItem("kurisu_theme", initialTheme);
  } else {
    const lsTheme = localStorage.getItem("kurisu_theme");
    if (lsTheme === "day" || lsTheme === "night") initialTheme = lsTheme;
  }
} catch (_) {
  initialTheme = localStorage.getItem("kurisu_theme") || "night";
}
applyTheme(initialTheme);
if ($("toggleThemeBtn")) {
  $("toggleThemeBtn").addEventListener("click", () => {
    const cur = (document && document.documentElement && document.documentElement.getAttribute) ? document.documentElement.getAttribute("data-theme") : "night";
    const nextTheme = cur === "day" ? "night" : "day";
    localStorage.setItem("kurisu_theme", nextTheme);
    try {
      if (window.AmadeusNative && typeof window.AmadeusNative.setThemePreference === "function") {
        window.AmadeusNative.setThemePreference(nextTheme);
      }
    } catch (_) { }
    applyTheme(nextTheme);
  });
}

matrix2d($("homeMatrix"));
matrix2d($("matrixCanvas"));
drawDraft();
route();
connection(null);
poll();
}) ();
