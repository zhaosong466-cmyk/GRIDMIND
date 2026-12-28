/* ============================================================================
 * GRIDMIND · 赛控台前端逻辑  (pitwall/static/app.js)
 * ────────────────────────────────────────────────────────────────────────────
 * 设计说明（与 index.html / styles.css 配套，纯原生 ES2020，无构建、无外部依赖）
 *
 * 视觉概念 「PIT WALL TIMING SHEET / 围场计时纸」
 *   - 石墨黑台面 + 暖白通话记录纸 + 信号橙（操作/主动策略/正在听）+ 荧光绿（在线/播报）。
 *   - 左：赛况塔（计时塔式大号名次/圈数、S1-S3、圈速/差距、车手卡、UDP 链路）。
 *     中：工程师无线电（波形 + 状态胶囊 + 三档分段 + 暖白纸面记录 + 策略建议条 + 输入坞 + 大 PTT）。
 *     右：车辆遥测（大号速度、挡位盒、斜切 24 段 RPM、油门/刹车/转向条、ERS/燃油/DRS、四轮综合胎温图）
 *         + 赛会事件流（按时间倒序，tone 着色）。
 *   - HUD 模式为独立紧凑层：遥测摘要 + 最近通话纸条 + 竖向大 PTT，适合悬浮在游戏上。
 *
 * 交互与协议
 *   - WebSocket 同源 /ws：连接后发送 {"type":"snapshot"} 拉取快照，同时兼容服务端主动推 snapshot/state；
 *     支持完整 state（节流推送）与 patch（对象深合并、数组整体替换）；audio_level 驱动波形。
 *     指数退避重连（0.5s × 1.7^n + 抖动，上限 8s），首帧超时/断线期间回退 GET /api/state 轮询。
 *   - REST：/api/chat、/api/settings（仅提交变更字段，Key 留空不发送）、/api/settings/prompt/reset、
 *     /api/action（ptt_down/ptt_up/cancel_speech/play_chime/test_api/test_tts/set_gear/set_mic_mode/quit/set_overlay）。
 *   - PTT：仅指针事件驱动（pointerdown → ptt_down；pointerup / pointercancel / pointerleave /
 *     lostpointercapture / window pointerup / window blur → ptt_up），不绑定 Space/F9/Enter，
 *     避免与后端全局热键重复触发；键盘触发的 PTT 由 state.radio.listening 回显到按钮。
 *   - 设置：抽屉式 6 标签页，脏字段保护（设置变更不会覆盖正在编辑的内容），快捷键捕获后立即保存。
 *   - 安全：所有服务端文本只通过 textContent 写入 DOM；不使用 innerHTML/eval；无外部资源。
 *   - 性能：rAF 合并渲染；消息按 id 增量协调，不重建已有节点；波形仅在聆听/播报/研判时运行动画循环；
 *     空闲时无 rAF；尊重 prefers-reduced-motion。
 * ========================================================================== */

(() => {
  'use strict';

  /* ══════════════════════════════ 1. 常量与模板 ══════════════════════════════ */

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const P = '--';
  const GEAR_ORDER = ['concise', 'standard', 'detailed'];
  const GEAR_META = {
    concise: { label: '精简', en: 'CONCISE' },
    standard: { label: '标准', en: 'STANDARD' },
    detailed: { label: '详尽', en: 'DEEP DIVE' },
  };
  const PRIORITY_LABEL = { high: '高优先', medium: '中优先', low: '低优先' };
  const MIC_MODE_LABEL = { push_to_talk: '按键说话', always_on: '常开拾音' };
  const RADIO_LABEL = { idle: '待命', listening: '正在听', speaking: '播报中', thinking: '研判中', error: '语音异常' };
  const TYRE_ZH = { soft: '软胎', medium: '中性胎', hard: '硬胎', inter: '半雨胎', wet: '全雨胎' };
  const TYRE_CODE = { soft: 'S', medium: 'M', hard: 'H', inter: 'I', wet: 'W' };
  const RPM_MAX = 15000;
  const RPM_SEGMENTS = 24;
  const LOG_NEAR_PX = 96;
  const MAX_TOASTS = 4;
  const WS_BACKOFF_BASE_MS = 500;
  const WS_BACKOFF_MAX_MS = 8000;
  const HTTP_TIMEOUT = 15000;
  const ACTION_TIMEOUT = 12000;
  const TEST_TIMEOUT = 60000;

  const EMPTY_STATE = {
    app: { name: 'GRIDMIND', version: '1.0.0', demo_mode: false, overlay: false },
    connection: {
      udp_listening: false, udp_host: '127.0.0.1', udp_port: 20777, telemetry_live: false,
      last_packet_ms_ago: null, session_uid: null, packets_received: 0, packets_invalid: 0,
      packet_hz: 0, session_type: '等待遥测', simulated: false,
    },
    telemetry: {
      speed_kph: 0, gear: 0, rpm: 0, throttle: 0, brake: 0, steer: 0, drs: false,
      position: 0, total_cars: 0, lap: 0, total_laps: 0,
      last_lap_s: null, current_lap_s: null, best_lap_s: null,
      sectors: { s1: null, s2: null, s3: null },
      gap_ahead_s: null, gap_leader_s: null, fuel_kg: null, fuel_laps: null,
      ers_pct: null, ers_mode: '--', tyre: '--', tyre_age: null, tyre_wear_pct: null,
      tyre_temp_c: null, track_temp_c: null, air_temp_c: null, weather: '--', rain_pct: null,
      flags: '--', pit: false, pit_status: 0, penalties_s: 0, warnings: 0,
      engine_temp_c: null, damage_pct: null,
      player: { name: '等待车手', team: '--', car_number: null },
    },
    radio: {
      mode: 'push_to_talk', ptt_key: 'F9', state: 'idle', engine_state: 'idle',
      listening: false, speaking: false, thinking: false, level: 0,
      mic_available: false, mic_error: null, tts_available: false, asr_available: false,
      last_transcript: null, partial_transcript: null, echo_guard: true,
    },
    ai: {
      ready: false, api_ready: false, paused: false, status: '未配置', gear: 'standard', gear_label: '标准', model: '',
      base_url: '', provider_label: 'OpenAI 兼容', last_error: null, proactive: true,
    },
    messages: [], suggestions: [], events: [], settings: {}, default_prompt: '',
  };

  /* ══════════════════════════════ 2. 通用小工具 ══════════════════════════════ */

  const E = {};
  document.querySelectorAll('[id]').forEach((node) => { E[node.id] = node; });

  const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const pad2 = (n) => String(n).padStart(2, '0');

  function cloneJson(v) { return JSON.parse(JSON.stringify(v)); }

  /** 深合并普通对象；数组与标量整体替换（用于 patch 与状态归一化）。 */
  function mergeInto(base, patch) {
    if (!isObj(patch)) return base;
    const out = isObj(base) ? { ...base } : {};
    for (const key of Object.keys(patch)) {
      const pv = patch[key];
      if (pv === undefined) continue;
      if (Array.isArray(pv)) out[key] = pv.slice();
      else if (isObj(pv)) out[key] = isObj(out[key]) ? mergeInto(out[key], pv) : mergeInto({}, pv);
      else out[key] = pv;
    }
    return out;
  }

  function normalizeState(raw) {
    const out = mergeInto(cloneJson(EMPTY_STATE), isObj(raw) ? raw : {});
    if (!isObj(out.app)) out.app = cloneJson(EMPTY_STATE.app);
    if (!isObj(out.connection)) out.connection = cloneJson(EMPTY_STATE.connection);
    if (!isObj(out.telemetry)) out.telemetry = cloneJson(EMPTY_STATE.telemetry);
    if (!isObj(out.telemetry.player)) out.telemetry.player = { name: '等待车手', team: '--', car_number: null };
    if (!isObj(out.telemetry.sectors)) out.telemetry.sectors = { s1: null, s2: null, s3: null };
    if (!isObj(out.radio)) out.radio = cloneJson(EMPTY_STATE.radio);
    if (!isObj(out.ai)) out.ai = cloneJson(EMPTY_STATE.ai);
    if (!Array.isArray(out.messages)) out.messages = [];
    if (!Array.isArray(out.suggestions)) out.suggestions = [];
    if (!Array.isArray(out.events)) out.events = [];
    if (!isObj(out.settings)) out.settings = {};
    return out;
  }

  function normalizeGear(v) {
    const s = String(v || '').toLowerCase();
    return GEAR_ORDER.includes(s) ? s : 'standard';
  }
  function normalizeMic(v) {
    return String(v || '') === 'always_on' ? 'always_on' : 'push_to_talk';
  }
  function gearLabel(v) {
    return (GEAR_META[normalizeGear(v)] || GEAR_META.standard).label;
  }
  function gearLabelForMessage(raw) {
    if (!raw) return '';
    const s = String(raw);
    return GEAR_META[s] ? GEAR_META[s].label : s.slice(0, 8);
  }

  function setText(node, text) {
    if (!node) return;
    if (node.textContent !== text) node.textContent = text;
  }
  function setData(node, key, value) {
    if (node && node.dataset[key] !== value) node.dataset[key] = value;
  }
  function setHidden(node, hidden) {
    if (node && node.hidden !== !!hidden) node.hidden = !!hidden;
  }
  function setStyle(node, prop, value) {
    if (node && node.style[prop] !== value) node.style[prop] = value;
  }
  function setClass(node, name, on) {
    if (node) node.classList.toggle(name, !!on);
  }
  function setAttr(node, name, value) {
    if (!node) return;
    if (value === null || value === undefined) { if (node.hasAttribute(name)) node.removeAttribute(name); }
    else if (node.getAttribute(name) !== String(value)) node.setAttribute(name, String(value));
  }

  /* 数字 / 时间 / 百分比格式化 ------------------------------------------------ */
  function fmtGroup(n) {
    const s = String(Math.round(Math.abs(n)));
    return s.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }
  function fmtInt(v) { return isNum(v) ? fmtGroup(v) : P; }
  function fmtOne(v) { return isNum(v) ? (Math.round(v * 10) / 10).toFixed(1) : P; }
  function fmtLapTime(sec) {
    if (!isNum(sec) || sec <= 0) return '--:--.---';
    const totalMs = Math.round(sec * 1000);
    const m = Math.floor(totalMs / 60000);
    const s = Math.floor((totalMs % 60000) / 1000);
    const ms = totalMs % 1000;
    return `${m}:${pad2(s)}.${String(ms).padStart(3, '0')}`;
  }
  function fmtSector(sec) { return isNum(sec) && sec > 0 ? sec.toFixed(3) : P; }
  function fmtGap(sec, leader) {
    if (!isNum(sec)) return P;
    if (leader && Math.abs(sec) < 0.0005) return '领跑';
    return `${sec < 0 ? '−' : '+'}${Math.abs(sec).toFixed(3)}`;
  }
  function fmtTemp(v) { return isNum(v) ? `${Math.round(v)}°C` : P; }
  function fmtPct(v) { return isNum(v) ? `${Math.round(v)}%` : P; }
  function fmtAgeShort(ms) {
    if (!isNum(ms)) return P;
    if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms`;
    if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
    return `${Math.floor(ms / 60000)} min`;
  }
  function fmtAgeLong(ms) {
    if (!isNum(ms)) return P;
    if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms 前`;
    if (ms < 60000) return `${(ms / 1000).toFixed(1)} s 前`;
    return `${Math.floor(ms / 60000)} 分钟前`;
  }
  function toDate(ts) {
    if (!isNum(ts)) return null;
    const d = new Date(ts * 1000);
    return Number.isFinite(d.getTime()) ? d : null;
  }
  function fmtClock(ts) {
    const d = toDate(ts);
    return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}` : '--:--';
  }
  function fmtClockSec(ts) {
    const d = toDate(ts);
    return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}` : '--:--:--';
  }
  function fmtFullDate(ts) {
    const d = toDate(ts);
    if (!d) return '';
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }
  function fmtLatency(ms) {
    if (!isNum(ms) || ms < 0) return '';
    return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
  }
  function fmtRangeValue(format, val) {
    if (!isNum(val)) return P;
    if (format === 'temp') return val.toFixed(2);
    if (format === 'rate') return `${val.toFixed(2)}×`;
    if (format === 'pct') return `${Math.round(val * 100)}%`;
    return String(val);
  }
  function pctText(v) { return isNum(v) ? `${Math.round(v)}%` : P; }

  /* 轮胎配方识别（未知值原样展示，不臆造） --------------------------------- */
  function tyreInfo(raw) {
    const s = String(raw === null || raw === undefined ? '' : raw).trim();
    if (!s || s === P) return { comp: 'none', label: P };
    const u = s.toUpperCase();
    let comp = 'none';
    if (['S', 'SO', 'SOFT', '软', '软胎'].includes(u) || u.includes('SOFT') || u.includes('软')) comp = 'soft';
    else if (['M', 'ME', 'MEDIUM', '中', '中性', '中性胎'].includes(u) || u.includes('MEDIUM') || u.includes('中')) comp = 'medium';
    else if (['H', 'HA', 'HARD', '硬', '硬胎'].includes(u) || u.includes('HARD') || u.includes('硬')) comp = 'hard';
    else if (['I', 'IN', 'INTER', 'INTERMEDIATE', '半雨', '半雨胎'].includes(u) || u.includes('INTER') || u.includes('半雨')) comp = 'inter';
    else if (['W', 'WE', 'WET', '全雨', '全雨胎'].includes(u) || u.includes('WET') || u.includes('全雨')) comp = 'wet';
    if (comp === 'none') return { comp: 'none', label: s.length > 10 ? `${s.slice(0, 10)}…` : s };
    const ascii = /^[\x20-\x7E]+$/.test(s);
    return { comp, label: ascii ? `${TYRE_ZH[comp]} ${TYRE_CODE[comp]}` : TYRE_ZH[comp] };
  }

  /* 内联 SVG 构造（动态节点绝不使用 innerHTML） ----------------------------- */
  function makeSvg(kind) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const stroke = { fill: 'none', stroke: 'currentColor', 'stroke-width': '1.8', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
    const add = (tag, attrs) => {
      const n = document.createElementNS(SVG_NS, tag);
      Object.keys(attrs).forEach((k) => n.setAttribute(k, attrs[k]));
      svg.appendChild(n);
    };
    if (kind === 'headset') {
      add('path', { ...stroke, d: 'M4 13a8 8 0 0 1 16 0' });
      add('rect', { ...stroke, x: '3', y: '12', width: '4', height: '7', rx: '1.6' });
      add('rect', { ...stroke, x: '17', y: '12', width: '4', height: '7', rx: '1.6' });
      add('path', { ...stroke, d: 'M19 19a4 4 0 0 1-4 3.2h-2' });
    } else if (kind === 'bolt') {
      add('path', { d: 'M13.2 2.5 5.4 13.4h5.2l-1 8.1 8-11.4h-5.3z', fill: 'currentColor' });
    } else if (kind === 'alert') {
      add('path', { ...stroke, d: 'M12 3.8 2.9 19.6h18.2z' });
      add('path', { ...stroke, d: 'M12 9.5v4.6M12 16.9v.3' });
    } else if (kind === 'wheel') {
      add('circle', { ...stroke, cx: '12', cy: '12', r: '8.2' });
      add('circle', { ...stroke, cx: '12', cy: '12', r: '2.4' });
      add('path', { ...stroke, d: 'M12 14.4V20M4.3 10.4h15.4M5.8 17.2l4.4-3.1M18.2 17.2l-4.4-3.1' });
    } else if (kind === 'check') {
      add('path', { ...stroke, 'stroke-width': '2', d: 'M4.5 12.5 9.8 17.8 19.5 6.8' });
    } else if (kind === 'warn') {
      add('path', { ...stroke, d: 'M12 3.8 2.9 19.6h18.2z' });
      add('path', { ...stroke, d: 'M12 9.5v4.6M12 16.9v.3' });
    } else {
      add('circle', { ...stroke, cx: '12', cy: '12', r: '9' });
      add('path', { ...stroke, d: 'M12 10.6V17M12 7.2v.3' });
    }
    return svg;
  }

  /* Toast：纯文本写入，最多同时显示 4 条，可点击提前关闭 */
  function showToast(message, tone, duration) {
    const stack = E.toastStack;
    const text = String(message === undefined || message === null ? '' : message).trim();
    if (!stack || !text) return;
    const kind = ['success', 'error', 'info'].includes(tone) ? tone : 'info';
    while (stack.children.length >= MAX_TOASTS) stack.removeChild(stack.firstElementChild);
    const el = document.createElement('div');
    el.className = 'toast';
    el.dataset.tone = kind;
    el.title = '点击关闭';
    const ico = spanEl('toast-ico');
    ico.setAttribute('aria-hidden', 'true');
    ico.appendChild(makeSvg(kind === 'success' ? 'check' : (kind === 'error' ? 'warn' : 'info')));
    const msg = spanEl('toast-msg', text);
    el.append(ico, msg);
    stack.appendChild(el);
    let removed = false;
    let timer = 0;
    const remove = () => {
      if (removed) return;
      removed = true;
      clearTimeout(timer);
      el.classList.add('is-leaving');
      window.setTimeout(() => { if (el.parentNode) el.parentNode.removeChild(el); }, 230);
    };
    const ttl = duration || 3600;
    timer = window.setTimeout(remove, kind === 'error' ? Math.max(ttl, 4800) : ttl);
    el.addEventListener('click', remove);
  }

  /* ══════════════════════════════ 3. 运行时状态 ══════════════════════════════ */

  let state = normalizeState({});
  let hasState = false;
  let renderQueued = false;
  let quitting = false;

  /* WebSocket / 链路状态 */
  let ws = null;
  let wsAttempt = 0;
  let wsTimer = 0;
  let wsFallbackTimer = 0;
  let wsStatus = 'connecting'; // connecting | open | reconnecting | offline
  let wsHadFrame = false;
  let fetchingState = false;

  /* 无线电波形 / 实时音频电平 */
  const audio = { level: 0, ts: 0, speaking: false };
  let pttHeld = false;
  let pttSource = '';
  let audioCtxSuppressed = false;
  let pttVisualState = null;

  /* 关键帧驱动 */
  let reducedMotion = false;
  let radioView = { mode: 'idle', listening: false, speaking: false, thinking: false };
  let typingJustShown = false;

  let motionQuery = null;

  function scheduleRender() {
    if (renderQueued) return;
    renderQueued = true;
    window.requestAnimationFrame(() => {
      renderQueued = false;
      renderAll();
    });
  }

  /* ══════════════════════════════ 4. HTTP / WS ══════════════════════════════ */

  function resultMessage(res, fallback) {
    if (res && typeof res === 'object') {
      const m = res.message || res.detail || res.error;
      if (typeof m === 'string' && m.trim()) return m.trim();
    }
    return fallback;
  }

  async function api(path, payload, options = {}) {
    const method = options.method || 'POST';
    const timeout = options.timeout || HTTP_TIMEOUT;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const init = { method, signal: controller.signal, headers: { Accept: 'application/json' } };
      if (method !== 'GET') {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(payload === undefined ? {} : payload);
      }
      const resp = await fetch(path, init);
      let data = null;
      try { data = await resp.json(); } catch (_err) { data = null; }
      if (isObj(data)) {
        if (typeof data.ok === 'boolean') {
          if (!data.ok && !data.message && !data.detail && !data.error) {
            data.message = resp.ok ? '操作未成功' : `请求失败（HTTP ${resp.status}）`;
          }
          return data;
        }
        return { ...data, ok: resp.ok, ...(resp.ok ? {} : { message: data.message || `请求失败（HTTP ${resp.status}）` }) };
      }
      return { ok: resp.ok, message: resp.ok ? undefined : `请求失败（HTTP ${resp.status}）` };
    } catch (err) {
      const aborted = err && err.name === 'AbortError';
      return { ok: false, message: aborted ? '请求超时，本地服务未及时响应' : '无法连接本地服务，请确认 GRIDMIND 正在运行' };
    } finally {
      clearTimeout(timer);
    }
  }

  function sendAction(action, extra, options = {}) {
    return api('/api/action', { action, ...(extra || {}) }, { timeout: options.timeout || ACTION_TIMEOUT });
  }

  function commitState(raw) {
    const prev = state;
    const next = normalizeState(raw);
    if (isObj(next.settings)) {
      const prevS = isObj(prev.settings) ? prev.settings : {};
      if (!Array.isArray(next.settings.input_devices) && Array.isArray(prevS.input_devices)) next.settings.input_devices = prevS.input_devices;
      if (!Array.isArray(next.settings.output_devices) && Array.isArray(prevS.output_devices)) next.settings.output_devices = prevS.output_devices;
    }
    state = next;
    hasState = true;
    scheduleRender();
  }

  function applyIncomingPatch(patch) {
    if (!isObj(patch)) return;
    commitState(mergeInto(state, patch));
  }

  async function fetchState() {
    if (fetchingState || quitting) return;
    fetchingState = true;
    try {
      const res = await api('/api/state', null, { method: 'GET', timeout: 4500 });
      if (!res || res.ok === false) return;
      let raw = res;
      if (isObj(res.state)) raw = res.state;
      else if (isObj(res.data) && isObj(res.data.state)) raw = res.data.state;
      else if (isObj(res.data) && (isObj(res.data.connection) || isObj(res.data.telemetry))) raw = res.data;
      if (isObj(raw) && (isObj(raw.connection) || isObj(raw.telemetry) || isObj(raw.app))) {
        wsHadFrame = true;
        const copy = { ...raw };
        if (copy.ok === true && !('ok' in EMPTY_STATE)) delete copy.ok;
        commitState(copy);
      }
    } finally {
      fetchingState = false;
    }
  }

  function setWsStatus(next) {
    if (wsStatus === next) return;
    wsStatus = next;
    scheduleRender();
  }

  function connectWS() {
    clearTimeout(wsTimer);
    if (quitting) return;
    if (!location.host) { setWsStatus('offline'); return; }
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      try { ws.onclose = null; ws.onerror = null; ws.onmessage = null; ws.close(); } catch (_err) { /* ignore */ }
    }
    if (wsAttempt > 0) setWsStatus('reconnecting');
    let socket;
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      socket = new WebSocket(`${proto}//${location.host}/ws`);
    } catch (_err) {
      scheduleReconnect();
      return;
    }
    ws = socket;
    wsHadFrame = false;
    socket.onopen = () => {
      if (ws !== socket) return;
      wsAttempt = 0;
      setWsStatus('open');
      try { socket.send(JSON.stringify({ type: 'snapshot' })); } catch (_err) { /* ignore */ }
      clearTimeout(wsFallbackTimer);
      wsFallbackTimer = setTimeout(() => {
        if (ws === socket && !wsHadFrame) fetchState();
      }, 1200);
    };
    socket.onmessage = (ev) => {
      if (ws !== socket) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch (_err) { return; }
      if (!isObj(msg)) return;
      handleWsMessage(msg);
    };
    socket.onerror = () => { /* onclose 随后触发重连 */ };
    socket.onclose = () => {
      if (ws !== socket) return;
      clearTimeout(wsFallbackTimer);
      ws = null;
      if (!quitting) scheduleReconnect();
    };
  }

  function scheduleReconnect() {
    if (quitting) return;
    wsAttempt = (wsAttempt || 0) + 1;
    const base = Math.min(WS_BACKOFF_MAX_MS, WS_BACKOFF_BASE_MS * Math.pow(1.7, wsAttempt - 1));
    const delay = Math.round(base * (0.85 + Math.random() * 0.3));
    setWsStatus('reconnecting');
    clearTimeout(wsTimer);
    wsTimer = setTimeout(connectWS, delay);
  }

  function handleWsMessage(msg) {
    const type = String(msg.type || '');
    if (type === 'snapshot' || type === 'state') {
      if (isObj(msg.state)) {
        wsHadFrame = true;
        clearTimeout(wsFallbackTimer);
        commitState(msg.state);
      } else if (type === 'snapshot') {
        clearTimeout(wsFallbackTimer);
        fetchState();
      }
    } else if (type === 'patch') {
      if (isObj(msg.patch)) {
        wsHadFrame = true;
        clearTimeout(wsFallbackTimer);
        applyIncomingPatch(msg.patch);
      }
    } else if (type === 'audio_level') {
      handleAudioLevel(msg);
    }
  }

  function handleAudioLevel(msg) {
    const prevSpeaking = audio.speaking;
    const lvl = Number(msg.level);
    if (Number.isFinite(lvl)) {
      audio.level = clamp(lvl, 0, 1);
      audio.ts = performance.now();
    }
    audio.speaking = !!msg.speaking;
    if (audio.speaking || prevSpeaking || radioView.mode === 'speaking' || radioView.mode === 'listening') {
      scheduleRender();
    }
  }

  /* ══════════════════════════════ 5. 波形引擎 ══════════════════════════════ */

  const wave = { mode: 'idle', target: 0, level: 0, raf: 0, last: 0, mainBars: [], hudBars: [] };

  function buildWaveBars(container, count) {
    const bars = [];
    if (!container) return bars;
    const frag = document.createDocumentFragment();
    for (let i = 0; i < count; i += 1) {
      const bar = document.createElement('i');
      frag.appendChild(bar);
      bars.push(bar);
    }
    container.textContent = '';
    container.appendChild(frag);
    return bars;
  }

  function wavePattern(i, n) {
    return 0.32 + 0.68 * Math.abs(Math.sin(i * 1.37 + n * 0.43 + 0.6));
  }

  function waveBarValue(mode, i, n, t, lvl) {
    const pat = wavePattern(i, n);
    if (mode === 'idle') return 0.15 + 0.19 * pat;
    if (reducedMotion) {
      if (mode === 'thinking') return 0.2 + 0.28 * pat;
      return clamp(0.17 + (0.22 + Math.max(lvl, 0.2) * 0.62) * pat, 0.1, 1);
    }
    if (mode === 'thinking') {
      const a = 0.5 + 0.5 * Math.sin(t * 5.4 + i * 0.82);
      return 0.15 + 0.26 * (0.35 + 0.65 * a) + 0.1 * pat;
    }
    const speed = mode === 'listening' ? 10.5 : 8.2;
    const w1 = 0.5 + 0.5 * Math.sin(t * speed + i * 0.74);
    const w2 = 0.5 + 0.5 * Math.sin(t * speed * 0.57 - i * 1.13 + 1.2);
    const drive = Math.max(Math.sqrt(Math.max(lvl, 0)), 0.24);
    const v = 0.1 + drive * (0.24 + 0.68 * (0.55 * w1 + 0.45 * w2)) + 0.07 * pat;
    return clamp(v, 0.08, 1);
  }

  function paintWaveSet(bars, mode, t, lvl) {
    const n = bars.length;
    for (let i = 0; i < n; i += 1) {
      const v = waveBarValue(mode, i, n, t, lvl);
      const tr = `scaleY(${v.toFixed(3)})`;
      const bar = bars[i];
      if (bar && bar.__tr !== tr) {
        bar.__tr = tr;
        bar.style.transform = tr;
      }
    }
  }

  function paintWave(now) {
    const mode = wave.mode;
    const t = (now || 0) / 1000;
    const lvl = clamp(wave.level, 0, 1);
    paintWaveSet(wave.mainBars, mode, t, lvl);
    paintWaveSet(wave.hudBars, mode, t, lvl);
  }

  function waveDriveTarget(mode) {
    if (mode === 'thinking') return 0.3;
    const r = state.radio || {};
    const stateLevel = isNum(r.level) ? clamp(r.level, 0, 1) : 0;
    const recent = audio.ts > 0 && (performance.now() - audio.ts) < 1500;
    return clamp(recent ? Math.max(stateLevel, audio.level) : stateLevel, 0, 1);
  }

  function waveFrame(now) {
    wave.raf = 0;
    if (wave.mode === 'idle' || reducedMotion) { paintWave(now); return; }
    const prev = wave.last || (now - 16);
    const dt = clamp((now - prev) / 1000, 0.001, 0.05);
    wave.last = now;
    wave.target = waveDriveTarget(wave.mode);
    wave.level += (wave.target - wave.level) * Math.min(1, dt * 13);
    paintWave(now);
    wave.raf = window.requestAnimationFrame(waveFrame);
  }

  function stopWaveLoop() {
    if (wave.raf) { window.cancelAnimationFrame(wave.raf); wave.raf = 0; }
    wave.last = 0;
  }

  function setWaveMode(mode) {
    const next = nextModeValue(mode);
    if (wave.mode === next) {
      if (next !== 'idle' && !reducedMotion && !wave.raf) wave.raf = window.requestAnimationFrame(waveFrame);
      return;
    }
    wave.mode = next;
    if (E.wave) E.wave.dataset.mode = next;
    if (E.hudWave) E.hudWave.dataset.mode = next;
    if (next === 'idle') { wave.level = 0; stopWaveLoop(); paintWave(performance.now()); return; }
    if (reducedMotion) { wave.level = waveDriveTarget(next); stopWaveLoop(); paintWave(performance.now()); return; }
    wave.last = 0;
    if (!wave.raf) wave.raf = window.requestAnimationFrame(waveFrame);
  }
  function nextModeValue(mode) {
    return ['idle', 'listening', 'speaking', 'thinking'].includes(mode) ? mode : 'idle';
  }

  /* ══════════════════════════════ 6. 通用视图计算 ══════════════════════════════ */

  function telemetryView() {
    const c = isObj(state.connection) ? state.connection : {};
    const t = isObj(state.telemetry) ? state.telemetry : {};
    const live = !!c.telemetry_live;
    const simulated = !!c.simulated || !!(state.app && state.app.demo_mode);
    const active = live || (isNum(t.speed_kph) && t.speed_kph > 0) || (isNum(t.rpm) && t.rpm > 0);
    return { c, t, live, simulated, active };
  }

  function gearValueText(gear) {
    if (gear === 0) return 'N';
    if (gear === -1 || gear === -2) return 'R';
    return isNum(gear) && gear > 0 ? String(Math.trunc(gear)) : P;
  }

  function inputNorm(v) {
    if (!isNum(v)) return null;
    const n = v > 1 ? v / 100 : v;
    return clamp(n, 0, 1);
  }

  /* 档位（带乐观更新，等待后端 state 对齐） --------------------------------- */
  let gearPending = null;
  let gearPendingUntil = 0;
  let gearSeq = 0;
  let gearActionBusy = false;

  function backendGear() {
    return normalizeGear((state.ai && state.ai.gear) || (state.settings && state.settings.gear));
  }
  function activeGear() {
    if (gearPending !== null) {
      if (Date.now() > gearPendingUntil || backendGear() === gearPending) {
        gearPending = null;
      } else {
        return gearPending;
      }
    }
    return backendGear();
  }

  /* HUD / 紧凑模式（带乐观更新） -------------------------------------------- */
  let overlayPending = null;
  let overlayPendingUntil = 0;
  let overlayBusy = false;

  function currentOverlay() {
    if (overlayPending !== null) {
      const actual = !!(state.app && state.app.overlay);
      if (Date.now() > overlayPendingUntil || actual === overlayPending) overlayPending = null;
      else return overlayPending;
    }
    return !!(state.app && state.app.overlay);
  }

  function linkInfo() {
    if (wsStatus === 'open') return { state: 'ok', pulse: 'on', label: '在线', title: '实时数据链路已连接（WebSocket）' };
    if (wsStatus === 'connecting') return { state: 'warn', pulse: 'on', label: '连接中', title: '正在连接本地实时服务…' };
    if (wsStatus === 'reconnecting') return { state: 'warn', pulse: 'on', label: '重连中', title: '实时链路中断，正在指数退避自动重连' };
    return { state: 'bad', pulse: 'off', label: '离线', title: '本地实时服务不可用' };
  }

  function udpInfo() {
    const c = isObj(state.connection) ? state.connection : {};
    const host = c.udp_host || (state.settings && state.settings.udp_host) || '127.0.0.1';
    const port = c.udp_port !== undefined && c.udp_port !== null ? c.udp_port : ((state.settings && state.settings.udp_port) || 20777);
    const simActive = !!c.telemetry_live && (!!c.simulated || !!(state.app && state.app.demo_mode));
    if (!hasState && wsStatus !== 'open') {
      return { state: 'idle', pulse: 'off', label: '等待遥测', title: `等待本地服务；UDP 目标 ${host}:${port}` };
    }
    if (simActive) {
      return {
        state: 'warn', pulse: 'on', label: '模拟遥测',
        title: `演示模式：正在使用合成遥测${isNum(c.packet_hz) ? ` · ${Math.round(c.packet_hz)} Hz` : ''}，未读取游戏 UDP`,
      };
    }
    if (!c.udp_listening) {
      return { state: 'bad', pulse: 'off', label: '未监听', title: `UDP ${host}:${port} 未监听，请检查端口占用或遥测设置` };
    }
    if (c.telemetry_live) {
      return {
        state: 'ok', pulse: 'on', label: c.simulated ? '模拟遥测' : '遥测在线',
        title: `正在接收 ${host}:${port} 遥测${isNum(c.packet_hz) ? ` · ${Math.round(c.packet_hz)} Hz` : ''}${c.session_type ? ` · ${c.session_type}` : ''}`,
      };
    }
    return { state: 'warn', pulse: 'on', label: '等待遥测', title: `UDP ${host}:${port} 监听中，等待 F1 25 遥测数据` };
  }

  let aiPauseBusy = false;
  function aiIsPaused() {
    return !!(state.ai && state.ai.paused);
  }
  function renderAiPauseUI(ai) {
    const paused = !!ai.paused;
    const label = paused ? '恢复 AI' : '暂停 AI';
    const title = paused
      ? 'AI 已暂停：当前回答已取消，聊天、主动提醒、识图、风格试跑、连接测试、云端识别均不会发起请求。点击恢复 AI 对话。'
      : '一键暂停工程师 AI 对话与所有走 API 的 AI 功能：取消当前回答，并阻止聊天、主动提醒、识图、风格试跑、连接测试、云端语音识别请求。遥测与本地数据仍正常更新。';
    [E.aiPauseBtn, E.hudAiPauseBtn].forEach((btn) => {
      if (!btn) return;
      btn.classList.toggle('is-paused', paused);
      btn.setAttribute('aria-pressed', paused ? 'true' : 'false');
      btn.disabled = aiPauseBusy;
      btn.title = title;
    });
    setText(E.aiPauseBtnLabel, label);
    setText(E.hudAiPauseBtnLabel, label);
  }
  async function toggleAiPause() {
    if (aiPauseBusy || !hasState) return;
    const target = !aiIsPaused();
    aiPauseBusy = true;
    renderAiPauseUI(isObj(state.ai) ? state.ai : {});
    try {
      const res = await sendAction('set_ai_paused', { paused: target }, { timeout: 8000 });
      if (res && res.ok) {
        showToast(res.message || (target ? 'AI 已暂停，所有 API 功能已停止' : 'AI 已恢复，可以继续对话'), target ? 'info' : 'success', 3600);
        if (wsStatus !== 'open') await fetchState();
      } else {
        showToast(resultMessage(res, target ? '暂停 AI 失败，请重试' : '恢复 AI 失败，请重试'), 'error', 4200);
      }
    } finally {
      aiPauseBusy = false;
      scheduleRender();
    }
  }

  function apiInfo() {
    const ai = isObj(state.ai) ? state.ai : {};
    const titleBits = [];
    if (ai.provider_label) titleBits.push(ai.provider_label);
    if (ai.model) titleBits.push(ai.model);
    if (ai.status) titleBits.push(ai.status);
    if (ai.last_error) titleBits.push(`最近错误：${ai.last_error}`);
    const title = `AI 接口：${titleBits.join(' · ') || '未配置'}`;
    if (ai.paused) return { state: 'warn', pulse: 'off', label: '已暂停', title: `${title} · 所有 API 与工程师对话已手动暂停` };
    if (ai.ready) return { state: 'ok', pulse: 'off', label: '就绪', title };
    if (ai.last_error) return { state: 'bad', pulse: 'off', label: '异常', title };
    const raw = typeof ai.status === 'string' && ai.status.trim() && ai.status.trim() !== '未配置' ? ai.status.trim() : '';
    if (raw) return { state: 'warn', pulse: 'off', label: raw.length > 6 ? `${raw.slice(0, 6)}…` : raw, title };
    return { state: 'idle', pulse: 'off', label: '未配置', title };
  }

  function applyChip(node, info) {
    if (!node) return;
    setData(node, 'state', info.state);
    if (info.pulse !== undefined) setData(node, 'pulse', info.pulse);
    if (info.title) node.title = info.title;
  }

  /* ══════════════════════════════ 7. 顶栏 / 赛况塔 / 遥测渲染 ══════════════════════════════ */

  function renderTopbar() {
    const app = isObj(state.app) ? state.app : {};
    const version = app.version ? String(app.version) : '1.0.0';
    setText(E.appVersion, `v${version}`);

    if (app.demo_mode) {
      applyChip(E.modeChip, { state: 'warn', pulse: 'on', title: '演示模式：当前使用合成 / 示例数据' });
      setText(E.modeLabel, '演示');
    } else {
      applyChip(E.modeChip, { state: 'ok', pulse: 'on', title: '实时模式：数据来自本机 F1 25 遥测' });
      setText(E.modeLabel, '实时');
    }
    const link = linkInfo();
    applyChip(E.linkChip, link);
    setText(E.linkLabel, link.label);
    const udp = udpInfo();
    applyChip(E.udpChip, udp);
    setText(E.udpLabel, udp.label);
    const api = apiInfo();
    applyChip(E.apiChip, api);
    setText(E.apiLabel, api.label);
    renderAiPauseUI(isObj(state.ai) ? state.ai : {});

    const gear = activeGear();
    const gl = gearLabel(gear);
    setText(E.topGearLabel, gl);
    if (E.topGearChip) E.topGearChip.title = `当前回答档位：${gl} · 点击切换（精简 → 标准 → 详尽）`;
    if (E.gearSeg) {
      E.gearSeg.querySelectorAll('button[data-gear]').forEach((btn) => {
        const on = btn.dataset.gear === gear;
        setClass(btn, 'is-active', on);
        setAttr(btn, 'aria-pressed', on ? 'true' : 'false');
      });
    }
    setText(E.hudGearTag, gl);
    setText(E.strategyGearNow, gl);
    setText(E.topGearChip ? E.topGearChip.querySelector('b') : null, gl);
  }

  function setTimingValue(node, text, accent) {
    if (!node) return;
    setText(node, text);
    setClass(node, 'is-empty', text === P || text === '--:--.---');
    setClass(node, 'is-accent', !!accent);
  }

  function renderTiming() {
    const { c, t, active } = telemetryView();
    const player = isObj(t.player) ? t.player : {};
    const session = c.session_type && String(c.session_type).trim() ? String(c.session_type).trim() : '等待遥测';
    setText(E.sessionBadge, session);
    setData(E.sessionBadge, 'live', active ? 'true' : 'false');
    if (E.sessionBadge) E.sessionBadge.title = `当前会话：${session}${c.session_uid ? ` · UID ${String(c.session_uid).slice(0, 8)}…` : ''}`;

    const pos = active && isNum(t.position) && t.position > 0 ? Math.trunc(t.position) : null;
    const cars = isNum(t.total_cars) && t.total_cars > 0 ? Math.trunc(t.total_cars) : null;
    setText(E.tPosition, pos !== null ? String(pos) : P);
    setText(E.tPosTotal, cars !== null ? `/${cars}` : '/--');

    const lap = active && isNum(t.lap) && t.lap > 0 ? Math.trunc(t.lap) : null;
    const totalLaps = isNum(t.total_laps) && t.total_laps > 0 ? Math.trunc(t.total_laps) : null;
    setText(E.tLap, lap !== null ? pad2(lap) : P);
    setText(E.tLapTotal, totalLaps !== null ? `/${pad2(totalLaps)}` : '/--');
    const posHero = E.tPosition ? E.tPosition.closest('.hero-cell') : null;
    const lapHero = E.tLap ? E.tLap.closest('.hero-cell') : null;
    if (posHero) setData(posHero, 'idle', pos === null ? 'true' : 'false');
    if (lapHero) setData(lapHero, 'idle', lap === null ? 'true' : 'false');

    const sectors = isObj(t.sectors) ? t.sectors : {};
    setText(E.tS1, active ? fmtSector(sectors.s1) : P);
    setText(E.tS2, active ? fmtSector(sectors.s2) : P);
    setText(E.tS3, active ? fmtSector(sectors.s3) : P);

    setTimingValue(E.tBest, active ? fmtLapTime(t.best_lap_s) : '--:--.---');
    setTimingValue(E.tLast, active ? fmtLapTime(t.last_lap_s) : '--:--.---');
    setTimingValue(E.tCurrent, active ? fmtLapTime(t.current_lap_s) : '--:--.---');
    setTimingValue(E.tGapAhead, active ? fmtGap(t.gap_ahead_s, false) : P);
    setTimingValue(E.tGapLeader, active ? fmtGap(t.gap_leader_s, true) : P, active && isNum(t.gap_leader_s) && Math.abs(t.gap_leader_s) < 0.0005 && normLeader(t));

    const hasProgress = active && lap !== null && totalLaps !== null;
    setHidden(E.lapProgressBox, !hasProgress);
    setHidden(E.timingWait, hasProgress);
    if (hasProgress) {
      const pct = clamp(lap / totalLaps, 0, 1) * 100;
      setStyle(E.lapProgressFill, 'width', `${pct.toFixed(1)}%`);
      setText(E.lapProgressText, `${lap}/${totalLaps} 圈 · ${Math.round(pct)}%`);
    } else {
      setStyle(E.lapProgressFill, 'width', '0%');
      setText(E.timingWaitText, active ? '实时遥测已接入 · 等待圈速与赛程数据' : '等待遥测 · 在 F1 25 开启 UDP 遥测输出后自动接入');
    }

    // driver card
    const num = isNum(player.car_number) && player.car_number > 0 ? String(Math.trunc(player.car_number)) : P;
    const name = active && player.name && String(player.name).trim() ? String(player.name).trim() : (active ? '车手' : '等待车手');
    const team = active && player.team && String(player.team).trim() && player.team !== P ? String(player.team).trim() : P;
    setText(E.dNumber, num);
    setText(E.dName, name);
    setText(E.dTeam, team);
    setData(E.driverCard, 'live', active ? 'true' : 'false');
    if (E.driverCard) E.driverCard.title = active ? `${name}${team !== P ? ` · ${team}` : ''}${num !== P ? ` · #${num}` : ''}` : '等待 F1 25 遥测中的车手信息';

    // UDP link card
    const host = c.udp_host || (state.settings && state.settings.udp_host) || '127.0.0.1';
    const port = c.udp_port !== undefined && c.udp_port !== null ? c.udp_port : ((state.settings && state.settings.udp_port) || 20777);
    setText(E.linkHost, `${host}:${port}`);
    const listening = !!c.udp_listening;
    const simulated = !!c.simulated || !!(state.app && state.app.demo_mode);
    const simActive = active && simulated;
    let linkState = 'idle';
    let linkText = '未监听';
    let linkSub = '本机回环 · 仅被动接收';
    let linkTitle = '';
    if (hasState) {
      if (simActive) {
        linkState = 'warn';
        linkText = '模拟输入';
        linkSub = '合成遥测 · 不读取游戏 UDP';
        linkTitle = '演示模式：当前遥测由后端合成，不经由游戏 UDP';
      } else if (!listening) {
        linkState = 'bad'; linkText = '未监听'; linkTitle = `UDP ${host}:${port} 未监听`;
      } else if (active) {
        linkState = 'ok'; linkText = '接收中'; linkTitle = `正在接收 ${host}:${port} 的实时遥测`;
      } else {
        linkState = 'warn'; linkText = '监听中'; linkTitle = `UDP ${host}:${port} 监听中，等待 F1 25 遥测`;
      }
    }
    setText(E.linkHostSub, linkSub);
    setData(E.linkStateTag, 'state', linkState);
    setText(E.linkStateTag, linkText);
    if (E.linkStateTag) E.linkStateTag.title = linkTitle;
    setText(E.cHz, isNum(c.packet_hz) ? `${Math.round(c.packet_hz)} Hz` : P);
    setText(E.cReceived, fmtInt(isNum(c.packets_received) ? c.packets_received : 0));
    setText(E.cInvalid, fmtInt(isNum(c.packets_invalid) ? c.packets_invalid : 0));
    setText(E.cAge, fmtAgeShort(c.last_packet_ms_ago));
  }
  function normLeader(t) {
    return telemetryView().active && isNum(t.gap_leader_s) && Math.abs(t.gap_leader_s) < 0.0005;
  }

  function renderTelemetry() {
    const { c, t, live, simulated, active } = telemetryView();
    setData(E.telemetryPanel, 'live', active ? 'true' : 'false');

    if (active) {
      const tagState = simulated ? 'sim' : 'ok';
      setData(E.telemetryLiveTag, 'state', tagState);
      setText(E.telemetryLiveText, simulated ? 'SIM · 模拟遥测' : 'LIVE · 实时');
      E.telemetryLiveTag.title = simulated ? '模拟遥测数据（用于演示 / 联调，非真实比赛数据）' : '正在接收实时遥测';
    } else {
      setData(E.telemetryLiveTag, 'state', 'idle');
      setText(E.telemetryLiveText, 'NO SIGNAL');
      E.telemetryLiveTag.title = '尚未收到 F1 25 遥测数据';
    }

    // speed & gear
    setText(E.tSpeed, active ? fmtInt(isNum(t.speed_kph) ? Math.max(0, t.speed_kph) : 0) : P);
    setText(E.tGear, active ? gearValueText(t.gear) : P);
    setHidden(E.tPit, !(active && t.pit === true));

    // RPM
    const rpm = active && isNum(t.rpm) ? Math.max(0, t.rpm) : null;
    setText(E.tRpm, rpm === null ? P : fmtGroup(rpm));
    const rpmPct = rpm === null ? 0 : clamp(rpm / RPM_MAX, 0, 1);
    const lit = Math.round(rpmPct * RPM_SEGMENTS);
    if (rpmView.lit !== lit) {
      rpmView.lit = lit;
      for (let i = 0; i < rpmSegs.length; i += 1) rpmSegs[i].classList.toggle('is-on', i < lit);
    }
    if (E.rpmBar) E.rpmBar.title = rpm === null ? '转速 --' : `转速 ${fmtGroup(rpm)} RPM`;

    // throttle / brake / steer
    const thr = active ? inputNorm(t.throttle) : null;
    const brk = active ? inputNorm(t.brake) : null;
    const thrPct = thr === null ? 0 : Math.round(thr * 100);
    const brkPct = brk === null ? 0 : Math.round(brk * 100);
    setStyle(E.thrBar, 'width', `${thrPct}%`);
    setStyle(E.brkBar, 'width', `${brkPct}%`);
    setText(E.thrVal, thr === null ? '--%' : `${thrPct}%`);
    setText(E.brkVal, brk === null ? '--%' : `${brkPct}%`);

    const steer = active && isNum(t.steer) ? clamp(t.steer, -1, 1) : null;
    const smag = steer === null ? 0 : Math.abs(steer);
    setStyle(E.steerBar, 'width', `${(smag * 50).toFixed(1)}%`);
    setStyle(E.steerBar, 'left', steer === null ? '50%' : `${(steer < 0 ? 50 - smag * 50 : 50).toFixed(1)}%`);
    let steerText = '--';
    if (steer !== null) {
      if (smag < 0.01) steerText = '0%';
      else steerText = `${steer < 0 ? '左' : '右'} ${Math.round(smag * 100)}%`;
    }
    setText(E.steerVal, steerText);

    // ERS / fuel / DRS
    const ers = active && isNum(t.ers_pct) ? clamp(t.ers_pct, 0, 100) : null;
    setText(E.tErs, ers === null ? P : `${Math.round(ers)}%`);
    setText(E.tErsMode, active && t.ers_mode && t.ers_mode !== P ? String(t.ers_mode).slice(0, 10) : P);
    setStyle(E.ersBar, 'width', `${ers === null ? 0 : ers}%`);
    if (E.ersBar && E.ersBar.parentElement) setClass(E.ersBar.parentElement, 'is-low', ers !== null && ers < 20);

    const fuel = active && isNum(t.fuel_kg) ? Math.max(0, t.fuel_kg) : null;
    setText(E.tFuel, fuel === null ? P : `${fmtOne(fuel)} kg`);
    const raceMode = t.session_mode === 'race';
    const fuelSurplus = active && raceMode && isNum(t.fuel_surplus_laps) ? t.fuel_surplus_laps : null;
    const fuelRemaining = active && !raceMode && isNum(t.fuel_laps_remaining) ? t.fuel_laps_remaining : null;
    if (fuelSurplus !== null) {
      setText(E.tFuelLaps, fuelSurplus >= 0 ? `完赛富余 +${fmtOne(fuelSurplus)} 圈` : `完赛缺口 ${fmtOne(Math.abs(fuelSurplus))} 圈`);
      if (E.tFuelLaps) E.tFuelLaps.title = '正赛燃油口径：跑完全程后的富余/缺口圈数（正值=富余，负值=缺口），不是当前剩余可跑总圈数';
    } else if (fuelRemaining !== null) {
      setText(E.tFuelLaps, `剩余可跑 ${fmtOne(fuelRemaining)} 圈`);
      if (E.tFuelLaps) E.tFuelLaps.title = '排位/练习燃油口径：当前剩余燃油还能跑几圈';
    } else {
      setText(E.tFuelLaps, '-- 油量圈数');
      if (E.tFuelLaps) E.tFuelLaps.title = '';
    }

    const drs = active && typeof t.drs === 'boolean' ? t.drs : null;
    setText(E.tDrs, drs === null ? P : (drs ? 'OPEN' : '关闭'));
    setData(E.tDrs, 'open', drs === true ? 'true' : 'false');
    if (E.tDrs) E.tDrs.title = drs === null ? 'DRS 状态不可用' : (drs ? 'DRS 已开启' : 'DRS 关闭');

    // tyres
    const ti = active ? tyreInfo(t.tyre) : { comp: 'none', label: P };
    setText(E.tTyre, ti.label);
    setData(E.tTyre, 'comp', ti.comp);
    setData(E.tyreCar, 'comp', ti.comp);
    if (E.tTyre) E.tTyre.title = ti.comp === 'none' ? '轮胎配方未知' : `当前轮胎配方：${ti.label}`;
    const age = active && isNum(t.tyre_age) ? Math.max(0, t.tyre_age) : null;
    setText(E.tTyreAge, age === null ? P : `${Math.round(age)} 圈`);
    if (E.tTyreAge) E.tTyreAge.title = age === null ? '胎龄 --' : `轮胎已使用约 ${Math.round(age)} 圈`;

    const wear = active && isNum(t.tyre_wear_pct) ? clamp(t.tyre_wear_pct, 0, 100) : null;
    setText(E.tWear, wear === null ? P : `${Math.round(wear)}%`);
    setStyle(E.wearBar, 'width', `${wear === null ? 0 : wear}%`);
    const wearWrap = E.wearBar ? E.wearBar.parentElement : null;
    setClass(wearWrap, 'is-high', wear !== null && wear >= 70 && wear < 90);
    setClass(wearWrap, 'is-critical', wear !== null && wear >= 90);

    const tyreTemp = active && isNum(t.tyre_temp_c) ? t.tyre_temp_c : null;
    setText(E.tTyreTemp, fmtTemp(tyreTemp));
    const wheelTxt = tyreTemp === null ? P : `${Math.round(tyreTemp)}°`;
    setText(E.tyFl, wheelTxt);
    setText(E.tyFr, wheelTxt);
    setText(E.tyRl, wheelTxt);
    setText(E.tyRr, wheelTxt);

    // conditions
    setText(E.tWeather, active && t.weather && t.weather !== P ? String(t.weather).slice(0, 12) : P);
    setText(E.tTrackTemp, active ? fmtTemp(t.track_temp_c) : P);
    setText(E.tAirTemp, active ? fmtTemp(t.air_temp_c) : P);
    setText(E.tRain, active && isNum(t.rain_pct) ? `${Math.round(clamp(t.rain_pct, 0, 100))}%` : P);
    setText(E.tFlags, active && t.flags && t.flags !== P ? String(t.flags).slice(0, 16) : P);
    if (E.tFlags) E.tFlags.title = E.tFlags.textContent;

    const penParts = [];
    if (isNum(t.penalties_s) && t.penalties_s > 0) penParts.push(`罚时 +${Math.round(t.penalties_s * 10) / 10}s`);
    if (isNum(t.warnings) && t.warnings > 0) penParts.push(`警告 ${Math.trunc(t.warnings)}`);
    const penText = active ? (penParts.length ? penParts.join(' · ') : '无') : P;
    setText(E.tPenalty, penText);
    if (E.tPenalty) E.tPenalty.title = penText;
  }

  /* ══════════════════════════════ 8. 无线电 / 消息 / 建议 / 事件 ══════════════════════════════ */

  function computeRadioView() {
    const r = isObj(state.radio) ? state.radio : {};
    const micMode = normalizeMic(r.mode || (state.settings && state.settings.mic_mode));
    const eng = `${r.engine_state || ''} ${r.state || ''}`.toLowerCase();
    const recent = audio.ts > 0 && (performance.now() - audio.ts) < 1800;
    if (pttHeld || r.listening || /listen|record/.test(eng)) {
      return { mode: 'listening', listening: true, speaking: false, thinking: false, micMode, engine: eng };
    }
    if (r.speaking || /speak/.test(eng) || (recent && audio.speaking)) {
      return { mode: 'speaking', listening: false, speaking: true, thinking: false, micMode, engine: eng };
    }
    if (r.thinking || /think|transcrib|recogni|process/.test(eng)) {
      return { mode: 'thinking', listening: false, speaking: false, thinking: true, micMode, engine: eng };
    }
    if (/error|fail/.test(eng)) {
      return { mode: 'error', listening: false, speaking: false, thinking: false, micMode, engine: eng };
    }
    return { mode: 'idle', listening: false, speaking: false, thinking: false, micMode, engine: eng };
  }

  function setStatePill(node, labelNode, mode) {
    if (!node) return;
    setData(node, 'state', mode);
    setText(labelNode, RADIO_LABEL[mode] || RADIO_LABEL.idle);
  }

  function setPttVisual(active) {
    const on = !!active;
    [E.pttBtn, E.hudPtt].forEach((btn) => {
      if (!btn) return;
      setClass(btn, 'is-active', on);
      setAttr(btn, 'aria-label', on ? '正在聆听，松开后交给工程师' : '按住说话，松开交给工程师');
    });
    if (pttVisualState === on) return;
    pttVisualState = on;
    // 聆听态文案分两段写入（textContent 仍精确为「正在听… 松开交给工程师」），
    // 让 HUD 窄按钮能把「松开交给工程师」整体换到第二行，不在词中间断行。
    [E.pttLabel, E.hudPttLabel].forEach((label) => {
      if (!label) return;
      if (on) {
        const a = document.createElement('span');
        a.className = 'ptt-live-a';
        a.textContent = '正在听…';
        const b = document.createElement('span');
        b.className = 'ptt-live-b';
        b.textContent = '松开交给工程师';
        label.textContent = '';
        label.append(a, document.createTextNode(' '), b);
      } else {
        setText(label, '按住说话');
      }
    });
  }

  function renderRadioUI() {
    const r = isObj(state.radio) ? state.radio : {};
    const view = computeRadioView();
    radioView = view;

    setStatePill(E.radioState, E.radioStateLabel, view.mode);
    setStatePill(E.hudRadioState, E.hudRadioStateLabel, view.mode);
    setWaveMode(view.mode);

    const busy = view.mode === 'speaking' || view.mode === 'thinking';
    setHidden(E.cancelSpeechBtn, !busy);
    setHidden(E.hudStopBtn, !busy);

    const active = pttHeld || (view.mode === 'listening' && normalizeMic(r.mode || (state.settings && state.settings.mic_mode)) === 'push_to_talk');
    setPttVisual(active);

    const key = keyDisplay((r.ptt_key) || (state.settings && state.settings.ptt_key) || 'F9');
    setText(E.pttKeyHint, key);
    setText(E.hudPttKey, key);
    setText(E.lePttKey, key);
    if (!captureActive) setText(E.pttKeyCap, key);

    const micMode = normalizeMic(r.mode || (state.settings && state.settings.mic_mode));
    setText(E.micModeTag, MIC_MODE_LABEL[micMode]);
    if (E.micModeTag) E.micModeTag.title = `${MIC_MODE_LABEL[micMode]}（${key}）· 点击打开语音与收音设置`;
    if (E.styleTag) {
      const styleShort = (state.ai && state.ai.dialogue_style_label) || (state.settings && state.settings.dialogue_style_label) || '默认风格';
      setText(E.styleTag, styleShort);
      E.styleTag.title = `当前对话风格：${styleShort} · 点击打开对话风格选择页面`;
    }

    // contextual warnings
    let warning = '';
    if (hasState) {
      if (r.mic_error) warning = `麦克风暂不可用：${String(r.mic_error)} · 仍可输入文字提问`;
      else if (r.mic_available === false) warning = '未检测到可用麦克风 · 仍可输入文字提问，或在设置中检查输入设备与系统权限';
      if (!warning && micMode === 'always_on' && r.echo_guard === false) warning = '常开模式未启用回声保护 · 建议佩戴耳机，或改用按键说话以避免自听';
    }
    setHidden(E.radioWarning, !warning);
    if (warning) setText(E.radioWarningText, warning);

    // typing indicator
    const showTyping = hasState && view.mode === 'thinking' && (state.settings.show_thinking !== false);
    const wasHidden = E.typingIndicator ? E.typingIndicator.hidden : true;
    setHidden(E.typingIndicator, !showTyping);
    if (wasHidden && showTyping) typingJustShown = true;
  }

  /* ── 消息记录 ── */
  const msgNodes = new Map();
  const everSeenMsgKeys = new Set();
  let msgInitialized = false;
  let lastMsgCount = 0;
  let lastMsgKey = '';
  let lastMsgText = '';
  let unseenCount = 0;
  let stickNext = false;
  let stickTimer = 0;

  function messageKey(m, index) {
    if (m && m.id !== undefined && m.id !== null && String(m.id) !== '') return String(m.id);
    return `anon-${index}-${m && m.role ? m.role : 'x'}-${m && m.created_at !== undefined ? m.created_at : ''}`;
  }

  function createAvatar(role, kind) {
    const avatar = document.createElement('span');
    avatar.className = 'msg-avatar';
    avatar.setAttribute('aria-hidden', 'true');
    if (role === 'user') { avatar.classList.add('msg-avatar--driver'); avatar.appendChild(makeSvg('wheel')); }
    else if (kind === 'proactive') { avatar.classList.add('msg-avatar--strat'); avatar.appendChild(makeSvg('bolt')); }
    else if (kind === 'alert') { avatar.classList.add('msg-avatar--alert'); avatar.appendChild(makeSvg('alert')); }
    else { avatar.classList.add('msg-avatar--eng'); avatar.appendChild(makeSvg('headset')); }
    return avatar;
  }

  function spanEl(className, text) {
    const s = document.createElement('span');
    s.className = className;
    if (text !== undefined) s.textContent = text;
    return s;
  }

  function metaForMessage(m, role, kind) {
    const text = String(m.text === undefined || m.text === null ? '' : m.text);
    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    let timeEl = null;
    if (role === 'user') {
      meta.appendChild(spanEl('msg-name', '你 · 车手'));
      meta.appendChild(spanEl('msg-role', 'DRIVER'));
      const time = document.createElement('time');
      time.className = 'msg-time';
      meta.appendChild(time);
      timeEl = time;
      return { meta, timeEl, gearEl: null, latencyEl: null };
    }
    let nameText = 'GRIDMIND 工程师';
    let roleText = 'RACE ENGINEER';
    let badgeText = '';
    let badgeCls = '';
    if (kind === 'proactive') { nameText = '策略总监'; roleText = 'STRATEGY DIRECTOR'; badgeText = 'PROACTIVE · 主动策略'; badgeCls = 'msg-badge msg-badge--proactive'; }
    else if (kind === 'alert') { nameText = '赛事警报'; roleText = 'RACE CONTROL'; badgeText = 'ALERT · 紧急'; badgeCls = 'msg-badge msg-badge--alert'; }
    meta.appendChild(spanEl('msg-name', nameText));
    meta.appendChild(spanEl('msg-role', roleText));
    if (badgeText) meta.appendChild(spanEl(badgeCls, badgeText));
    const gearEl = spanEl('msg-gear');
    const time = document.createElement('time');
    time.className = 'msg-time';
    const latencyEl = spanEl('msg-latency');
    meta.appendChild(gearEl);
    meta.appendChild(time);
    meta.appendChild(latencyEl);
    timeEl = time;
    return { meta, timeEl, gearEl, latencyEl };
  }

  function buildMessageNode(m, role, kind) {
    const node = document.createElement('div');
    const text = String(m.text === undefined || m.text === null ? '' : m.text);
    if (role === 'system') {
      node.className = 'msg msg--system';
      const r1 = spanEl('sys-rule'); r1.setAttribute('aria-hidden', 'true');
      const r2 = spanEl('sys-rule'); r2.setAttribute('aria-hidden', 'true');
      const textEl = spanEl('sys-text', text);
      const timeEl = document.createElement('time');
      timeEl.className = 'sys-time';
      node.append(r1, textEl, timeEl, r2);
      node.__gm = { role, kind, textEl, timeEl, metaEl: null, gearEl: null, latencyEl: null, clipBtn: null, clipIds: [] };
      return node;
    }
    const isUser = role === 'user';
    node.className = `msg ${isUser ? 'msg--user' : 'msg--assistant'}`;
    if (!isUser) {
      if (kind === 'proactive') node.classList.add('msg--proactive');
      else if (kind === 'alert') node.classList.add('msg--alert');
      else if (kind === 'info') node.classList.add('msg--info');
    }
    node.dataset.role = role;
    node.dataset.kind = kind;
    const main = document.createElement('div');
    main.className = 'msg-main';
    const { meta, timeEl, gearEl, latencyEl } = metaForMessage(m, role, kind);
    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    const textEl = document.createElement('p');
    textEl.className = 'msg-text';
    textEl.textContent = text;
    bubble.appendChild(textEl);
    let clipBtn = null;
    if (!isUser) {
      clipBtn = document.createElement('button');
      clipBtn.type = 'button';
      clipBtn.className = 'gp-clip-replay';
      clipBtn.hidden = true;
      clipBtn.addEventListener('click', async () => {
        const ids = node.__gm && Array.isArray(node.__gm.clipIds) ? node.__gm.clipIds : [];
        if (!ids.length || clipBtn.disabled) return;
        clipBtn.disabled = true;
        try {
          const replayStyle = node.__gm && node.__gm.clipStyleId ? node.__gm.clipStyleId : '';
          const resp = await fetch('/api/gp-voice/replay', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ clip_ids: ids, style_id: replayStyle }),
          });
          const data = await resp.json();
          showToast(data.message || (data.ok ? '正在重播原声' : '原声播放失败'), data.ok ? 'success' : 'error');
        } catch (_err) {
          showToast('原声播放请求未送达本地服务', 'error');
        } finally {
          setTimeout(() => { clipBtn.disabled = false; }, 600);
        }
      });
      bubble.appendChild(clipBtn);
    }
    main.append(meta, bubble);
    const avatar = createAvatar(role, kind);
    if (isUser) node.append(main, avatar); else node.append(avatar, main);
    node.__gm = { role, kind, textEl, timeEl, metaEl: meta, gearEl, latencyEl, clipBtn, clipIds: [], clipStyleId: '', clipLabel: '' };
    syncClipReplayBtn(node.__gm, m, role);
    return node;
  }

  function syncClipReplayBtn(g, m, role) {
    if (!g || !g.clipBtn) return;
    const ids = (role === 'assistant' && m.meta && Array.isArray(m.meta.gp_clip_ids)) ? m.meta.gp_clip_ids.filter(Boolean) : [];
    g.clipIds = ids;
    g.clipStyleId = (m.meta && m.meta.dialogue_style) || '';
    g.clipLabel = (m.meta && m.meta.clip_engineer_label) || 'GP';
    setHidden(g.clipBtn, !ids.length || Boolean(m.pending));
    if (ids.length) setText(g.clipBtn, `↻ 重播 ${g.clipLabel} 原声（${ids.length} 段）`);
  }

  function syncMessageNode(node, m, role) {
    const g = node.__gm;
    const text = String(m.text === undefined || m.text === null ? '' : m.text);
    if (g.textEl.textContent !== text) g.textEl.textContent = text;
    syncClipReplayBtn(g, m, role);
    if (g.timeEl) {
      const clock = fmtClock(m.created_at);
      if (g.timeEl.textContent !== clock) g.timeEl.textContent = clock;
      const full = fmtFullDate(m.created_at);
      if (full) g.timeEl.title = full;
    }
    if (role === 'system' || role === 'user') return;
    const gl = gearLabelForMessage(m.gear);
    if (g.gearEl && g.gearEl.textContent !== gl) g.gearEl.textContent = gl;
    if (g.gearEl) g.gearEl.title = gl ? `生成档位：${gl}` : '';
    const ms = m.meta && isNum(m.meta.latency_ms) ? m.meta.latency_ms : null;
    const lat = fmtLatency(ms);
    if (g.latencyEl && g.latencyEl.textContent !== lat) g.latencyEl.textContent = lat;
    if (g.latencyEl) g.latencyEl.title = lat ? `模型首答 / 完成延迟 ${lat}` : '';
    if (g.metaEl) {
      const trig = m.meta && m.meta.trigger ? String(m.meta.trigger) : '';
      g.metaEl.title = trig ? `触发来源：${trig}` : '';
    }
  }

  function markNewNode(node) {
    if (reducedMotion) return;
    node.classList.add('is-new');
    node.addEventListener('animationend', () => node.classList.remove('is-new'), { once: true });
  }

  function isLogNearBottom() {
    if (!E.messageLog) return true;
    return (E.messageLog.scrollHeight - E.messageLog.scrollTop - E.messageLog.clientHeight) <= LOG_NEAR_PX;
  }

  function scrollLog(smooth) {
    if (!E.messageLog) return;
    const top = E.messageLog.scrollHeight;
    if (smooth && !reducedMotion && typeof E.messageLog.scrollTo === 'function') {
      E.messageLog.scrollTo({ top, behavior: 'smooth' });
    } else {
      E.messageLog.scrollTop = top;
    }
  }

  function updateJumpButton() {
    if (!E.jumpLatest) return;
    const list = Array.isArray(state.messages) ? state.messages : [];
    if (!list.length) { setHidden(E.jumpLatest, true); return; }
    setHidden(E.jumpLatest, false);
    setText(E.jumpLatest, unseenCount > 0 ? `↓ ${unseenCount} 条新消息` : '↓ 回到最新');
  }

  function armStick() {
    stickNext = true;
    clearTimeout(stickTimer);
    stickTimer = setTimeout(() => { stickNext = false; }, 6000);
  }

  function reconcileMessages() {
    const rawList = Array.isArray(state.messages) ? state.messages : [];
    const list = rawList.filter((m) => isObj(m));
    setText(E.sheetMsgCount, String(list.length));
    setHidden(E.logEmpty, list.length > 0);

    const near = isLogNearBottom();
    const prevCount = lastMsgCount;
    const prevKey = lastMsgKey;
    const prevText = lastMsgText;
    const typingShown = E.typingIndicator ? !E.typingIndicator.hidden : false;
    const typingBecame = typingJustShown && typingShown;
    typingJustShown = false;

    let gained = 0;
    let newLastKey = '';
    let newLastText = '';
    let cursor = E.msgList.firstChild;
    const seen = new Set();

    for (let i = 0; i < list.length; i += 1) {
      const m = list[i];
      const key = messageKey(m, i);
      seen.add(key);
      const role = m.role === 'user' ? 'user' : (m.role === 'system' ? 'system' : 'assistant');
      const rawKind = m.kind ? String(m.kind) : '';
      const kind = role === 'assistant' ? (['proactive', 'alert', 'info', 'reply'].includes(rawKind) ? rawKind : 'reply') : rawKind;
      let node = msgNodes.get(key);
      if (!node || node.__gm.role !== role || node.__gm.kind !== kind) {
        if (node) { node.remove(); msgNodes.delete(key); }
        node = buildMessageNode(m, role, kind);
        msgNodes.set(key, node);
        if (msgInitialized && !everSeenMsgKeys.has(key)) {
          markNewNode(node);
          gained += 1;
        }
        everSeenMsgKeys.add(key);
      } else {
        syncMessageNode(node, m, role);
      }
      // 维持原节点顺序：仅在需要时移动，避免重播入场动画
      if (cursor === node) {
        cursor = cursor.nextSibling;
      } else {
        E.msgList.insertBefore(node, cursor);
      }
      if (i === list.length - 1) {
        newLastKey = key;
        newLastText = String(m.text === undefined || m.text === null ? '' : m.text);
      }
    }
    // 清理已删除消息
    for (const [key, node] of Array.from(msgNodes.entries())) {
      if (!seen.has(key)) {
        msgNodes.delete(key);
        node.remove();
      }
    }
    if (E.sheetMsgCount && list.length) {
      const lastM = list[list.length - 1];
      E.sheetMsgCount.title = isNum(lastM && lastM.created_at) ? `最近一条：${fmtFullDate(lastM.created_at)}` : '';
    }

    const changed = prevCount !== list.length || prevKey !== newLastKey || prevText !== newLastText;
    lastMsgCount = list.length;
    lastMsgKey = newLastKey;
    lastMsgText = newLastText;

    if (!msgInitialized) {
      msgInitialized = true;
      if (list.length) { scrollLog(false); unseenCount = 0; setHidden(E.jumpLatest, true); }
    } else if (!list.length) {
      unseenCount = 0;
      setHidden(E.jumpLatest, true);
    } else if ((near || stickNext) && (changed || typingBecame)) {
      scrollLog(!reducedMotion && (typingBecame || changed));
      unseenCount = 0;
      stickNext = false;
      clearTimeout(stickTimer);
      setHidden(E.jumpLatest, true);
    } else if (!near) {
      if (gained > 0) unseenCount += gained;
      updateJumpButton();
    }
  }

  /* ── 策略建议 ── */
  let lastSugSig = null;

  function renderSuggestions() {
    const list = Array.isArray(state.suggestions) ? state.suggestions.filter((s) => isObj(s)) : [];
    setText(E.suggestionCount, String(list.length));
    setData(E.suggestionCount, 'zero', list.length ? 'false' : 'true');
    const sig = list.map((s) => [s.id || '', s.priority || '', s.title || '', s.detail || ''].join('\u0001')).join('\u0002');
    if (sig === lastSugSig) return;
    lastSugSig = sig;
    const frag = document.createDocumentFragment();
    if (!list.length) {
      const empty = document.createElement('div');
      empty.className = 'sug-empty';
      const dot = document.createElement('i'); dot.className = 'tdot'; dot.setAttribute('aria-hidden', 'true');
      const txt = document.createElement('span');
      txt.appendChild(document.createTextNode('暂无待决策建议 · '));
      const em = document.createElement('b');
      em.textContent = '遥测稳定后自动评估进站窗口、轮胎与天气';
      txt.appendChild(em);
      empty.append(dot, txt);
      frag.appendChild(empty);
    } else {
      list.forEach((s, index) => {
        const pri = ['high', 'medium', 'low'].includes(s.priority) ? s.priority : 'low';
        const titleText = s.title ? String(s.title) : '策略提示';
        const detailText = s.detail ? String(s.detail) : '';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'sug';
        btn.dataset.priority = pri;
        btn.dataset.sugIndex = String(index);
        btn.title = '点击将建议转为追问，可编辑后发送';
        const top = document.createElement('span'); top.className = 'sug-top';
        top.appendChild(spanEl('sug-pri', PRIORITY_LABEL[pri]));
        top.appendChild(spanEl('sug-idx', String(index + 1).padStart(2, '0')));
        const title = spanEl('sug-title', titleText);
        title.title = titleText;
        btn.append(top, title);
        if (detailText) {
          const detail = spanEl('sug-detail', detailText);
          detail.title = detailText;
          btn.appendChild(detail);
        }
        frag.appendChild(btn);
      });
    }
    E.suggestionTrack.textContent = '';
    E.suggestionTrack.appendChild(frag);
  }

  /* ── 赛会事件流 ── */
  let lastEventsSig = null;
  let eventsRendered = false;
  const knownEventKeys = new Set();

  function renderEvents() {
    const raw = Array.isArray(state.events) ? state.events.filter((e) => isObj(e)) : [];
    const sorted = raw.map((e, i) => ({ e, i })).sort((a, b) => {
      const ta = isNum(a.e.t) ? a.e.t : 0;
      const tb = isNum(b.e.t) ? b.e.t : 0;
      return tb - ta || a.i - b.i;
    }).map((x) => x.e);
    setText(E.eventCount, String(sorted.length));
    const sig = sorted.map((e) => [isNum(e.t) ? e.t : '', e.code || '', e.label || '', e.tone || ''].join('\u0001')).join('\u0002');
    if (sig === lastEventsSig) return;
    lastEventsSig = sig;
    const first = !eventsRendered;
    eventsRendered = true;
    E.eventList.textContent = '';
    if (!sorted.length) {
      setHidden(E.eventList, true);
      setHidden(E.eventEmpty, false);
      return;
    }
    setHidden(E.eventList, false);
    setHidden(E.eventEmpty, true);
    const frag = document.createDocumentFragment();
    sorted.slice(0, 80).forEach((e) => {
      const tone = ['info', 'warn', 'danger'].includes(e.tone) ? e.tone : 'info';
      const key = `${isNum(e.t) ? e.t : ''}|${e.code || ''}|${e.label || ''}|${tone}`;
      const li = document.createElement('li');
      li.className = 'event-item';
      if (!first && !knownEventKeys.has(key)) markNewNode(li);
      knownEventKeys.add(key);
      const time = spanEl('event-time', isNum(e.t) ? fmtClockSec(e.t) : '--:--:--');
      time.title = fmtFullDate(e.t);
      const codeText = e.code ? String(e.code).slice(0, 10) : 'EVT';
      const code = spanEl('event-code', codeText);
      code.dataset.tone = tone;
      code.title = codeText;
      const labelText = e.label ? String(e.label) : (e.code ? String(e.code) : '赛会事件');
      const label = spanEl('event-label', labelText);
      label.title = labelText;
      li.append(time, code, label);
      frag.appendChild(li);
    });
    E.eventList.appendChild(frag);
    if (knownEventKeys.size > 320) {
      const keep = Array.from(knownEventKeys).slice(-180);
      knownEventKeys.clear();
      keep.forEach((k) => knownEventKeys.add(k));
    }
  }

  /* ══════════════════════════════ 9. HUD 模式 ══════════════════════════════ */

  let lastHudSig = '';
  const hudKnownKeys = new Set();
  let hudInit = false;

  function renderOverlay() {
    const on = currentOverlay();
    const wasOn = document.body.classList.contains('hud');
    if (wasOn !== on) {
      document.body.classList.toggle('hud', on);
      document.body.classList.toggle('compact', on);
      lastHudSig = '';
    }
    setHidden(E.hudDeck, !on);
    setText(E.hudBtnLabel, on ? '退出 HUD' : 'HUD 模式');
    setText(E.aboutOverlay, on ? '已开启 · 紧凑 HUD' : '关闭');
    setText(E.aboutHudBtn, on ? '关闭 HUD 模式' : '开启 HUD 模式');
  }

  function renderHud() {
    const on = currentOverlay();
    const link = linkInfo();
    applyChip(E.hudLinkChip, { state: link.state });
    setText(E.hudLinkText, link.label === '在线' ? '链路在线' : (link.state === 'bad' ? '链路离线' : '链路重连中'));
    const udp = udpInfo();
    applyChip(E.hudUdpChip, { state: udp.state });
    setText(E.hudUdpText, udp.label === '遥测在线' ? '遥测在线' : udp.label);

    const { t, active } = telemetryView();
    setText(E.hudSpeed, active ? fmtInt(isNum(t.speed_kph) ? Math.max(0, t.speed_kph) : 0) : P);
    setText(E.hudGear, active ? gearValueText(t.gear) : P);
    const lap = active && isNum(t.lap) && t.lap > 0 ? Math.trunc(t.lap) : null;
    const total = isNum(t.total_laps) && t.total_laps > 0 ? Math.trunc(t.total_laps) : null;
    setText(E.hudLap, lap !== null ? `${pad2(lap)}/${total !== null ? pad2(total) : '--'}` : '--/--');
    const pos = active && isNum(t.position) && t.position > 0 ? Math.trunc(t.position) : null;
    setText(E.hudPos, pos !== null ? `P${pos}` : 'P--');
    setText(E.hudTyre, active ? tyreInfo(t.tyre).label : P);
    setText(E.hudFlags, active && t.flags && t.flags !== P ? String(t.flags).slice(0, 10) : P);
    const c = isObj(state.connection) ? state.connection : {};
    setText(E.hudSession, c.session_type && String(c.session_type).trim() ? String(c.session_type).trim() : '等待遥测');
    if (on) renderHudTranscript();
  }

  function renderHudTranscript() {
    if (!currentOverlay()) return;
    const list = (Array.isArray(state.messages) ? state.messages : []).filter((m) => isObj(m));
    const show = list.slice(-8);
    const sig = show.map((m) => `${m.id || ''}\u0001${m.role || ''}\u0001${m.kind || ''}\u0001${m.text || ''}`).join('\u0002');
    if (sig === lastHudSig) return;
    lastHudSig = sig;
    const box = E.hudTranscript;
    const near = (box.scrollHeight - box.scrollTop - box.clientHeight) <= 48 || !hudInit;
    const frag = document.createDocumentFragment();
    if (!show.length) {
      const empty = document.createElement('div');
      empty.className = 'hud-empty';
      empty.textContent = '工程师待命 · 按住右侧按钮说话，或展开主控台输入问题';
      frag.appendChild(empty);
    } else {
      show.forEach((m, index) => {
        const role = m.role === 'user' ? 'user' : (m.role === 'system' ? 'system' : 'assistant');
        const kind = role === 'assistant' && m.kind ? String(m.kind) : 'reply';
        const line = document.createElement('div');
        line.className = `hud-line hud-line--${role === 'assistant' ? (kind === 'proactive' ? 'proactive' : 'assistant') : role}`;
        if (index < show.length - 3) line.classList.add('is-old');
        const key = m.id !== undefined && m.id !== null ? String(m.id) : `${role}-${index}`;
        if (hudInit && !hudKnownKeys.has(key) && !reducedMotion) line.classList.add('is-new');
        hudKnownKeys.add(key);
        const tag = document.createElement('span');
        tag.className = 'hud-line-tag';
        if (role === 'user') tag.textContent = '车手';
        else if (role === 'system') tag.textContent = '提示';
        else if (kind === 'proactive') tag.textContent = '策略';
        else if (kind === 'alert') tag.textContent = '警报';
        else tag.textContent = '工程师';
        const text = document.createElement('span');
        text.className = 'hud-line-text';
        text.textContent = String(m.text === undefined || m.text === null ? '' : m.text);
        line.append(tag, text);
        frag.appendChild(line);
      });
    }
    box.textContent = '';
    box.appendChild(frag);
    hudInit = true;
    if (hudKnownKeys.size > 200) {
      const keep = Array.from(hudKnownKeys).slice(-80);
      hudKnownKeys.clear();
      keep.forEach((k) => hudKnownKeys.add(k));
    }
    if (near) box.scrollTop = box.scrollHeight;
  }

  async function toggleOverlay(next) {
    if (overlayBusy) return;
    const want = typeof next === 'boolean' ? next : !currentOverlay();
    if (want === currentOverlay() && overlayPending === null) {
      // 已经处于期望状态
      renderOverlay();
      return;
    }
    overlayBusy = true;
    overlayPending = want;
    overlayPendingUntil = Date.now() + 4500;
    renderOverlay();
    renderHud();
    lastHudSig = '';
    if (want) renderHudTranscript();
    renderSettingsState();
    const res = await sendAction('set_overlay', { enabled: want }, { timeout: 8000 });
    overlayBusy = false;
    if (res && res.ok) {
      if (state.app && !!state.app.overlay === want) overlayPending = null;
      renderOverlay();
      renderHud();
      showToast(res.message || (want ? '已切换到 HUD 紧凑模式 · 按 Esc 或“展开主控台”返回' : '已展开完整赛控台'), 'success', 2800);
      setTimeout(() => { if (!quitting) fetchState(); }, 260);
      scheduleRender();
    } else {
      overlayPending = null;
      renderOverlay();
      renderHud();
      scheduleRender();
      showToast(resultMessage(res, 'HUD 模式切换失败'), 'error');
    }
  }

  /* ══════════════════════════════ 10. 交互动作 ══════════════════════════════ */

  async function setGear(next) {
    const target = normalizeGear(next);
    const before = activeGear();
    if (target === before && gearPending === null) return;
    const seq = ++gearSeq;
    gearPending = target;
    gearPendingUntil = Date.now() + 3200;
    scheduleRender();
    // 立即更新档位文本（不等下一帧）
    renderTopbar();
    const res = await sendAction('set_gear', { gear: target }, { timeout: 8000 });
    if (seq !== gearSeq) return;
    if (res && res.ok) {
      gearPending = null;
      if (normalizeGear(state.ai && state.ai.gear) !== target) {
        state = normalizeState({ ...state, ai: { ...(state.ai || {}), gear: target, gear_label: gearLabel(target) } });
      }
      scheduleRender();
      showToast(res.message || `回答档位已切换为「${gearLabel(target)}」`, 'success', 2200);
      if (wsStatus !== 'open') fetchState();
    } else {
      gearPending = null;
      renderTopbar();
      scheduleRender();
      showToast(resultMessage(res, '档位切换失败'), 'error');
    }
  }

  function cycleGear() {
    const cur = activeGear();
    const idx = GEAR_ORDER.indexOf(cur);
    setGear(GEAR_ORDER[(idx + 1) % GEAR_ORDER.length]);
  }

  /* ── PTT（指针按住说话；不接管键盘） ── */
  let pttDownPromise = null;

  function bindPtt(btn) {
    if (!btn) return;
    btn.addEventListener('pointerdown', (ev) => {
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      ev.preventDefault();
      if (pttHeld) return;
      startPtt('pointer', btn, ev.pointerId);
    });
    btn.addEventListener('pointerup', () => { if (pttHeld && pttSource === 'pointer') endPtt('pointerup'); });
    btn.addEventListener('pointercancel', () => { if (pttHeld && pttSource === 'pointer') endPtt('pointercancel'); });
    btn.addEventListener('pointerleave', () => { if (pttHeld && pttSource === 'pointer') endPtt('pointerleave'); });
    btn.addEventListener('lostpointercapture', () => { if (pttHeld && pttSource === 'pointer') endPtt('lostpointercapture'); });
    btn.addEventListener('contextmenu', (ev) => ev.preventDefault());
    btn.addEventListener('dragstart', (ev) => ev.preventDefault());
    // 说明：不绑定 click / keydown(Space/F9/Enter)。键盘 PTT 由后端全局捕获并回传 state.radio.listening。
  }

  function startPtt(source, btn, pointerId) {
    if (pttHeld) return;
    pttHeld = true;
    pttSource = source || 'pointer';
    audioCtxSuppressed = false;
    try { if (btn && pointerId !== undefined && btn.setPointerCapture) btn.setPointerCapture(pointerId); } catch (_err) { /* ignore */ }
    renderRadioUI();
    const p = sendAction('ptt_down', {}, { timeout: 8000 }).then((res) => {
      if (!res || !res.ok) {
        const msg = resultMessage(res, '麦克风启动失败，请检查输入设备');
        if (pttHeld) {
          pttHeld = false;
          pttSource = '';
          renderRadioUI();
        }
        showToast(msg, 'error');
      }
      return res;
    });
    pttDownPromise = p;
  }

  function endPtt(reason) {
    if (!pttHeld) return;
    pttHeld = false;
    pttSource = '';
    renderRadioUI();
    const wait = pttDownPromise ? Promise.resolve(pttDownPromise).catch(() => null) : Promise.resolve();
    wait.then(() => {
      if (quitting) return;
      return sendAction('ptt_up', {}, { timeout: 20000 });
    }).then((res) => {
      if (res && !res.ok) showToast(resultMessage(res, '语音提交失败，请重试'), 'error');
      if (wsStatus !== 'open' && res && res.ok) setTimeout(fetchState, 350);
    }).catch(() => {});
  }

  /* ── 文字提问 ── */
  let chatSending = false;
  let chatFlushing = false;
  const chatQueue = [];
  let composing = false;

  function autoResizeInput() {
    const ta = E.chatInput;
    if (!ta) return;
    ta.style.height = 'auto';
    const sh = ta.scrollHeight;
    const h = clamp(sh, 23, 92);
    ta.style.height = `${h}px`;
    setClass(E.chatForm, 'is-multiline', sh > 42);
  }

  function restoreChatText(text) {
    if (!E.chatInput) return;
    const cur = E.chatInput.value || '';
    E.chatInput.value = cur.trim() ? `${text}\n${cur}` : text;
    autoResizeInput();
  }

  function submitChat() {
    if (!E.chatInput || composing) return;
    const text = String(E.chatInput.value || '').trim();
    if (!text) { E.chatInput.focus(); return; }
    // Clear input immediately at enqueue time: text typed while a previous request
    // is awaiting the model is never wiped by a late completion.
    E.chatInput.value = '';
    autoResizeInput();
    armStick();
    chatQueue.push({ text });
    void flushChatQueue();
    E.chatInput.focus();
  }

  async function flushChatQueue() {
    if (chatFlushing) return;
    chatFlushing = true;
    try {
      while (chatQueue.length && !quitting) {
        const item = chatQueue[0];
        chatSending = true;
        try {
          const res = await api('/api/chat', { text: item.text }, { timeout: 20000 });
          chatQueue.shift();
          if (res && res.ok) {
            if (wsStatus !== 'open') fetchState();
          } else {
            restoreChatText(item.text);
            stickNext = false;
            clearTimeout(stickTimer);
            showToast(resultMessage(res, '问题发送失败，内容已退回输入框'), 'error');
            break;
          }
        } catch (_err) {
          chatQueue.shift();
          restoreChatText(item.text);
          stickNext = false;
          clearTimeout(stickTimer);
          showToast('问题发送请求异常，内容已退回输入框', 'error');
          break;
        }
      }
    } finally {
      chatSending = false;
      chatFlushing = false;
      if (wsStatus !== 'open' && chatQueue.length === 0) setTimeout(fetchState, 200);
      if (chatQueue.length && !quitting) void flushChatQueue();
    }
  }

  /* ── 停止播报 ── */
  let cancelBusy = false;
  async function cancelSpeech() {
    if (cancelBusy) return;
    cancelBusy = true;
    const res = await sendAction('cancel_speech', {}, { timeout: 9000 });
    cancelBusy = false;
    if (res && res.ok) {
      showToast(res.message || '已停止当前播报', 'info', 2200);
      if (wsStatus !== 'open') setTimeout(fetchState, 200);
    } else {
      showToast(resultMessage(res, '停止播报失败'), 'error');
    }
  }

  /* ══════════════════════════════ 11. 设置表单 ══════════════════════════════ */

  const fieldEls = new Map();
  const dirty = new Set();
  let settingsOpen = false;
  let savingSettings = false;
  let activeTab = 'ai';
  let selectedMicMode = 'push_to_talk';
  let captureActive = false;
  let lastFocusBeforeModal = null;

  function refreshFieldEls() {
    fieldEls.clear();
    E.settingsForm.querySelectorAll('[data-field]').forEach((el) => {
      const name = el.dataset.field;
      if (!fieldEls.has(name)) fieldEls.set(name, []);
      fieldEls.get(name).push(el);
    });
  }

  function getFieldEl(name) {
    const arr = fieldEls.get(name);
    return arr && arr[0] ? arr[0] : null;
  }

  /* ── 远端键盘快捷键显示与捕获 ── */
  function keyDisplay(raw) {
    const k = String(raw === undefined || raw === null ? 'F9' : raw).trim() || 'F9';
    const map = {
      Space: 'Space', Ctrl: 'Ctrl', Alt: 'Alt', Shift: 'Shift', Enter: 'Enter', Tab: 'Tab',
      Esc: 'Esc', Escape: 'Esc', Backspace: 'Backspace', Delete: 'Del', Insert: 'Ins',
      Home: 'Home', End: 'End', PageUp: 'PgUp', PageDown: 'PgDn', Page_Up: 'PgUp', Page_Down: 'PgDn',
      Up: '↑', Down: '↓', Left: '←', Right: '→', ArrowUp: '↑', ArrowDown: '↓', ArrowLeft: '←', ArrowRight: '→',
      PrintScreen: 'PrtSc', Print_Screen: 'PrtSc', ScrollLock: 'ScrLk', Pause: 'Pause', CapsLock: 'Caps',
      NumLock: 'Num', Meta: 'Meta', ContextMenu: 'Menu',
    };
    if (map[k]) return map[k];
    if (/^f([1-9]|1[0-9]|2[0-4])$/i.test(k)) return k.toUpperCase();
    if (k.length === 1 && /[a-z]/i.test(k)) return k.toUpperCase();
    return k.length > 10 ? k.slice(0, 10) : k;
  }

  function keyFromEvent(ev) {
    const code = String(ev.code || '');
    const key = String(ev.key || '');
    if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
    if (/^Digit[0-9]$/.test(code)) return code.slice(5);
    if (/^F([1-9]|1[0-9]|2[0-4])$/.test(key)) return key.toUpperCase();
    if (/^Numpad[0-9]$/.test(code)) return key;
    const arrows = { ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right' };
    if (arrows[key]) return arrows[key];
    const named = {
      ' ': 'Space', Spacebar: 'Space', Control: 'Ctrl', Escape: 'Esc', OS: 'Meta',
      PrintScreen: 'Print_Screen', ScrollLock: 'Scroll_Lock', PageUp: 'Page_Up', PageDown: 'Page_Down',
      ContextMenu: 'Menu', Delete: 'Delete', Insert: 'Insert', Home: 'Home', End: 'End',
      Enter: 'Enter', Tab: 'Tab', Backspace: 'Backspace', Pause: 'Pause', CapsLock: 'CapsLock',
      NumLock: 'NumLock', Alt: 'Alt', Shift: 'Shift', Meta: 'Meta',
    };
    if (named[key]) return named[key];
    if (key.length === 1) return /[a-z]/i.test(key) ? key.toLowerCase() : key;
    if (/^[A-Za-z][A-Za-z0-9_]{1,23}$/.test(key)) return key;
    return '';
  }

  function startCapture() {
    if (captureActive || !settingsOpen) return;
    captureActive = true;
    setClass(E.pttCaptureBtn, 'is-capturing', true);
    setText(E.pttKeyCap, '…');
    setText(E.pttCaptureHint, '请按下新按键…（Esc 取消）');
    document.addEventListener('keydown', onCaptureKey, true);
  }

  function stopCapture() {
    if (!captureActive) return;
    captureActive = false;
    document.removeEventListener('keydown', onCaptureKey, true);
    setClass(E.pttCaptureBtn, 'is-capturing', false);
    const key = keyDisplay((state.radio && state.radio.ptt_key) || (state.settings && state.settings.ptt_key) || 'F9');
    setText(E.pttKeyCap, key);
    setText(E.pttCaptureHint, '点击后按下新按键 · 立即保存');
  }

  function onCaptureKey(ev) {
    if (!captureActive) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    if (ev.repeat) return;
    if (ev.key === 'Escape' || ev.key === 'Esc') { stopCapture(); return; }
    if (['Shift', 'Control', 'Alt', 'AltGraph', 'Meta', 'OS', 'CapsLock', 'NumLock', 'ScrollLock', 'Dead', 'Process', 'Unidentified', 'Fn', 'FnLock'].includes(ev.key)) {
      setText(E.pttCaptureHint, '继续按下一个非修饰键…（Esc 取消）');
      return;
    }
    const key = keyFromEvent(ev);
    if (!key) return;
    stopCapture();
    savePttKey(key);
  }

  async function savePttKey(key) {
    const shown = keyDisplay(key);
    setText(E.pttKeyCap, shown);
    setText(E.pttCaptureHint, '正在保存快捷键…');
    const res = await api('/api/settings', { ptt_key: key }, { timeout: 8000 });
    if (res && res.ok) {
      const savedSettings = isObj(res.settings) ? res.settings : null;
      const applied = savedSettings && savedSettings.ptt_key ? savedSettings.ptt_key : key;
      const nextSettings = { ...(state.settings || {}), ...(savedSettings || {}), ptt_key: applied };
      state = normalizeState({
        ...state,
        settings: nextSettings,
        radio: { ...(state.radio || {}), ptt_key: applied, mode: savedSettings && savedSettings.mic_mode ? savedSettings.mic_mode : (state.radio && state.radio.mode) },
      });
      dirty.delete('ptt_key');
      syncSettingsForm(false);
      updateDirtyUI();
      scheduleRender();
      showToast(res.message || `PTT 快捷键已保存：${keyDisplay(applied)}`, 'success', 3000);
      setTimeout(() => { if (!quitting) fetchState(); }, 200);
    } else {
      syncSettingsForm(false);
      setText(E.pttKeyCap, keyDisplay((state.radio && state.radio.ptt_key) || 'F9'));
      showToast(resultMessage(res, '快捷键保存失败'), 'error');
    }
    setText(E.pttCaptureHint, '点击后按下新按键 · 立即保存');
  }

  /* ── 表单同步 / 脏字段 ── */
  function syncRange(el) {
    if (!el || el.type !== 'range') return;
    const min = Number(el.min);
    const max = Number(el.max);
    const val = Number(el.value);
    const pct = isNum(min) && isNum(max) && max > min ? clamp((val - min) / (max - min), 0, 1) * 100 : 0;
    el.style.setProperty('--pct', `${pct.toFixed(2)}%`);
    const out = E[`${el.dataset.field}_out`];
    if (out) out.textContent = fmtRangeValue(el.dataset.format, val);
  }

  function initRanges() {
    E.settingsForm.querySelectorAll('input[type="range"][data-field]').forEach((el) => syncRange(el));
  }

  function renderMicSeg(mode) {
    selectedMicMode = normalizeMic(mode);
    if (E.micSeg) {
      E.micSeg.querySelectorAll('[data-micmode]').forEach((btn) => {
        const on = btn.dataset.micmode === selectedMicMode;
        setClass(btn, 'is-active', on);
        setAttr(btn, 'aria-pressed', on ? 'true' : 'false');
      });
    }
    setText(E.micModeHint, selectedMicMode === 'always_on'
      ? '常开模式下，本地 VAD 自动检测你何时开始说话并打断当前播报；建议佩戴耳机以减少回声自触发，也可随时按住说话按钮强制发言。'
      : '按键说话下，只有按住绑定键时才会采集并识别；绑定键由后端全局捕获，无需让窗口保持焦点。');
  }

  function updateCloudUI() {
    const cb = getFieldEl('cloud_asr_enabled');
    const enabled = !!(cb && cb.checked);
    setHidden(E.cloudWarning, !enabled);
    setClass(E.cloudFields, 'is-dim', !enabled);
  }

  function updatePromptMeta() {
    const ta = E.f_system_prompt;
    if (!ta) return;
    const raw = ta.value || '';
    const stored = String((state.settings && state.settings.system_prompt) || '');
    const def = String(state.default_prompt || '');
    let label = '自定义提示词';
    let mode = 'custom';
    if (raw !== stored) {
      label = def && raw.trim() === def.trim() ? '默认提示词 · 待保存' : '已修改 · 待保存';
      mode = 'modified';
    } else if (def && stored === def) {
      label = '默认提示词';
      mode = 'default';
    }
    setText(E.promptCount, String(raw.length));
    setText(E.promptStateTag, label);
    setData(E.promptStateTag, 'state', mode);
  }

  function updateKeyFields() {
    const s = isObj(state.settings) ? state.settings : {};
    const pairs = [
      ['llm_api_key', E.f_llm_api_key, E.llmKeyState, 'API Key'],
      ['cloud_asr_api_key', E.f_cloud_asr_api_key, E.cloudKeyState, '云端识别 Key'],
    ];
    pairs.forEach(([name, input, badge, label]) => {
      if (!input || !badge) return;
      const mask = typeof s[name] === 'string' ? s[name].trim() : '';
      if (mask) {
        input.placeholder = `已配置（${mask}）· 留空则不改`;
        badge.textContent = '已配置';
        badge.dataset.state = 'set';
        input.title = `${label} 已保存在本机；出于安全不回显明文，输入新值可覆盖`;
      } else {
        input.placeholder = name === 'llm_api_key' ? '未配置 · 输入 API Key' : '未配置 · 输入云端识别 Key';
        badge.textContent = '未配置';
        badge.dataset.state = 'empty';
        input.title = `${label} 尚未配置`;
      }
    });
  }

  function syncDevices() {
    const s = isObj(state.settings) ? state.settings : {};
    const defs = [
      ['input_device', E.inputDeviceSelect, s.input_devices, '系统默认输入设备'],
      ['output_device', E.outputDeviceSelect, s.output_devices, '系统默认输出设备'],
    ];
    defs.forEach(([field, sel, list, defaultText]) => {
      if (!sel) return;
      const arr = Array.isArray(list) ? list.filter((d) => isObj(d)) : [];
      const base = s[field] === null || s[field] === undefined ? '' : String(s[field]);
      const want = dirty.has(field) ? sel.value : base;
      const sig = JSON.stringify(arr.map((d) => [d.index, d.name, !!d.default])) + '|' + want;
      if (sel.__sig === sig) return;
      sel.__sig = sig;
      const frag = document.createDocumentFragment();
      const opt0 = document.createElement('option');
      opt0.value = '';
      opt0.textContent = defaultText;
      frag.appendChild(opt0);
      const seen = new Set(['']);
      arr.forEach((d, i) => {
        const val = d.index !== undefined && d.index !== null ? String(d.index) : String(i);
        if (seen.has(val)) return;
        seen.add(val);
        const opt = document.createElement('option');
        opt.value = val;
        const name = d.name ? String(d.name) : `音频设备 ${val}`;
        opt.textContent = d.default ? `${name}（默认）` : name;
        frag.appendChild(opt);
        seen.add(val);
      });
      if (want !== '' && !seen.has(want)) {
        const opt = document.createElement('option');
        opt.value = want;
        opt.textContent = `设备 ${want}（当前不可用）`;
        frag.appendChild(opt);
      }
      sel.textContent = '';
      sel.appendChild(frag);
      sel.value = want;
    });
  }

  function syncSettingsForm(force) {
    const s = isObj(state.settings) ? state.settings : {};
    fieldEls.forEach((els, name) => {
      const el = els[0];
      if (!el) return;
      if (name === 'llm_api_key' || name === 'cloud_asr_api_key') {
        if (force) el.value = '';
        return;
      }
      if (name === 'input_device' || name === 'output_device') return; // syncDevices 处理
      if (!force && dirty.has(name)) return;
      if (name === 'gear') {
        const val = normalizeGear((state.ai && state.ai.gear) || s.gear);
        els.forEach((r) => { r.checked = r.value === val; });
        return;
      }
      if (el.type === 'checkbox') {
        const on = !!s[name];
        if (el.checked !== on) el.checked = on;
        return;
      }
      if (el.type === 'range' || el.type === 'number') {
        const raw = s[name];
        if (raw !== undefined && raw !== null && raw !== '') {
          const str = String(raw);
          if (force || el.value !== str) el.value = str;
        } else if (force) {
          el.value = '';
        }
        if (el.type === 'range') syncRange(el);
        return;
      }
      let v = s[name];
      if (v === undefined || v === null) v = '';
      v = String(v);
      if (force || el.value !== v) el.value = v;
    });
    syncDevices();
    if (force || !dirty.has('mic_mode')) renderMicSeg(s.mic_mode || (state.radio && state.radio.mode) || 'push_to_talk');
    updateKeyFields();
    updateCloudUI();
    updatePromptMeta();
    if (force) {
      E.settingsForm.querySelectorAll('.field.has-error').forEach((f) => f.classList.remove('has-error'));
    }
  }

  function isDirtyNow(name) {
    const s = isObj(state.settings) ? state.settings : {};
    if (name === 'llm_api_key' || name === 'cloud_asr_api_key') {
      const el = getFieldEl(name);
      return !!(el && el.value.trim() !== '');
    }
    if (name === 'gear') {
      const r = E.settingsForm.querySelector('input[name="gear"]:checked');
      return (r ? r.value : '') !== normalizeGear((state.ai && state.ai.gear) || s.gear);
    }
    if (name === 'mic_mode') {
      return selectedMicMode !== normalizeMic(s.mic_mode || (state.radio && state.radio.mode));
    }
    const el = getFieldEl(name);
    if (!el) return false;
    if (el.type === 'checkbox') return el.checked !== !!s[name];
    if (el.type === 'radio') return el.checked && el.value !== String(s[name] === undefined || s[name] === null ? '' : s[name]);
    const kindNum = el.type === 'range' || el.type === 'number' || el.dataset.kind === 'int' || el.dataset.kind === 'float';
    if (kindNum) {
      const base = s[name];
      if (el.value === '') return !(base === undefined || base === null || base === '');
      if (base === undefined || base === null || base === '') return true;
      return Number(el.value) !== Number(base);
    }
    let base = s[name];
    if (base === undefined || base === null) base = '';
    return String(el.value) !== String(base);
  }

  function evaluateDirty(name) {
    if (!name) return;
    if (isDirtyNow(name)) dirty.add(name); else dirty.delete(name);
  }

  function updateDirtyUI() {
    if (savingSettings) {
      setData(E.saveState, 'dirty', 'saving');
      setText(E.saveStateText, '正在保存…');
      return;
    }
    const n = dirty.size;
    setData(E.saveState, 'dirty', n ? 'true' : 'false');
    setText(E.saveStateText, n ? `${n} 项未保存更改` : '所有更改已保存');
    setData(E.footNote, 'dirty', n ? 'true' : 'false');
    setText(E.footNote, n ? '有未保存的更改 · 点击“保存设置”写入本机配置' : '更改仅写入本机配置 · 保存后立即生效');
  }

  function clearDraft() {
    dirty.clear();
    fieldEls.forEach((els, name) => {
      if (name === 'llm_api_key' || name === 'cloud_asr_api_key') { if (els[0]) els[0].value = ''; }
    });
  }

  function resetDraftFromState() {
    stopCapture();
    clearDraft();
    syncSettingsForm(true);
    updateDirtyUI();
  }

  function onFormInput(ev) {
    const el = ev.target;
    if (!(el instanceof Element) || !el.dataset || !el.dataset.field) return;
    const name = el.dataset.field;
    if (el.type === 'range') syncRange(el);
    evaluateDirty(name);
    if (name === 'system_prompt') updatePromptMeta();
    if (name === 'cloud_asr_enabled') updateCloudUI();
    if (el.type === 'checkbox' || el.type === 'radio' || el.tagName === 'SELECT') {
      // 选中状态切换后补充刷新一次界面状态
      if (name === 'gear') renderTopbar();
    }
    const field = el.closest('.field');
    if (field) field.classList.toggle('has-error', typeof el.checkValidity === 'function' && !el.checkValidity() && el.value !== '' && el.type !== 'checkbox' && el.type !== 'radio');
    updateDirtyUI();
  }

  function fieldTitleFor(el) {
    const field = el.closest('.field');
    if (field) {
      const label = field.querySelector('.field-label span');
      if (label && label.textContent.trim()) return label.textContent.trim();
    }
    return el.name || '输入项';
  }

  function validateDirtyFields() {
    for (const name of dirty) {
      if (name === 'llm_api_key' || name === 'cloud_asr_api_key' || name === 'mic_mode' || name === 'gear') continue;
      const el = getFieldEl(name);
      if (!el || typeof el.checkValidity !== 'function') continue;
      if (!el.checkValidity()) {
        const panel = el.closest('.tab-panel');
        if (panel && panel.dataset.panel) activateTab(panel.dataset.panel);
        const field = el.closest('.field');
        if (field) field.classList.add('has-error');
        try { el.focus({ preventScroll: false }); } catch (_err) { /* ignore */ }
        try { el.reportValidity(); } catch (_err) { /* ignore */ }
        showToast(`请检查「${fieldTitleFor(el)}」：${el.validationMessage || '输入不符合要求'}`, 'error');
        return false;
      }
    }
    return true;
  }

  function collectUpdates() {
    const updates = {};
    for (const name of dirty) {
      if (name === 'llm_api_key' || name === 'cloud_asr_api_key') {
        const el = getFieldEl(name);
        const v = el ? el.value.trim() : '';
        if (v) updates[name] = v;
        continue;
      }
      if (name === 'mic_mode') { updates.mic_mode = selectedMicMode; continue; }
      if (name === 'gear') {
        const r = E.settingsForm.querySelector('input[name="gear"]:checked');
        if (r) updates.gear = r.value;
        continue;
      }
      const el = getFieldEl(name);
      if (!el) continue;
      if (el.type === 'checkbox') { updates[name] = el.checked; continue; }
      if (el.dataset.kind === 'int') {
        const n = parseInt(el.value, 10);
        updates[name] = Number.isFinite(n) ? n : el.value;
        continue;
      }
      if (el.dataset.kind === 'float') {
        const n = parseFloat(el.value);
        updates[name] = Number.isFinite(n) ? n : el.value;
        continue;
      }
      updates[name] = el.value;
    }
    return updates;
  }

  function setSaving(on) {
    savingSettings = on;
    E.settingsSave.disabled = on;
    E.settingsDiscard.disabled = on;
    const label = E.settingsSave.querySelector('span');
    if (label) label.textContent = on ? '保存中…' : '保存设置';
    updateDirtyUI();
  }

  function mergeServerSettings(updates, serverSettings) {
    const prevS = isObj(state.settings) ? state.settings : {};
    const nextS = { ...prevS, ...(isObj(serverSettings) ? serverSettings : {}) };
    if (!isObj(serverSettings)) {
      Object.keys(updates || {}).forEach((k) => {
        if (k === 'llm_api_key' || k === 'cloud_asr_api_key') nextS[k] = '••••••••';
        else nextS[k] = updates[k];
      });
    }
    state = normalizeState({ ...state, settings: nextS });
  }

  async function saveSettings() {
    if (savingSettings) return;
    if (!validateDirtyFields()) return;
    const updates = collectUpdates();
    const keys = Object.keys(updates);
    if (!keys.length) { showToast('没有需要保存的更改', 'info', 2200); return; }
    setSaving(true);
    const res = await api('/api/settings', updates, { timeout: HTTP_TIMEOUT });
    if (res && res.ok) {
      mergeServerSettings(updates, res.settings);
      // 立即镜像到状态，后端 state 推送随后对齐
      const savedS = state.settings || {};
      const nextAI = { ...(state.ai || {}) };
      nextAI.gear = normalizeGear(savedS.gear || (state.ai && state.ai.gear));
      nextAI.gear_label = gearLabel(nextAI.gear);
      const nextRadio = { ...(state.radio || {}) };
      nextRadio.mode = normalizeMic(savedS.mic_mode || (state.radio && state.radio.mode));
      if (savedS.ptt_key) nextRadio.ptt_key = savedS.ptt_key;
      state = normalizeState({ ...state, ai: nextAI, radio: nextRadio });
      dirty.clear();
      const llmKey = getFieldEl('llm_api_key'); if (llmKey) llmKey.value = '';
      const cloudKey = getFieldEl('cloud_asr_api_key'); if (cloudKey) cloudKey.value = '';
      setSaving(false);
      syncSettingsForm(true);
      updateDirtyUI();
      renderAll();
      showToast(res.message || '设置已保存', 'success');
      setTimeout(() => { if (!quitting) fetchState(); }, 250);
    } else {
      setSaving(false);
      updateDirtyUI();
      showToast(resultMessage(res, '设置保存失败'), 'error');
    }
  }

  /* ── 设置：标签页、开合、快捷键捕获、提示词恢复、测试 ── */
  function activateTab(name, focusTab) {
    if (!['ai', 'voice', 'strategy', 'telemetry', 'prompt', 'about'].includes(name)) return;
    activeTab = name;
    E.settingsModal.querySelectorAll('[data-tab]').forEach((btn) => {
      const on = btn.dataset.tab === name;
      setClass(btn, 'is-active', on);
      setAttr(btn, 'aria-selected', on ? 'true' : 'false');
      setAttr(btn, 'tabindex', on ? '0' : '-1');
      if (on && focusTab) btn.focus();
    });
    E.settingsModal.querySelectorAll('[data-panel]').forEach((panel) => {
      const on = panel.dataset.panel === name;
      panel.hidden = !on;
      setClass(panel, 'is-active', on);
    });
    if (E.tabPanels) E.tabPanels.scrollTop = 0;
  }

  function openSettings(tab) {
    if (confirmRequest) return;
    const activeEl = document.activeElement;
    lastFocusBeforeModal = activeEl instanceof HTMLElement && activeEl !== document.body && activeEl !== document.documentElement
      ? activeEl : (currentOverlay() ? E.hudSettingsBtn : E.settingsBtn);
    settingsOpen = true;
    resetDraftFromState();
    activateTab(tab || activeTab || 'ai');
    E.settingsModal.hidden = false;
    renderSettingsState();
    window.requestAnimationFrame(() => {
      if (!settingsOpen) return;
      try { E.settingsClose.focus({ preventScroll: true }); } catch (_err) { /* ignore */ }
    });
  }

  function closeSettingsNow() {
    stopCapture();
    settingsOpen = false;
    E.settingsModal.hidden = true;
    clearDraft();
    updateDirtyUI();
    const back = lastFocusBeforeModal && document.contains(lastFocusBeforeModal) ? lastFocusBeforeModal : E.settingsBtn;
    lastFocusBeforeModal = null;
    if (back && typeof back.focus === 'function') {
      try { back.focus({ preventScroll: true }); } catch (_err) { /* ignore */ }
    }
  }

  async function requestCloseSettings() {
    if (!settingsOpen) return;
    stopCapture();
    if (savingSettings) { showToast('正在保存设置，请稍候…', 'info', 1800); return; }
    if (!dirty.size) { closeSettingsNow(); return; }
    const ok = await askConfirm({
      kicker: 'UNSAVED CHANGES',
      title: '放弃未保存的更改？',
      text: `还有 ${dirty.size} 项设置尚未保存。关闭配置台将丢弃这些更改。`,
      okLabel: '放弃并关闭', cancelLabel: '继续编辑', tone: 'danger',
    });
    if (ok && settingsOpen) closeSettingsNow();
  }

  function discardChanges() {
    if (savingSettings) return;
    if (!dirty.size) { showToast('当前没有未保存的更改', 'info', 1800); return; }
    askConfirm({
      kicker: 'DISCARD DRAFT',
      title: '撤销未保存的更改？',
      text: `将把 ${dirty.size} 项尚未保存的设置恢复为当前已生效的值。`,
      okLabel: '放弃更改', cancelLabel: '继续编辑', tone: 'danger',
    }).then((ok) => {
      if (!ok) return;
      const count = dirty.size;
      stopCapture();
      resetDraftFromState();
      showToast(`已撤销 ${count} 项未保存的更改`, 'info', 2200);
    });
  }

  async function runTest(btn, statusEl, action, busyLabel, idleLabel) {
    if (!btn || btn.disabled) return;
    const original = btn.textContent;
    btn.disabled = true;
    btn.classList.add('is-busy');
    btn.textContent = busyLabel;
    setTestStatus(statusEl, '正在请求后端执行测试…', 'busy');
    const res = await sendAction(action, {}, { timeout: TEST_TIMEOUT });
    btn.disabled = false;
    btn.classList.remove('is-busy');
    btn.textContent = original;
    if (res && res.ok) {
      const msg = resultMessage(res, '测试通过');
      setTestStatus(statusEl, msg, 'ok');
      showToast(msg, 'success', 4200);
    } else {
      const msg = resultMessage(res, '测试失败');
      setTestStatus(statusEl, msg, 'error');
      showToast(msg, 'error', 5200);
    }
    if (statusEl) statusEl.title = idleLabel || '';
    if (wsStatus !== 'open') setTimeout(fetchState, 200);
  }

  function setTestStatus(statusEl, text, tone) {
    if (!statusEl) return;
    statusEl.textContent = text;
    if (tone) statusEl.dataset.tone = tone; else delete statusEl.dataset.tone;
  }

  async function resetPromptToDefault() {
    const ok = await askConfirm({
      kicker: 'RESET SYSTEM PROMPT',
      title: '恢复默认提示词？',
      text: '当前系统提示词（包括尚未保存的修改）将被内置默认版本替换，并立即保存到本机配置。此操作不可撤销。',
      okLabel: '恢复默认', cancelLabel: '取消', tone: 'primary',
    });
    if (!ok) return;
    const btn = E.promptResetBtn;
    if (btn.disabled) return;
    btn.disabled = true;
    setText(E.promptStateTag, '正在恢复…');
    const res = await api('/api/settings/prompt/reset', {}, { timeout: HTTP_TIMEOUT });
    btn.disabled = false;
    if (res && res.ok) {
      const prompt = typeof res.system_prompt === 'string' ? res.system_prompt : String(state.default_prompt || '');
      const nextSettings = { ...(state.settings || {}), system_prompt: prompt };
      if (res.settings && isObj(res.settings)) Object.assign(nextSettings, res.settings);
      state = normalizeState({ ...state, settings: nextSettings, default_prompt: state.default_prompt || prompt });
      dirty.delete('system_prompt');
      E.f_system_prompt.value = prompt;
      syncSettingsForm(false);
      updateDirtyUI();
      updatePromptMeta();
      scheduleRender();
      showToast(res.message || '已恢复默认提示词', 'success');
      setTimeout(() => { if (!quitting) fetchState(); }, 200);
    } else {
      updatePromptMeta();
      showToast(resultMessage(res, '恢复默认提示词失败'), 'error');
    }
  }

  function askAdjacentTab(delta) {
    const idx = ['ai', 'voice', 'strategy', 'telemetry', 'prompt', 'about'].indexOf(activeTab);
    const next = (idx + delta + 6) % 6;
    return ['ai', 'voice', 'strategy', 'telemetry', 'prompt', 'about'][next];
  }

  /* ── 确认对话框 ── */
  let confirmRequest = null;

  function askConfirm(opts) {
    return new Promise((resolve) => {
      if (confirmRequest) {
        const old = confirmRequest;
        confirmRequest = null;
        old.resolve(false);
      }
      confirmRequest = {
        resolve,
        prevFocus: document.activeElement instanceof HTMLElement ? document.activeElement : null,
      };
      setText(E.confirmKicker, opts.kicker || 'PLEASE CONFIRM');
      setText(E.confirmTitle, opts.title || '确认操作？');
      setText(E.confirmText, opts.text || '');
      setText(E.confirmCancel, opts.cancelLabel || '取消');
      setText(E.confirmOk, opts.okLabel || '确认');
      E.confirmOk.className = `btn ${opts.tone === 'danger' ? 'btn--danger' : 'btn--orange'}`;
      E.confirmModal.hidden = false;
      window.requestAnimationFrame(() => {
        if (!confirmRequest) return;
        try { E.confirmCancel.focus({ preventScroll: true }); } catch (_err) { /* ignore */ }
      });
    });
  }

  function resolveConfirm(ok) {
    if (!confirmRequest) return;
    const req = confirmRequest;
    confirmRequest = null;
    E.confirmModal.hidden = true;
    if (req.prevFocus && document.contains(req.prevFocus)) {
      try { req.prevFocus.focus({ preventScroll: true }); } catch (_err) { /* ignore */ }
    }
    req.resolve(!!ok);
  }

  async function quitApp() {
    const ok = await askConfirm({
      kicker: 'QUIT GRIDMIND',
      title: '退出 GRIDMIND？',
      text: '将结束工程师会话、语音监听与遥测接收。F1 25 游戏本身不会被关闭。',
      okLabel: '退出应用', cancelLabel: '取消', tone: 'danger',
    });
    if (!ok) return;
    const res = await sendAction('quit', {}, { timeout: 8000 });
    if (res && res.ok) {
      quitting = true;
      clearTimeout(wsTimer);
      try { if (ws) ws.close(); } catch (_err) { /* ignore */ }
      showToast(res.message || '正在退出 GRIDMIND…', 'info', 3000);
    } else {
      showToast(resultMessage(res, '退出请求失败，请手动关闭应用窗口'), 'error');
    }
  }

  /* ══════════════════════════════ 12. 设置动态诊断渲染 ══════════════════════════════ */

  function renderAiBanner() {
    const ai = isObj(state.ai) ? state.ai : {};
    const ready = !!ai.ready;
    const paused = !!ai.paused;
    const hasErr = !!ai.last_error;
    const bannerState = paused ? 'warn' : (ready ? 'ok' : (hasErr ? 'bad' : 'warn'));
    setData(E.aiStatusBanner, 'state', bannerState);
    setText(E.aiStatusTitle, paused ? 'AI 已手动暂停 · 所有 API 与工程师对话已停用' : (ready ? `AI 已就绪 · ${ai.status || '可用'}` : `AI 未就绪 · ${ai.status || '未配置'}`));
    const parts = [];
    if (paused) parts.push('当前回答已取消；不会发起聊天、主动提醒、识图、风格试跑、连接测试或云端语音识别请求。点击顶部「恢复 AI」继续。');
    if (ai.provider_label) parts.push(`接口类型 ${ai.provider_label}`);
    if (ai.model) parts.push(`模型 ${ai.model}`);
    if (ai.base_url) parts.push(ai.base_url);
    if (hasErr) parts.push(`最近错误：${ai.last_error}`);
    if (!paused && !ready && !hasErr) parts.push('填写下方接口配置并保存后，点击“测试模型连通性”验证。');
    setText(E.aiStatusMeta, parts.join(' · '));
  }

  function setDiagBadge(badge, state, text) {
    if (!badge) return;
    setData(badge, 'state', state);
    setText(badge.querySelector('span'), text);
  }

  function renderVoiceDiagnostics() {
    const r = isObj(state.radio) ? state.radio : {};
    if (!hasState) {
      setDiagBadge(E.diagMic, 'idle', '麦克风 · 检测中');
      setDiagBadge(E.diagAsr, 'idle', 'ASR · 检测中');
      setDiagBadge(E.diagTts, 'idle', 'TTS · 检测中');
    } else {
      setDiagBadge(E.diagMic, r.mic_available ? 'ok' : 'bad', r.mic_available ? '麦克风 · 可用' : '麦克风 · 不可用');
      setDiagBadge(E.diagAsr, r.asr_available ? 'ok' : 'bad', r.asr_available ? '本地 ASR · 可用' : '本地 ASR · 不可用');
      setDiagBadge(E.diagTts, r.tts_available ? 'ok' : 'bad', r.tts_available ? '本地 TTS · 可用' : '本地 TTS · 不可用');
    }
    let note = '';
    if (hasState && !r.mic_available) {
      note = r.mic_error ? `麦克风不可用：${String(r.mic_error)}。仍可输入文字提问，或在下方更换输入设备。` : '未检测到可用麦克风：请检查系统权限、输入设备或语音依赖。文字提问不受影响。';
    }
    setHidden(E.micErrorNote, !note);
    if (note) setText(E.micErrorNote, note);
  }

  function renderConnectionDiagnostics() {
    const c = isObj(state.connection) ? state.connection : {};
    const { active, simulated } = telemetryView();
    const simActive = active && simulated;
    if (!hasState) {
      setHudTextTile(E.connUdpState, P, '');
    } else if (simActive) {
      setHudTextTile(E.connUdpState, c.udp_listening ? '监听中 · 模拟数据' : '未启用 · 模拟数据', 'warn');
    } else {
      setHudTextTile(E.connUdpState, c.udp_listening ? '监听中' : '未监听', c.udp_listening ? 'ok' : 'bad');
    }
    setHudTextTile(E.connTelemetryState, active ? (simulated ? '在线 · 模拟' : '在线') : '等待遥测', active ? 'ok' : '');
    setHudTextTile(E.connPacketHz, isNum(c.packet_hz) ? `${Math.round(c.packet_hz)} Hz` : P, '');
    setHudTextTile(E.connSessionType, c.session_type && String(c.session_type).trim() ? String(c.session_type).trim() : P, '');
    setHudTextTile(E.connPackets, `${fmtInt(isNum(c.packets_received) ? c.packets_received : 0)} / ${fmtInt(isNum(c.packets_invalid) ? c.packets_invalid : 0)}`, '');
    setHudTextTile(E.connLastPacket, fmtAgeLong(c.last_packet_ms_ago), '');
  }

  function setHudTextTile(node, text, stateVal) {
    if (!node) return;
    setText(node, text);
    if (stateVal) setData(node, 'state', stateVal); else node.removeAttribute('data-state');
  }

  function renderAboutTiles() {
    const app = isObj(state.app) ? state.app : {};
    const c = isObj(state.connection) ? state.connection : {};
    const r = isObj(state.radio) ? state.radio : {};
    const ai = isObj(state.ai) ? state.ai : {};
    const { active, simulated } = telemetryView();
    setText(E.aboutVersion, `v${app.version || '1.0.0'}`);
    setText(E.aboutMode, (app.demo_mode || simulated) ? '演示 · 合成数据' : '实时 · F1 25 遥测');
    setText(E.aboutAi, ai.paused ? '已暂停 · 点击顶部「恢复 AI」继续' : (ai.ready ? `就绪 · ${ai.status || '可用'}` : `未就绪 · ${ai.status || '未配置'}`));
    const link = linkInfo();
    setText(E.aboutWs, link.label === '在线' ? '已连接（WebSocket）' : (link.label === '离线' ? '离线' : `重连中 · ${link.label}`));
    const simActive = active && simulated;
    setText(E.aboutUdp, !hasState ? P : (simActive ? '模拟数据 · 未用 UDP' : (c.udp_listening ? (active ? '接收中 · 实时' : '监听中 · 等待遥测') : '未监听')));
    setText(E.aboutMic, r.mic_available ? '可用' : (hasState ? '不可用' : P));
    setText(E.aboutSpeech, `${r.asr_available ? 'ASR 可用' : (hasState ? 'ASR 不可用' : 'ASR --')} / ${r.tts_available ? 'TTS 可用' : (hasState ? 'TTS 不可用' : 'TTS --')}`);
    const on = currentOverlay();
    setText(E.aboutOverlay, on ? '已开启 · 紧凑 HUD' : '关闭');
    setText(E.aboutHudBtn, on ? '关闭 HUD 模式' : '开启 HUD 模式');
  }

  function renderSettingsState() {
    renderAiBanner();
    renderVoiceDiagnostics();
    renderConnectionDiagnostics();
    renderAboutTiles();
    syncSettingsForm(false);
    updateDirtyUI();
  }

  /* ══════════════════════════════ 13. 渲染总入口 ══════════════════════════════ */

  function renderAll() {
    if (E.logEmptyOffline) {
      const offlineNote = wsStatus !== 'open';
      setHidden(E.logEmptyOffline, !offlineNote);
      if (offlineNote) {
        setText(E.logEmptyOffline, wsStatus === 'offline'
          ? '本地服务未连接，当前为离线预览；启动 GRIDMIND 后会自动接入。'
          : '本地服务尚未连接，正在自动重连…');
      }
    }
    renderTopbar();
    renderTiming();
    renderTelemetry();
    renderRadioUI();
    reconcileMessages();
    renderSuggestions();
    renderEvents();
    renderOverlay();
    renderHud();
    if (overlayPending !== null) {
      const actual = !!(state.app && state.app.overlay);
      if (actual === overlayPending) { overlayPending = null; renderOverlay(); }
    }
    renderSettingsState();
  }

  /* ══════════════════════════════ 14. 全局事件与初始化 ══════════════════════════════ */

  function onGlobalKeydown(ev) {
    if (confirmRequest) {
      if (ev.key === 'Escape') { ev.preventDefault(); resolveConfirm(false); return; }
      if (ev.key === 'Tab') {
        trapFocus(ev, E.confirmBox);
        return;
      }
      return;
    }
    if (captureActive) return; // 捕获监听在最上层处理，并已阻止冒泡
    if (ev.key === 'Escape') {
      if (settingsOpen) { ev.preventDefault(); requestCloseSettings(); return; }
      if (currentOverlay()) { ev.preventDefault(); toggleOverlay(false); return; }
      return;
    }
    if (ev.key === 'Tab') {
      if (settingsOpen) trapFocus(ev, E.settingsDrawer);
    }
  }

  function trapFocus(ev, root) {
    if (!root) return;
    const items = Array.from(root.querySelectorAll('button, [href], input, select, textarea, [tabindex]')).filter((el) => {
      if (el.disabled) return false;
      if (el.tabIndex < 0) return false;
      if (el.closest('[hidden]')) return false;
      if (el.getAttribute('aria-hidden') === 'true') return false;
      return el.offsetParent !== null || el.getClientRects().length > 0;
    });
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (ev.shiftKey) {
      if (active === first || !root.contains(active)) { ev.preventDefault(); last.focus(); }
    } else if (active === last || !root.contains(active)) {
      ev.preventDefault(); first.focus();
    }
  }

  function bindGlobalEvents() {
    // Escape / Tab 焦点约束
    document.addEventListener('keydown', onGlobalKeydown);

    // 指针在窗口任意位置松开，都结束 PTT
    window.addEventListener('pointerup', (ev) => {
      if (pttHeld && pttSource === 'pointer') endPtt('window-pointerup');
    });
    window.addEventListener('pointercancel', () => {
      if (pttHeld && pttSource === 'pointer') endPtt('window-pointercancel');
    });
    window.addEventListener('blur', () => {
      if (captureActive) stopCapture();
      if (pttHeld) endPtt('window-blur');
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        if (captureActive) stopCapture();
        if (pttHeld) endPtt('visibility-hidden');
      }
    });
    window.addEventListener('pagehide', () => {
      if (pttHeld) {
        pttHeld = false;
        try {
          const blob = new Blob([JSON.stringify({ action: 'ptt_up' })], { type: 'application/json' });
          if (navigator.sendBeacon) navigator.sendBeacon('/api/action', blob);
        } catch (_err) { /* ignore */ }
      }
    });

    // 顶栏
    E.settingsBtn.addEventListener('click', () => openSettings(activeTab || 'ai'));
    E.hudBtn.addEventListener('click', () => toggleOverlay(!currentOverlay()));
    E.topGearChip.addEventListener('click', cycleGear);
    E.gearSeg.addEventListener('click', (ev) => {
      const btn = ev.target instanceof Element ? ev.target.closest('button[data-gear]') : null;
      if (btn) setGear(btn.dataset.gear);
    });
    E.micModeTag.addEventListener('click', () => openSettings('voice'));

    // 无线电
    E.cancelSpeechBtn.addEventListener('click', cancelSpeech);
    E.hudStopBtn.addEventListener('click', cancelSpeech);
    bindPtt(E.pttBtn);
    bindPtt(E.hudPtt);

    // 文字输入
    E.chatForm.addEventListener('submit', (ev) => {
      ev.preventDefault();
      if (composing || (ev && ev.isComposing)) return;
      submitChat();
    });
    E.chatInput.addEventListener('input', autoResizeInput);
    E.chatInput.addEventListener('compositionstart', () => { composing = true; });
    E.chatInput.addEventListener('compositionend', () => { composing = false; });
    E.chatInput.addEventListener('blur', () => { composing = false; });
    E.chatInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey) {
        if (composing || ev.isComposing || ev.keyCode === 229) { ev.preventDefault(); return; }
        ev.preventDefault();
        submitChat();
      }
    });

    // 智能滚动
    E.messageLog.addEventListener('scroll', () => {
      if (!lastMsgCount) { setHidden(E.jumpLatest, true); return; }
      if (isLogNearBottom()) {
        unseenCount = 0;
        setHidden(E.jumpLatest, true);
      } else if (!stickNext) {
        updateJumpButton();
      }
    }, { passive: true });
    E.jumpLatest.addEventListener('click', () => {
      unseenCount = 0;
      stickNext = false;
      clearTimeout(stickTimer);
      setHidden(E.jumpLatest, true);
      scrollLog(true);
    });
    E.hudTranscript.addEventListener('scroll', () => {}, { passive: true });

    // 建议卡片（事件委托：点击转为追问）
    E.suggestionTrack.addEventListener('click', (ev) => {
      const card = ev.target instanceof Element ? ev.target.closest('.sug') : null;
      if (!card) return;
      const idx = Number(card.dataset.sugIndex);
      const items = Array.isArray(state.suggestions) ? state.suggestions.filter((s) => isObj(s)) : [];
      const item = items[idx];
      if (!item) return;
      const title = String(item.title || '这条策略建议').trim();
      const shortTitle = title.length > 36 ? `${title.slice(0, 36)}…` : title;
      const text = `关于「${shortTitle}」，请给出更具体的执行建议和触发条件。`;
      E.chatInput.value = text;
      autoResizeInput();
      E.chatInput.focus();
      try { E.chatInput.setSelectionRange(text.length, text.length); } catch (_err) { /* ignore */ }
      showToast('已将策略建议转为追问，可编辑后发送', 'info', 2400);
    });

    // 设置：开合
    E.settingsClose.addEventListener('click', requestCloseSettings);
    E.settingsModal.addEventListener('click', (ev) => {
      if (ev.target === E.settingsModal || (ev.target instanceof Element && ev.target.dataset.close === 'settings')) requestCloseSettings();
    });
    E.settingsDrawer.addEventListener('click', (ev) => {
      if (ev.target === E.settingsDrawer) requestCloseSettings();
    });

    // 设置：标签页
    const tabs = E.settingsModal.querySelector('.settings-tabs');
    tabs.addEventListener('click', (ev) => {
      const btn = ev.target instanceof Element ? ev.target.closest('[data-tab]') : null;
      if (btn) activateTab(btn.dataset.tab, false);
    });
    tabs.addEventListener('keydown', (ev) => {
      const btn = ev.target instanceof Element ? ev.target.closest('[data-tab]') : null;
      if (!btn) return;
      let next = null;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowRight') next = askAdjacentTab(1);
      else if (ev.key === 'ArrowUp' || ev.key === 'ArrowLeft') next = askAdjacentTab(-1);
      else if (ev.key === 'Home') next = 'ai';
      else if (ev.key === 'End') next = 'about';
      if (next) { ev.preventDefault(); activateTab(next, true); }
    });

    // 设置：表单输入
    E.settingsForm.addEventListener('input', onFormInput);
    E.settingsForm.addEventListener('change', onFormInput);
    E.settingsForm.addEventListener('submit', (ev) => { ev.preventDefault(); saveSettings(); });
    E.settingsDiscard.addEventListener('click', discardChanges);

    // 麦克风模式（草稿，保存后生效）
    E.micSeg.addEventListener('click', (ev) => {
      const btn = ev.target instanceof Element ? ev.target.closest('[data-micmode]') : null;
      if (!btn) return;
      renderMicSeg(btn.dataset.micmode);
      evaluateDirty('mic_mode');
      updateDirtyUI();
    });

    // 快捷键捕获
    E.pttCaptureBtn.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      if (captureActive) { stopCapture(); return; }
      startCapture();
    });
    E.pttCaptureBtn.addEventListener('click', (ev) => { ev.preventDefault(); });
    E.pttCaptureBtn.addEventListener('keydown', (ev) => {
      if (captureActive) return;
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); startCapture(); }
    });

    // 测试按钮
    E.testApiBtn.addEventListener('click', () => runTest(E.testApiBtn, E.testApiStatus, 'test_api', '测试中…', '调用已保存的模型配置发起一次最小请求'));
    E.testTtsBtn.addEventListener('click', () => runTest(E.testTtsBtn, E.testTtsStatus, 'test_tts', '合成中…', '使用已保存的 TTS 设置合成一句示例语音'));
    E.testChimeBtn.addEventListener('click', () => runTest(E.testChimeBtn, E.testChimeStatus, 'play_chime', '播放中…', '使用已保存的提示音开关与音量播放'));

    // 提示词恢复默认
    E.promptResetBtn.addEventListener('click', resetPromptToDefault);

    // 关于 / HUD
    E.aboutHudBtn.addEventListener('click', () => toggleOverlay(!currentOverlay()));
    E.hudExitBtn.addEventListener('click', () => toggleOverlay(false));
    E.hudSettingsBtn.addEventListener('click', () => openSettings(activeTab || 'ai'));
    E.hudGearBtn.addEventListener('click', cycleGear);
    [E.aiPauseBtn, E.hudAiPauseBtn].forEach((btn) => {
      if (btn) btn.addEventListener('click', () => { void toggleAiPause(); });
    });
    E.quitAppBtn.addEventListener('click', quitApp);

    // 确认框
    E.confirmCancel.addEventListener('click', () => resolveConfirm(false));
    E.confirmOk.addEventListener('click', () => resolveConfirm(true));
    E.confirmModal.addEventListener('click', (ev) => {
      if (ev.target === E.confirmModal || (ev.target instanceof Element && ev.target.dataset.confirm === 'cancel')) resolveConfirm(false);
    });
  }

  function initMotionPreference() {
    if (typeof window.matchMedia !== 'function') { reducedMotion = false; return; }
    motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    reducedMotion = !!motionQuery.matches;
    const onChange = (ev) => {
      reducedMotion = !!ev.matches;
      wave.last = 0;
      if (wave.mode !== 'idle') {
        if (reducedMotion) { stopWaveLoop(); wave.level = waveDriveTarget(wave.mode); paintWave(performance.now()); }
        else if (!wave.raf) wave.raf = window.requestAnimationFrame(waveFrame);
      } else {
        paintWave(performance.now());
      }
    };
    if (typeof motionQuery.addEventListener === 'function') motionQuery.addEventListener('change', onChange);
    else if (typeof motionQuery.addListener === 'function') motionQuery.addListener(onChange);
  }

  function initRpmBar() {
    if (!E.rpmBar) return;
    const frag = document.createDocumentFragment();
    for (let i = 0; i < RPM_SEGMENTS; i += 1) {
      const seg = document.createElement('i');
      seg.className = `rpm-seg ${i >= 19 ? 'rpm-seg--hi' : (i >= 14 ? 'rpm-seg--mid' : 'rpm-seg--lo')}`;
      frag.appendChild(seg);
      rpmSegs.push(seg);
    }
    E.rpmBar.textContent = '';
    E.rpmBar.appendChild(frag);
  }

  const rpmSegs = [];
  const rpmView = { lit: -1 };

  function init() {
    refreshFieldEls();
    initMotionPreference();
    initRpmBar();
    wave.mainBars = buildWaveBars(E.wave, 20);
    wave.hudBars = buildWaveBars(E.hudWave, 14);
    initRanges();
    updateKeyFields();
    bindGlobalEvents();

    // 首次静态渲染（离线 / 等待状态下也保持完整、有意图的界面）
    paintWave(performance.now());
    renderAll();

    // 首次拉取 + WebSocket 长连接
    fetchState();
    connectWS();

    // 当 WS 断开（或尚未建立）时，每 5 秒用 REST 轮询兜底，保证状态仍可更新
    window.setInterval(() => {
      if (!quitting && wsStatus !== 'open' && !document.hidden) fetchState();
    }, 5000);

    // 容器尺寸变化时：若用户原本贴在底部，则继续保持在底部
    let resizeTimer = 0;
    window.addEventListener('resize', () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (lastMsgCount && stickNext) { scrollLog(false); stickNext = false; }
      }, 140);
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();

})();
