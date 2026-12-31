/* ============================================================================
 * GRIDMIND · strategy.js — 比赛策略 / 赛前会议页面
 * ────────────────────────────────────────────────────────────────────────────
 * 仅访问同源 /api/strategy 与 /api/strategy/{draft,manual,save,revision,revision/cancel}
 * （全部为 GET/POST JSON）。本页不调用任何模型、不播放音频、不读写配置/API Key。
 *
 * 安全：所有来自服务端的文本（计划、消息、错误信息）只经 textContent 写入 DOM；
 * 不使用 innerHTML / outerHTML / insertAdjacentHTML / eval / new Function。
 *
 * 结构：上半部是纯函数 Core（校验、默认边界、增减停站、包夹、切胎循环），也供
 * Node 直接 require 做单元测试；只有存在 document 时才执行下半部的 DOM 逻辑。
 * ========================================================================== */
(function () {
  'use strict';

  // ══════════════════════════════════════════════════════════════════════════
  //  纯函数 Core（与 pitwall/strategy.py 的规则一一对应）
  // ══════════════════════════════════════════════════════════════════════════
  var COMPOUNDS = ['SOFT', 'MEDIUM', 'HARD', 'INTERMEDIATE', 'WET'];
  var COMPOUND_LABELS = { SOFT: '软胎', MEDIUM: '中性胎', HARD: '硬胎', INTERMEDIATE: '半雨胎', WET: '全雨胎' };
  var PLAN_IDS = ['A', 'B', 'C', 'D'];
  var MIN_PLANS = 1, MAX_PLANS = 4, MIN_STOPS = 1, MAX_STOPS = 4, MIN_TOTAL_LAPS = 2, MAX_TOTAL_LAPS = 999;
  var TOTAL_LAPS_ERROR = '总圈数必须是 2–999 之间的整数';
  var PLACEHOLDER_TOTAL = 58;

  /** 整数圈数值（仅 JSON 数字；拒绝字符串、布尔、小数、NaN/Infinity）。返回 {ok,value|message}。 */
  function validateTotalLaps(value) {
    if (typeof value !== 'number' || !isFinite(value) || Math.floor(value) !== value) {
      return { ok: false, code: 'invalid_total_laps', message: TOTAL_LAPS_ERROR };
    }
    if (value < MIN_TOTAL_LAPS || value > MAX_TOTAL_LAPS) {
      return { ok: false, code: 'invalid_total_laps', message: '总圈数必须在 ' + MIN_TOTAL_LAPS + '–' + MAX_TOTAL_LAPS + ' 之间（当前为 ' + value + ' 圈）' };
    }
    return { ok: true, value: value };
  }

  function planLetter(index) {
    if (index >= 0 && index < PLAN_IDS.length) return PLAN_IDS[index];
    return String.fromCharCode(65 + index);
  }

  function planCountLabel(count) { return count + ' 个计划'; }

  /** 切胎循环：SOFT → MEDIUM → HARD → INTERMEDIATE → WET → SOFT。未知输入回到 SOFT。 */
  function cycleCompound(compound) {
    var idx = COMPOUNDS.indexOf(String(compound == null ? '' : compound).toUpperCase());
    return COMPOUNDS[(idx + 1) % COMPOUNDS.length];
  }

  /** 均匀分布默认进站边界（第 k 圈结束进站）：58/1→[29]、58/2→[20,39]、2/1→[1]。非法抛 Error。 */
  function defaultPitLaps(total, stops) {
    var tv = validateTotalLaps(total);
    if (!tv.ok) throw new Error(tv.message);
    var totalN = tv.value;
    if (typeof stops !== 'number' || !isFinite(stops) || Math.floor(stops) !== stops || stops < MIN_STOPS || stops > MAX_STOPS) {
      throw new Error('停站数必须是 1–4 之间的整数');
    }
    if (stops > totalN - 1) {
      throw new Error('总圈数 ' + totalN + ' 圈无法安排 ' + stops + ' 次进站：每个 stint 至少 1 圈，最多只能安排 ' + Math.min(MAX_STOPS, totalN - 1) + ' 次进站');
    }
    var baseLen = Math.floor(totalN / (stops + 1));
    var remainder = totalN % (stops + 1);
    var boundaries = [];
    var acc = 0;
    for (var i = 0; i < stops; i += 1) {
      acc += baseLen + (i < remainder ? 1 : 0);
      boundaries.push(acc);
    }
    return boundaries;
  }

  /** 已保存/草稿计划的默认模板：Plan A，1 停，SOFT+MEDIUM。 */
  function defaultPlansFor(total) {
    return [{ id: 'A', compounds: ['SOFT', 'MEDIUM'], pit_laps: defaultPitLaps(total, 1) }];
  }

  /** 由边界派生每段起止圈（不持久化派生值，仅用于校验/展示）。 */
  function stintRanges(total, pitLaps) {
    var pits = Array.isArray(pitLaps) ? pitLaps.map(Number) : [];
    var totalN = Number(total);
    var ranges = [];
    var start = 1;
    for (var i = 0; i < pits.length; i += 1) {
      ranges.push({ start: start, end: pits[i], laps: pits[i] - start + 1 });
      start = pits[i] + 1;
    }
    ranges.push({ start: start, end: totalN, laps: totalN - start + 1 });
    return ranges;
  }

  /** 第 index 个进站标记的合法圈数包夹：[prev+1, next-1]，首尾分别以 0 与总圈数为界。 */
  function boundaryLimits(total, pitLaps, index) {
    var pits = Array.isArray(pitLaps) ? pitLaps : [];
    var prev = index > 0 ? Number(pits[index - 1]) : 0;
    var next = index < pits.length - 1 ? Number(pits[index + 1]) : Number(total);
    return { min: prev + 1, max: next - 1 };
  }

  /** 拖动/方向键吸附到整数圈并夹紧在合法包夹区间内。 */
  function clampBoundary(value, min, max) {
    var n = Math.round(Number(value));
    if (!isFinite(n)) n = min;
    return Math.min(Math.max(n, min), max);
  }

  function fitCompounds(compounds, length) {
    var out = compounds.slice(0, length);
    while (out.length < length) out.push(out.length ? out[out.length - 1] : 'MEDIUM');
    return out;
  }

  function isValidPits(total, pits) {
    if (!Array.isArray(pits) || pits.length < MIN_STOPS || pits.length > MAX_STOPS || pits.length > total - 1) return false;
    var prev = 0;
    for (var i = 0; i < pits.length; i += 1) {
      var k = pits[i];
      if (typeof k !== 'number' || !isFinite(k) || Math.floor(k) !== k) return false;
      if (k < 1 || k > total - 1 || k <= prev) return false;
      prev = k;
    }
    return true;
  }

  /** 单个计划严格校验（镜像后端）；返回错误消息数组（空数组表示合法）。 */
  function validateSinglePlan(total, plan, index) {
    var expected = planLetter(index);
    var label = '计划 ' + expected;
    if (!plan || typeof plan !== 'object' || Array.isArray(plan)) return ['第 ' + (index + 1) + ' 个计划格式无效：应为对象'];
    var rawId = plan.id;
    if (rawId !== undefined && rawId !== null && !(typeof rawId === 'string' && rawId.trim() === '')) {
      if (typeof rawId !== 'string') return ['第 ' + (index + 1) + ' 个计划的编号应为 Plan ' + expected + '（计划必须按 A、B、C、D 连续命名）'];
      var normId = rawId.trim().toUpperCase();
      if (normId.indexOf('PLAN ') === 0) normId = normId.slice(5).trim();
      if (normId !== expected) return ['第 ' + (index + 1) + ' 个计划的编号应为 Plan ' + expected + '（计划必须按 A、B、C、D 顺序连续命名，当前为 ' + rawId + '）'];
    }
    var pits = plan.pit_laps;
    if (!Array.isArray(pits)) return [label + ' 的进站圈数（pit_laps）必须是数组'];
    var stops = pits.length;
    if (stops < MIN_STOPS) return [label + ' 至少有 1 次进站（当前为 0 次）'];
    if (stops > MAX_STOPS) return [label + ' 最多允许 ' + MAX_STOPS + ' 次进站（当前为 ' + stops + ' 次）'];
    if (stops > total - 1) return [label + ' 安排了 ' + stops + ' 次进站，但总圈数只有 ' + total + ' 圈：每个 stint 至少 1 圈，最多只能安排 ' + Math.min(MAX_STOPS, total - 1) + ' 次进站'];
    var comps = plan.compounds;
    if (!Array.isArray(comps)) return [label + ' 的轮胎配方（compounds）必须是数组'];
    if (comps.length !== stops + 1) return [label + ' 有 ' + stops + ' 次进站，应恰好分为 ' + (stops + 1) + ' 个轮胎段（当前为 ' + comps.length + ' 段）'];
    for (var i = 0; i < comps.length; i += 1) {
      var c = comps[i];
      if (typeof c !== 'string' || COMPOUNDS.indexOf(c.trim().toUpperCase()) < 0) {
        return [label + ' 第 ' + (i + 1) + ' 段轮胎配方无效：' + String(c) + '（仅支持 SOFT、MEDIUM、HARD、INTERMEDIATE、WET）'];
      }
    }
    var previous = null;
    for (var j = 0; j < pits.length; j += 1) {
      var k = pits[j];
      if (typeof k !== 'number' || !isFinite(k) || Math.floor(k) !== k) return [label + ' 的第 ' + (j + 1) + ' 个进站圈数必须是整数（当前值：' + String(k) + '）'];
      if (k < 1 || k > total - 1) return [label + ' 的第 ' + (j + 1) + ' 次进站圈数 ' + k + ' 必须在 1–' + (total - 1) + ' 之间（第 k 圈结束后进站，且前后每个 stint 至少 1 圈）'];
      if (previous !== null && k <= previous) {
        var why = k === previous ? ('与第 ' + j + ' 次进站的 ' + previous + ' 圈重复') : ('小于第 ' + j + ' 次进站的 ' + previous + ' 圈');
        return [label + ' 的第 ' + (j + 1) + ' 次进站圈数 ' + k + ' 必须严格大于前一次进站（' + why + '；进站边界需严格递增）'];
      }
      previous = k;
    }
    return [];
  }

  /** 整份计划严格校验：返回 {ok, errors:[{planIndex, planId, message}]}，供保存前定位到具体计划。 */
  function validatePlans(total, plans) {
    var errors = [];
    var tv = validateTotalLaps(total);
    if (!tv.ok) return { ok: false, errors: [{ planIndex: -1, planId: null, message: tv.message }] };
    var totalN = tv.value;
    if (!Array.isArray(plans)) return { ok: false, errors: [{ planIndex: -1, planId: null, message: '策略计划必须是数组（1–4 个计划）' }] };
    if (plans.length < MIN_PLANS) return { ok: false, errors: [{ planIndex: -1, planId: null, message: '至少需要 ' + MIN_PLANS + ' 个计划（当前为 ' + plans.length + ' 个）' }] };
    if (plans.length > MAX_PLANS) return { ok: false, errors: [{ planIndex: -1, planId: null, message: '最多只能有 ' + MAX_PLANS + ' 个计划（当前为 ' + plans.length + ' 个）' }] };
    for (var i = 0; i < plans.length; i += 1) {
      var messages = validateSinglePlan(totalN, plans[i], i);
      for (var m = 0; m < messages.length; m += 1) errors.push({ planIndex: i, planId: planLetter(i), message: messages[m] });
    }
    return { ok: errors.length === 0, errors: errors };
  }

  /**
   * 调整停站数（镜像后端 resize_stops）：返回 {id, compounds, pit_laps}，保证合法。
   * 增加：在最长 stint 正中插入新边界（拆分该段，沿用同一胎种）；减少：去掉最后边界与最后一段胎。
   * 当前边界不合法（如修订旧边界超界）时直接重生为均匀默认。非法参数抛 Error。
   */
  function resizePlan(plan, newStops, total) {
    var tv = validateTotalLaps(total);
    if (!tv.ok) throw new Error(tv.message);
    var totalN = tv.value;
    if (typeof newStops !== 'number' || !isFinite(newStops) || Math.floor(newStops) !== newStops || newStops < MIN_STOPS || newStops > MAX_STOPS) {
      throw new Error('停站数必须是 1–4 之间的整数');
    }
    if (newStops > totalN - 1) {
      throw new Error('总圈数 ' + totalN + ' 圈无法安排 ' + newStops + ' 次进站：每个 stint 至少 1 圈，最多只能安排 ' + Math.min(MAX_STOPS, totalN - 1) + ' 次进站');
    }
    var src = (plan && typeof plan === 'object') ? plan : {};
    var comps = Array.isArray(src.compounds) ? src.compounds.map(function (c) { return typeof c === 'string' ? c.trim().toUpperCase() : ''; }) : null;
    var rawPits = Array.isArray(src.pit_laps) ? src.pit_laps.slice() : null;
    if (!comps || !rawPits) throw new Error('计划数据格式无效');
    var stops = rawPits.length;
    if (stops < MIN_STOPS || stops > MAX_STOPS || comps.length !== stops + 1) throw new Error('计划数据格式无效：轮胎段数应为停站数 + 1');
    for (var c = 0; c < comps.length; c += 1) { if (COMPOUNDS.indexOf(comps[c]) < 0) throw new Error('计划数据包含无效轮胎配方'); }
    var pits = [];
    for (var i = 0; i < rawPits.length; i += 1) {
      var k = rawPits[i];
      if (typeof k !== 'number' || !isFinite(k) || Math.floor(k) !== k) throw new Error('进站圈数必须是整数');
      pits.push(k);
    }
    var pid = src.id || 'A';
    var regenerate = function (compounds, n) { return { id: pid, compounds: fitCompounds(compounds, n + 1), pit_laps: defaultPitLaps(totalN, n) }; };
    if (newStops === pits.length) {
      if (isValidPits(totalN, pits)) return { id: pid, compounds: fitCompounds(comps, newStops + 1), pit_laps: pits };
      return regenerate(comps, newStops);
    }
    if (!isValidPits(totalN, pits)) return regenerate(comps, newStops);
    if (newStops < pits.length) return { id: pid, compounds: fitCompounds(comps, newStops + 1), pit_laps: pits.slice(0, newStops) };
    var curCompounds = comps.slice();
    var curPits = pits.slice();
    while (curPits.length < newStops) {
      var bounds = [0].concat(curPits, [totalN]);
      var bestIndex = -1, bestLength = -1;
      for (var b = 0; b < bounds.length - 1; b += 1) {
        var length = bounds[b + 1] - bounds[b];
        if (length > bestLength) { bestLength = length; bestIndex = b; }
      }
      if (bestLength < 2) return regenerate(curCompounds, newStops);
      var insertLap = bounds[bestIndex] + Math.floor(bestLength / 2);
      var position = Math.min(bestIndex, curPits.length);
      curPits.splice(position, 0, insertLap);
      var donor = position < curCompounds.length ? curCompounds[position] : curCompounds[curCompounds.length - 1];
      curCompounds.splice(position + 1, 0, donor);
    }
    return { id: pid, compounds: fitCompounds(curCompounds, newStops + 1), pit_laps: curPits };
  }

  var Core = {
    COMPOUNDS: COMPOUNDS,
    COMPOUND_LABELS: COMPOUND_LABELS,
    PLAN_IDS: PLAN_IDS,
    MIN_PLANS: MIN_PLANS,
    MAX_PLANS: MAX_PLANS,
    MIN_STOPS: MIN_STOPS,
    MAX_STOPS: MAX_STOPS,
    MIN_TOTAL_LAPS: MIN_TOTAL_LAPS,
    MAX_TOTAL_LAPS: MAX_TOTAL_LAPS,
    validateTotalLaps: validateTotalLaps,
    planLetter: planLetter,
    planCountLabel: planCountLabel,
    cycleCompound: cycleCompound,
    defaultPitLaps: defaultPitLaps,
    defaultPlansFor: defaultPlansFor,
    stintRanges: stintRanges,
    boundaryLimits: boundaryLimits,
    clampBoundary: clampBoundary,
    validateSinglePlan: validateSinglePlan,
    validatePlans: validatePlans,
    resizePlan: resizePlan
  };

  if (typeof module !== 'undefined' && module.exports) module.exports = Core;
  if (typeof document === 'undefined') return;

  // ══════════════════════════════════════════════════════════════════════════
  //  浏览器端状态与工具
  // ══════════════════════════════════════════════════════════════════════════
  var els = {};
  var app = {
    state: null,
    loadStatus: 'loading',
    loadError: '',
    selected: null,              // { planIndex, stopIndex }
    errors: { plans: {}, global: '' },
    pendingDraft: null,          // { total, plans }
    draftBusy: false,
    saving: false,
    queuedSave: false,
    actionBusy: false,
    dragging: null,
    polling: false,
    forceFormOpen: false,
    forceValue: '',
    forceError: '',
    forceBusy: false,
    manualDialogOpen: false,
    toastTimer: null,
    flash: ''
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function clonePlans(plans) {
    return (Array.isArray(plans) ? plans : []).map(function (p) {
      return {
        id: p && p.id,
        compounds: Array.isArray(p && p.compounds) ? p.compounds.slice() : [],
        pit_laps: Array.isArray(p && p.pit_laps) ? p.pit_laps.slice() : []
      };
    });
  }

  function normalizePlansForSend(plans) {
    return (Array.isArray(plans) ? plans : []).map(function (p, i) {
      return {
        id: planLetter(i),
        compounds: (Array.isArray(p && p.compounds) ? p.compounds : []).map(function (c) { return String(c).trim().toUpperCase(); }),
        pit_laps: (Array.isArray(p && p.pit_laps) ? p.pit_laps : []).map(function (k) { return Number(k); })
      };
    });
  }

  function formatClock(ts) {
    var n = Number(ts);
    if (!isFinite(n) || n <= 0) return '';
    var d = new Date(n * 1000);
    if (isNaN(d.getTime())) return '';
    function p(x) { return (x < 10 ? '0' : '') + x; }
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  var SVG_NS = 'http://www.w3.org/2000/svg';
  function svgIcon(kind) {
    var svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.9');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    function add(tag, attrs) {
      var node = document.createElementNS(SVG_NS, tag);
      Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
      svg.appendChild(node);
      return node;
    }
    if (kind === 'lock') {
      add('rect', { x: '5', y: '10.5', width: '14', height: '9.5', rx: '2' });
      add('path', { d: 'M8 10.5V7.8a4 4 0 0 1 8 0v2.7' });
      add('circle', { cx: '12', cy: '15.2', r: '1.2', fill: 'currentColor', stroke: 'none' });
    } else if (kind === 'flag') {
      add('path', { d: 'M6 21V4' });
      add('path', { d: 'M6 5h11l-2.4 3.6L17 12H6' });
    }
    return svg;
  }

  function showToast(text) {
    if (!els.toast) return;
    els.toast.textContent = String(text);
    els.toast.hidden = false;
    if (app.toastTimer) clearTimeout(app.toastTimer);
    app.toastTimer = setTimeout(function () { els.toast.hidden = true; }, 3000);
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  与服务端通信
  // ══════════════════════════════════════════════════════════════════════════
  async function api(method, path, body) {
    var opts = { method: method, cache: 'no-store', headers: { 'Accept': 'application/json' } };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    var resp;
    try {
      resp = await fetch(path, opts);
    } catch (err) {
      throw new Error('无法连接本地服务，请确认 GRIDMIND 正在运行后重试');
    }
    var data = null;
    try { data = await resp.json(); } catch (err) { data = null; }
    if (!resp.ok || !data || data.ok !== true) {
      var message = (data && typeof data.message === 'string' && data.message) ? data.message : ('操作失败（HTTP ' + resp.status + '）');
      var error = new Error(message);
      error.status = resp.status;
      error.code = data && typeof data.code === 'string' ? data.code : '';
      throw error;
    }
    return data;
  }

  function resetErrors() { app.errors = { plans: {}, global: '' }; }

  function setServerError(err) {
    resetErrors();
    var message = (err && typeof err.message === 'string' && err.message) ? err.message : '操作失败，请重试';
    app.errors.global = message;
    var match = /计划\s*([A-D])/.exec(message);
    if (match) {
      var idx = PLAN_IDS.indexOf(match[1]);
      if (idx >= 0) app.errors.plans[idx] = message;
    }
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  视图推导
  // ══════════════════════════════════════════════════════════════════════════
  function placeholderPlans() {
    return [{ id: 'A', compounds: ['SOFT', 'MEDIUM'], pit_laps: defaultPitLaps(PLACEHOLDER_TOTAL, 1) }];
  }

  function computeView() {
    var st = app.state;
    if (!st) return { mode: 'loading', editable: false };
    var scene = st.scene && typeof st.scene === 'object' ? st.scene : {};
    var saved = (st.saved && st.saved.locked === true) ? st.saved : null;
    var conflict = st.conflict || null;
    var draft = st.draft || null;
    if (saved) {
      if (conflict && draft && draft.source === 'revision') {
        return { mode: 'revision', editable: true, saved: saved, conflict: conflict, draft: draft, total: draft.total_laps, plans: draft.plans, hasLive: !!scene.has_live_race };
      }
      return { mode: 'locked', editable: false, saved: saved, conflict: conflict, total: saved.total_laps, plans: saved.plans, hasLive: !!scene.has_live_race };
    }
    if (scene.has_live_race) {
      var liveTotal = draft ? draft.total_laps : Number(scene.observed_total_laps);
      if (!validateTotalLaps(liveTotal).ok) liveTotal = PLACEHOLDER_TOTAL;
      var livePlans = (draft && Array.isArray(draft.plans)) ? draft.plans : defaultPlansFor(liveTotal);
      return { mode: 'live', editable: true, total: liveTotal, plans: livePlans, hasLive: true };
    }
    if (scene.source === 'manual' && draft && draft.source === 'manual') {
      return { mode: 'manual', editable: true, total: draft.total_laps, plans: draft.plans, hasLive: false };
    }
    return {
      mode: 'covered', editable: false, covered: true, hasLive: false,
      total: draft ? draft.total_laps : PLACEHOLDER_TOTAL,
      plans: draft && Array.isArray(draft.plans) ? draft.plans : placeholderPlans(),
      placeholder: !draft
    };
  }

  function sanitizeSelection() {
    var view = computeView();
    if (!view.editable || !app.selected) { app.selected = null; return; }
    var plan = view.plans && view.plans[app.selected.planIndex];
    if (!plan || !Array.isArray(plan.pit_laps) || app.selected.stopIndex < 0 || app.selected.stopIndex >= plan.pit_laps.length) app.selected = null;
  }

  function sanitizeDialogs(view) {
    if (app.manualDialogOpen && view.mode !== 'manual' && view.mode !== 'covered') {
      app.manualDialogOpen = false; app.forceFormOpen = false; app.forceError = '';
    }
    if (view.mode !== 'covered' && !app.manualDialogOpen && app.forceFormOpen) {
      // 例如轮询期间遥测到达：自动解除强制输入层
      app.forceFormOpen = false; app.forceError = '';
    }
  }

  function isCoverShown(view) { return view.mode === 'covered' || app.manualDialogOpen; }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：入口
  // ══════════════════════════════════════════════════════════════════════════
  function render() {
    var active = document.activeElement;
    var focusKey = active && active.getAttribute ? active.getAttribute('data-focus-key') : null;
    renderBoot();
    if (app.loadStatus !== 'ready' || !app.state) {
      els.stage.hidden = true;
      updateSrcChip(null);
      return;
    }
    els.stage.hidden = false;
    var view = computeView();
    sanitizeSelection();
    sanitizeDialogs(view);
    renderTop(view);
    renderBanner(view);
    renderWbTop(view);
    renderPlans(view);
    renderWbFoot(view);
    renderCover(view);
    restoreFocus(focusKey);
  }

  function restoreFocus(key) {
    if (!key) return;
    var target = document.querySelector('[data-focus-key="' + key + '"]');
    if (target && !target.disabled && typeof target.focus === 'function') {
      try { target.focus({ preventScroll: true }); } catch (err) { target.focus(); }
    }
  }

  function renderBoot() {
    if (app.loadStatus === 'ready') {
      els.bootState.hidden = true;
      clear(els.bootState);
      return;
    }
    els.bootState.hidden = false;
    clear(els.bootState);
    if (app.loadStatus === 'error') {
      var emblem = el('span', 'state-emblem state-emblem--error');
      emblem.setAttribute('aria-hidden', 'true');
      els.bootState.appendChild(emblem);
      els.bootState.appendChild(el('div', 'boot-title', '无法读取比赛策略状态'));
      els.bootState.appendChild(el('div', 'boot-text', app.loadError || '本地策略服务暂时不可用'));
      var retry = el('button', 'btn btn--ghost', '重试');
      retry.type = 'button';
      retry.addEventListener('click', loadState);
      els.bootState.appendChild(retry);
      return;
    }
    els.bootState.appendChild(el('span', 'spinner'));
    els.bootState.appendChild(el('div', 'boot-text', '正在读取比赛策略状态…'));
  }

  function updateSrcChip(view) {
    var mode = view ? view.mode : 'loading';
    var map = {
      live: ['live', '实时正赛遥测'],
      manual: ['manual', '手动设置模式'],
      revision: ['revision', '冲突修订中'],
      locked: ['locked', view && view.saved && view.saved.source === 'manual' ? '已保存策略 · 手动来源' : '已保存策略 · 实时遥测来源'],
      covered: ['covered', '等待正赛遥测'],
      loading: ['covered', '正在读取…']
    };
    var spec = map[mode] || map.loading;
    els.srcChip.className = 'src-chip src-chip--' + spec[0];
    els.srcText.textContent = spec[1];
  }

  function renderTop(view) {
    updateSrcChip(view);
    if (view.saved) {
      els.activeChip.hidden = false;
      els.activeChip.textContent = (view.mode === 'revision' ? '生效中（旧策略）· Plan ' : '当前计划 · Plan ') + view.saved.active_plan;
    } else {
      els.activeChip.hidden = true;
      els.activeChip.textContent = '';
    }
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：横幅（冲突 / 修订 / 操作错误）
  // ══════════════════════════════════════════════════════════════════════════
  function renderBanner(view) {
    var host = els.bannerHost;
    clear(host);
    if (view.mode === 'locked' && view.conflict) {
      var conflict = view.conflict;
      var saved = view.saved;
      var wrap = el('div', 'conflict-banner conflict-banner--locked');
      wrap.setAttribute('role', 'alert');
      wrap.appendChild(el('span', 'cb-icon', '!')).setAttribute('aria-hidden', 'true');
      var copy = el('div', 'cb-copy');
      copy.appendChild(el('div', 'cb-kicker', 'STRATEGY CONFLICT · 圈数冲突'));
      var sourceName = saved.source === 'manual' ? '手动策略' : '已保存策略';
      copy.appendChild(el('h2', '', sourceName + '总圈数 ' + conflict.saved_total_laps + ' / 实时遥测 ' + conflict.live_total_laps + ' 不一致'));
      var p = el('p');
      p.appendChild(el('strong', '', '当前继续按原策略（' + saved.total_laps + ' 圈，已锁定）执行'));
      p.appendChild(document.createTextNode('，已保存的计划与圈数不会被自动修改。点击“重新修改策略”进入修订；不修改则继续按原本策略执行。'));
      copy.appendChild(p);
      wrap.appendChild(copy);
      var actions = el('div', 'cb-actions');
      var revise = el('button', 'btn btn--amber', '重新修改策略');
      revise.type = 'button';
      revise.setAttribute('data-focus-key', 'revise-btn');
      revise.disabled = app.actionBusy || app.saving;
      revise.addEventListener('click', onRequestRevision);
      actions.appendChild(revise);
      var keep = el('button', 'btn btn--ghost', '保持原策略');
      keep.type = 'button';
      keep.setAttribute('data-focus-key', 'keep-btn');
      keep.disabled = app.actionBusy || app.saving;
      keep.addEventListener('click', function () { onCancelRevision('保持原策略：继续按原本已保存策略执行'); });
      actions.appendChild(keep);
      wrap.appendChild(actions);
      host.appendChild(wrap);
    } else if (view.mode === 'revision') {
      var rev = el('div', 'conflict-banner conflict-banner--revision' + (view.hasLive ? '' : ' is-interrupted'));
      rev.setAttribute('role', 'status');
      rev.appendChild(el('span', 'cb-icon', view.hasLive ? '✎' : '!')).setAttribute('aria-hidden', 'true');
      var revCopy = el('div', 'cb-copy');
      revCopy.appendChild(el('div', 'cb-kicker', view.hasLive ? 'REVISION MODE · 修订中' : 'LIVE TELEMETRY LOST · 遥测中断'));
      revCopy.appendChild(el('h2', '', view.hasLive ? '正在修订 · 原策略仍然生效' : '实时遥测暂时中断 · 原策略仍然生效'));
      var rp = el('p');
      if (view.hasLive) {
        rp.appendChild(el('strong', '', '原策略（' + view.saved.total_laps + ' 圈）继续执行'));
        rp.appendChild(document.createTextNode('；实时遥测为 ' + view.conflict.live_total_laps + ' 圈。旧边界若超出新总圈数会保留为不合法状态，请调整后再保存修订；保存成功前旧策略不会被替换。'));
      } else {
        rp.appendChild(el('strong', '', '原策略（' + view.saved.total_laps + ' 圈）继续执行'));
        rp.appendChild(document.createTextNode('。实时遥测恢复后才能保存修订；也可以先取消修订，等待遥测恢复后重新进入。'));
      }
      revCopy.appendChild(rp);
      rev.appendChild(revCopy);
      host.appendChild(rev);
    }
    if (app.errors.global) {
      var bar = el('div', 'op-error');
      bar.setAttribute('role', 'alert');
      bar.appendChild(el('span', 'op-error-icon', '!')).setAttribute('aria-hidden', 'true');
      bar.appendChild(el('span', '', app.errors.global));
      host.appendChild(bar);
    }
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：工作台顶栏
  // ══════════════════════════════════════════════════════════════════════════
  function actionButton(label, className, focusKey, handler, disabled, title) {
    var btn = el('button', 'btn ' + className, label);
    btn.type = 'button';
    if (focusKey) btn.setAttribute('data-focus-key', focusKey);
    if (title) btn.title = title;
    btn.disabled = !!disabled;
    if (handler && !disabled) btn.addEventListener('click', handler);
    return btn;
  }

  function renderWbTop(view) {
    var host = els.wbTop;
    clear(host);
    var plate = el('div', 'total-plate');
    var rail = el('span', 'total-rail');
    rail.setAttribute('aria-hidden', 'true');
    plate.appendChild(rail);
    var main = el('div', 'total-main');
    var labelText, subText, noteText;
    var showNumber = view.total;
    if (view.mode === 'live') {
      labelText = 'RACE DISTANCE · 实时总圈数';
      subText = '实时正赛遥测';
      noteText = '总圈数由遥测决定，只读';
    } else if (view.mode === 'manual') {
      labelText = 'RACE DISTANCE · 手动总圈数';
      subText = '手动设置模式';
      noteText = '无实时正赛遥测 · 2–999 圈由玩家输入';
    } else if (view.mode === 'revision') {
      labelText = 'REVISION DISTANCE · 修订总圈数';
      subText = '实时遥测约束';
      noteText = '修订期间不可手动修改总圈数';
    } else if (view.mode === 'locked') {
      labelText = 'SAVED STRATEGY · 已保存总圈数';
      subText = view.saved.source === 'manual' ? '手动设置来源 · 已锁定' : '实时遥测来源 · 已锁定';
      noteText = view.hasLive ? '实时正赛遥测在线' : '当前无实时正赛遥测（已保存策略仍生效）';
    } else {
      labelText = view.placeholder ? 'RACE DISTANCE · 占位示意' : 'RACE DISTANCE · 待命草稿';
      subText = view.placeholder ? '等待正赛遥测' : '等待正赛遥测 · 暂不可编辑';
      noteText = view.placeholder ? '58 圈仅为显示占位，并非实测值' : '下方草稿被遮挡，进入正赛或强制设置后恢复';
      plate.classList.add('total-plate--placeholder');
    }
    main.appendChild(el('span', 'total-label', labelText));
    var line = el('div', 'total-line');
    line.appendChild(el('b', 'total-num', String(showNumber)));
    line.appendChild(el('span', 'total-unit', '圈'));
    main.appendChild(line);
    plate.appendChild(main);
    var side = el('div', 'total-side');
    side.appendChild(el('span', 'total-sub', subText));
    side.appendChild(el('span', 'total-note', noteText));
    plate.appendChild(side);
    host.appendChild(plate);

    var actions = el('div', 'wb-actions');
    if (view.mode === 'live' || view.mode === 'manual' || view.mode === 'revision') {
      var atLimit = view.plans.length >= MAX_PLANS;
      if (view.mode === 'manual') {
        actions.appendChild(actionButton('重新设置总圈数', 'btn--ghost', 'manual-reset-btn', function () { openManualDialog(view); }, app.forceBusy, '重新输入总圈数并重置默认草稿'));
      }
      actions.appendChild(actionButton('添加计划', 'btn--ghost btn--plus', 'add-plan-btn', function () { onAddPlan(); }, atLimit, atLimit ? '最多 4 个计划' : '添加一个新计划（最多 4 个）'));
      if (view.mode === 'revision') {
        actions.appendChild(actionButton('取消修订', 'btn--ghost', 'cancel-rev-btn', function () { onCancelRevision('已取消修订，继续按原策略执行'); }, app.actionBusy || app.saving, '丢弃修订草稿，继续使用原策略'));
        var saveRevTitle = view.hasLive ? '校验并保存修订（成功后替换旧策略）' : '实时遥测中断，恢复后才能保存修订';
        actions.appendChild(actionButton(app.saving ? '正在保存…' : '保存修订', 'btn--orange', 'save-rev-btn', onSave, app.saving || app.actionBusy || !view.hasLive, saveRevTitle));
      } else {
        actions.appendChild(actionButton(app.saving ? '正在保存…' : '保存并锁定', 'btn--orange', 'save-btn', onSave, app.saving || app.actionBusy, '保存并锁定整份策略后才会对 AI 生效'));
      }
    } else if (view.mode === 'locked') {
      var lock = el('span', 'lock-badge');
      lock.appendChild(svgIcon('lock'));
      lock.appendChild(el('span', '', '已保存并锁定'));
      actions.appendChild(lock);
      var cur = el('span', 'current-badge');
      cur.appendChild(document.createTextNode('当前计划'));
      var b = el('b', '', 'PLAN ' + view.saved.active_plan);
      cur.appendChild(b);
      actions.appendChild(cur);
      var stamp = formatClock(view.saved.saved_at);
      if (stamp) actions.appendChild(el('span', 'saved-stamp', '保存于 ' + stamp));
    } else {
      // 遮罩下仍绘制完整操作条，但全部停用（下层 inert，不可聚焦）
      actions.appendChild(actionButton('添加计划', 'btn--ghost btn--plus', 'add-plan-btn', null, true));
      actions.appendChild(actionButton('保存并锁定', 'btn--orange', 'save-btn', null, true));
    }
    host.appendChild(actions);
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：计划列表
  // ══════════════════════════════════════════════════════════════════════════
  function renderPlans(view) {
    var host = els.plansHost;
    clear(host);
    var plans = Array.isArray(view.plans) ? view.plans : [];
    if (!plans.length) {
      host.appendChild(el('div', 'plan-repair', '没有可显示的计划。'));
      return;
    }
    var cards = [];
    plans.forEach(function (plan, index) {
      var card = buildPlanCard(view, plan, index);
      host.appendChild(card);
      cards.push(card);
    });
    // 所有卡片进入文档后测量色块真实宽度，把进站标记对到接缝上
    cards.forEach(function (card) {
      var track = card.querySelector('.track');
      if (track) layoutTrack(track);
    });
  }

  function layoutTrack(track) {
    var stints = track.querySelectorAll('.stint');
    if (!stints.length) return;
    track.style.minWidth = '100%';
    var trackRect = track.getBoundingClientRect();
    var lastRect = stints[stints.length - 1].getBoundingClientRect();
    var needed = Math.ceil(lastRect.right - trackRect.left);
    if (needed > track.clientWidth + 0.5) track.style.minWidth = needed + 'px';
    // 重新读取最终位置
    trackRect = track.getBoundingClientRect();
    var handles = track.querySelectorAll('.pit-handle');
    for (var i = 0; i < handles.length && i < stints.length; i += 1) {
      var rect = stints[i].getBoundingClientRect();
      handles[i].style.left = (rect.right - trackRect.left).toFixed(1) + 'px';
    }
  }

  function layoutAllTracks() {
    if (!els.plansHost) return;
    var tracks = els.plansHost.querySelectorAll('.track');
    for (var i = 0; i < tracks.length; i += 1) layoutTrack(tracks[i]);
  }

  function buildSummary(plan, total) {
    var summary = el('div', 'plan-summary');
    var pits = Array.isArray(plan.pit_laps) ? plan.pit_laps : [];
    summary.appendChild(el('span', 'summary-stops', pits.length + ' 停'));
    summary.appendChild(el('span', 'summary-sep', '·')).setAttribute('aria-hidden', 'true');
    var chain = el('span', 'summary-chain');
    var comps = Array.isArray(plan.compounds) ? plan.compounds : [];
    comps.forEach(function (c, i) {
      var norm = String(c).toUpperCase();
      if (COMPOUNDS.indexOf(norm) < 0) norm = 'MEDIUM';
      if (i > 0) {
        var arrow = el('span', 'summary-arrow', '→');
        arrow.setAttribute('aria-hidden', 'true');
        chain.appendChild(arrow);
      }
      var comp = el('span', 'summary-comp');
      comp.appendChild(el('span', 'summary-dot summary-dot--' + norm));
      comp.appendChild(el('span', '', norm));
      chain.appendChild(comp);
    });
    summary.appendChild(chain);
    summary.appendChild(el('span', 'summary-sep', '·')).setAttribute('aria-hidden', 'true');
    summary.appendChild(el('span', 'summary-total', '共 ' + total + ' 圈'));
    return summary;
  }

  function buildPlanCard(view, rawPlan, planIndex) {
    var id = planLetter(planIndex);
    var canEdit = !!view.editable;
    var total = view.total;
    var plan = normalizePlansForSend([rawPlan])[0];
    plan.id = id;
    var strictErrors = validateSinglePlan(total, rawPlan, planIndex);
    var isValid = strictErrors.length === 0;
    var activePlan = (view.mode === 'locked' || view.mode === 'revision') && view.saved ? view.saved.active_plan : null;
    var isCurrent = activePlan === id;

    var card = el('article', 'plan-card' + (isCurrent ? ' is-current' : '') + (!isValid ? ' is-invalid' : '') + (!canEdit ? ' is-readonly' : ''));
    card.setAttribute('data-plan-index', String(planIndex));
    card.setAttribute('data-plan-id', id);
    card.setAttribute('aria-label', 'Plan ' + id);

    // ── 头部：PLAN 号码牌 + 摘要 + 停站控件 ──
    var head = el('div', 'plan-head');
    var ident = el('span', 'plan-ident');
    ident.setAttribute('aria-hidden', 'true');
    ident.appendChild(el('span', 'plan-kicker', 'PLAN'));
    ident.appendChild(el('span', 'plan-letter', id));
    head.appendChild(ident);

    var info = el('div', 'plan-info');
    var titleRow = el('div', 'plan-title-row');
    titleRow.appendChild(el('span', 'plan-title', 'Plan ' + id));
    if (isCurrent) {
      if (view.mode === 'revision') {
        var cb = el('span', 'cur-badge cur-badge--live', '当前计划 · 旧策略生效中');
        titleRow.appendChild(cb);
      } else {
        var cb2 = el('span', 'cur-badge', '当前计划');
        titleRow.appendChild(cb2);
      }
    }
    info.appendChild(titleRow);
    info.appendChild(buildSummary(plan, total));
    head.appendChild(info);

    var controls = el('div', 'plan-controls');
    var pits = plan.pit_laps;
    var stops = pits.length;
    var maxStopsAllowed = Math.min(MAX_STOPS, total - 1);
    var showStepper = canEdit || view.mode === 'covered';
    if (showStepper) {
      var stepper = el('div', 'stepper');
      stepper.setAttribute('role', 'group');
      stepper.setAttribute('aria-label', 'Plan ' + id + ' 停站数');
      var decDisabled = !canEdit || stops <= MIN_STOPS;
      var incDisabled = !canEdit || stops >= maxStopsAllowed;
      var dec = el('button', 'step-btn', '−');
      dec.type = 'button';
      dec.setAttribute('data-focus-key', 'step-dec-' + planIndex);
      dec.setAttribute('aria-label', '减少 Plan ' + id + ' 的停站数（当前 ' + stops + ' 停）');
      dec.title = '减少停站数';
      dec.disabled = decDisabled;
      if (!decDisabled) dec.addEventListener('click', function () { changeStops(planIndex, stops - 1); });
      var val = el('span', 'step-val');
      val.appendChild(el('b', '', String(stops)));
      val.appendChild(document.createTextNode('停'));
      var inc = el('button', 'step-btn', '+');
      inc.type = 'button';
      inc.setAttribute('data-focus-key', 'step-inc-' + planIndex);
      inc.setAttribute('aria-label', '增加 Plan ' + id + ' 的停站数（当前 ' + stops + ' 停）');
      inc.title = stops >= MAX_STOPS ? '最多 4 次进站' : (stops >= maxStopsAllowed ? ('总圈数 ' + total + ' 圈最多安排 ' + maxStopsAllowed + ' 次进站') : '增加停站数');
      inc.disabled = incDisabled;
      if (!incDisabled) inc.addEventListener('click', function () { changeStops(planIndex, stops + 1); });
      stepper.appendChild(dec);
      stepper.appendChild(val);
      stepper.appendChild(inc);
      controls.appendChild(stepper);
    } else {
      controls.appendChild(el('span', 'stop-readout', stops + ' 次进站'));
    }
    if (canEdit && (view.plans.length > 1)) {
      var del = el('button', 'plan-del', '删除');
      del.type = 'button';
      del.setAttribute('data-focus-key', 'del-plan-' + planIndex);
      del.setAttribute('aria-label', '删除 Plan ' + id);
      del.title = '删除此计划（至少保留 1 个计划）';
      del.addEventListener('click', function () { onRemovePlan(planIndex); });
      controls.appendChild(del);
    }
    head.appendChild(controls);
    card.appendChild(head);

    // ── 主体：色块轨道 或 非法计划修复面板 ──
    var body = el('div', 'plan-body');
    if (!isValid && canEdit) {
      var repair = el('div', 'plan-repair');
      repair.setAttribute('role', 'alert');
      repair.appendChild(el('span', 'repair-icon', '!')).setAttribute('aria-hidden', 'true');
      var rc = el('div', 'repair-copy');
      rc.appendChild(el('div', 'repair-title', 'Plan ' + id + ' 在当前总圈数下不合法，旧边界已原样保留，需调整后才能保存'));
      rc.appendChild(el('div', 'repair-list', strictErrors[0]));
      repair.appendChild(rc);
      var resetBtn = el('button', 'repair-btn', '重置为默认边界');
      resetBtn.type = 'button';
      resetBtn.setAttribute('data-focus-key', 'repair-' + planIndex);
      resetBtn.setAttribute('aria-label', '把 Plan ' + id + ' 重置为合法的默认边界');
      resetBtn.addEventListener('click', function () { resetPlanToDefault(planIndex); });
      repair.appendChild(resetBtn);
      body.appendChild(repair);
    } else {
      body.appendChild(buildTrack(view, plan, planIndex, canEdit));
    }
    card.appendChild(body);

    // ── 底部：只读摘要 / 选中精确输入 / 提示 ──
    var foot = el('div', 'plan-foot');
    var selectedHere = app.selected && app.selected.planIndex === planIndex && app.selected.stopIndex >= 0 && app.selected.stopIndex < stops;
    if (canEdit && isValid) {
      if (selectedHere) {
        foot.appendChild(buildPitInput(view, plan, planIndex, app.selected.stopIndex));
      } else {
        var hint = el('div', 'foot-hint');
        hint.appendChild(el('span', 'kbd', '点击'));
        hint.appendChild(el('span', '', '蓝色进站标记可输入精确圈数'));
        var dot = el('span', '', '·');
        dot.setAttribute('aria-hidden', 'true');
        hint.appendChild(dot);
        hint.appendChild(el('span', 'kbd', '← →'));
        hint.appendChild(el('span', '', '微调 1 圈'));
        var dot2 = el('span', '', '·');
        dot2.setAttribute('aria-hidden', 'true');
        hint.appendChild(dot2);
        hint.appendChild(el('span', '', '按住竖线拖动亦可将边界吸附到整数圈'));
        foot.appendChild(hint);
      }
    } else if (!canEdit) {
      var stat = el('div', 'foot-static');
      if (isValid) {
        var parts = pits.map(function (k, i) { return '第 ' + k + ' 圈结束（第 ' + (i + 1) + ' 次）'; });
        stat.appendChild(document.createTextNode('进站边界：'));
        stat.appendChild(el('b', '', String(pits[0])));
        if (parts.length > 1) stat.appendChild(document.createTextNode(' … '));
        stat.appendChild(document.createTextNode(' 共 ' + stops + ' 次 · 每次进站后进入下一 stint，段宽按圈数比例显示'));
        stat.title = '第 k 圈结束后进站：' + parts.join('；');
      } else {
        stat.textContent = '该计划数据不合法：' + strictErrors[0];
      }
      foot.appendChild(stat);
    }
    card.appendChild(foot);

    // ── 错误消息（本地输入校验 / 服务端返回） ──
    var message = app.errors.plans[planIndex] || '';
    if (!message && canEdit && !isValid) message = strictErrors[0];
    if (message) card.appendChild(buildPlanMessage(message));
    return card;
  }

  function buildPlanMessage(message) {
    var msg = el('div', 'plan-msg');
    msg.setAttribute('role', 'alert');
    msg.appendChild(el('span', 'plan-msg-icon', '!')).setAttribute('aria-hidden', 'true');
    msg.appendChild(el('span', '', message));
    return msg;
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：轮胎色块 + 进站标记
  // ══════════════════════════════════════════════════════════════════════════
  function buildTrack(view, plan, planIndex, canEdit) {
    var total = view.total;
    var pits = plan.pit_laps;
    var ranges = stintRanges(total, pits);
    var scroll = el('div', 'track-scroll');
    var track = el('div', 'track');
    track.setAttribute('role', 'group');
    track.setAttribute('aria-label', 'Plan ' + plan.id + ' 轮胎与进站条');

    ranges.forEach(function (range, stintIndex) {
      var compound = plan.compounds[stintIndex] || 'MEDIUM';
      var cn = COMPOUND_LABELS[compound] || '';
      var node = el(canEdit ? 'button' : 'div', 'stint stint--' + compound + (canEdit ? '' : ' stint--readonly'));
      node.style.flexGrow = String(Math.max(1, range.laps));
      node.style.flexBasis = '0%';
      var compLine = el('span', 'stint-compound', compound);
      var metaLine = el('span', 'stint-meta');
      metaLine.appendChild(el('b', '', String(range.laps)));
      metaLine.appendChild(document.createTextNode(' 圈'));
      metaLine.appendChild(el('span', 'stint-cn', '· ' + cn));
      node.appendChild(compLine);
      node.appendChild(metaLine);
      if (canEdit) {
        node.type = 'button';
        node.setAttribute('data-focus-key', 'stint-' + planIndex + '-' + stintIndex);
        node.setAttribute('aria-label', 'Plan ' + plan.id + ' 第 ' + (stintIndex + 1) + ' 段：' + compound + ' ' + cn + '，' + range.laps + ' 圈（第 ' + range.start + '–' + range.end + ' 圈）。点击或按回车、空格切换轮胎配方，下一档为 ' + cycleCompound(compound) + '');
        node.title = compound + ' ' + cn + ' · 点击切换为 ' + cycleCompound(compound);
        node.addEventListener('click', function () { onCycleCompound(planIndex, stintIndex); });
      } else {
        node.setAttribute('aria-hidden', 'false');
      }
      track.appendChild(node);
    });

    pits.forEach(function (k, stopIndex) {
      var limits = boundaryLimits(total, pits, stopIndex);
      var selected = !!(app.selected && app.selected.planIndex === planIndex && app.selected.stopIndex === stopIndex);
      var handle = el('button', 'pit-handle' + (selected ? ' is-selected' : '') + (canEdit ? '' : ' is-disabled'));
      handle.type = 'button';
      handle.setAttribute('data-focus-key', 'handle-' + planIndex + '-' + stopIndex);
      handle.setAttribute('aria-label', 'Plan ' + plan.id + ' 第 ' + (stopIndex + 1) + ' 次进站：第 ' + k + ' 圈结束后进站（合法范围 ' + limits.min + '–' + limits.max + ' 圈）。可用方向键微调，或拖动竖线');
      handle.setAttribute('aria-pressed', selected ? 'true' : 'false');
      handle.title = '进站标记：第 ' + k + ' 圈结束后进站（拖动或方向键调整，范围 ' + limits.min + '–' + limits.max + ' 圈）';
      handle.appendChild(el('span', 'pit-line')).setAttribute('aria-hidden', 'true');
      if (canEdit) {
        bindHandleEvents(handle, planIndex, stopIndex, plan, limits, total);
      } else {
        handle.disabled = true;
        handle.tabIndex = -1;
      }
      track.appendChild(handle);
    });

    scroll.appendChild(track);
    return scroll;
  }

  function createDragTip(track) {
    var tip = el('div', 'drag-tip');
    tip.setAttribute('aria-hidden', 'true');
    track.appendChild(tip);
    return tip;
  }

  function bindHandleEvents(handle, planIndex, stopIndex, plan, limits, total) {
    handle.addEventListener('pointerdown', function (ev) {
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      if (!limits || limits.max < limits.min) return;
      var track = handle.parentElement;
      if (!track) return;
      ev.preventDefault();
      try { handle.setPointerCapture(ev.pointerId); } catch (err) { /* 某些触控回退到冒泡事件 */ }
      try { handle.focus({ preventScroll: true }); } catch (err2) { handle.focus(); }
      app.dragging = {
        pointerId: ev.pointerId, startX: ev.clientX, moved: false, handle: handle, track: track,
        planIndex: planIndex, stopIndex: stopIndex, total: total, limits: limits,
        original: plan.pit_laps[stopIndex], target: plan.pit_laps[stopIndex], tip: null, plan: plan
      };
    });
    handle.addEventListener('pointermove', function (ev) {
      var drag = app.dragging;
      if (!drag || drag.handle !== handle || drag.pointerId !== ev.pointerId) return;
      ev.preventDefault();
      if (!drag.moved) {
        if (Math.abs(ev.clientX - drag.startX) < 4) return;
        drag.moved = true;
        handle.classList.add('is-dragging');
        drag.track.classList.add('is-dragging');
        drag.tip = createDragTip(drag.track);
        drag.tip.textContent = '第 ' + drag.target + ' 圈结束后进站';
      }
      var rect = drag.track.getBoundingClientRect();
      if (rect.width <= 0) return;
      var rawLap = Math.round(((ev.clientX - rect.left) / rect.width) * drag.total);
      var lap = clampBoundary(rawLap, drag.limits.min, drag.limits.max);
      drag.target = lap;
      var loX = (drag.limits.min / drag.total) * rect.width;
      var hiX = (drag.limits.max / drag.total) * rect.width;
      var x = Math.min(Math.max(ev.clientX - rect.left, loX), hiX);
      handle.style.left = x.toFixed(1) + 'px';
      if (drag.tip) {
        drag.tip.textContent = '第 ' + lap + ' 圈结束后进站';
        drag.tip.style.left = Math.min(Math.max(x, 46), Math.max(46, rect.width - 46)).toFixed(1) + 'px';
      }
    });
    function finish(ev, cancelled) {
      var drag = app.dragging;
      if (!drag || drag.handle !== handle) return;
      if (ev && typeof ev.pointerId === 'number' && drag.pointerId !== undefined && ev.pointerId !== drag.pointerId) return;
      app.dragging = null;
      try { handle.releasePointerCapture(drag.pointerId); } catch (err) { /* 忽略 */ }
      if (drag.tip && drag.tip.parentNode) drag.tip.parentNode.removeChild(drag.tip);
      handle.classList.remove('is-dragging');
      drag.track.classList.remove('is-dragging');
      if (cancelled) { render(); return; }
      if (drag.moved) {
        if (drag.target !== drag.original) {
          app.selected = { planIndex: drag.planIndex, stopIndex: drag.stopIndex };
          app.errors = { plans: {}, global: '' };
          chooseBoundary(drag.planIndex, drag.stopIndex, drag.target);
        } else {
          render();
        }
      } else {
        // 未移动：视为点击 → 选中该蓝线，右侧出现精确圈数输入
        app.selected = { planIndex: drag.planIndex, stopIndex: drag.stopIndex };
        app.errors = { plans: {}, global: '' };
        render();
      }
    }
    handle.addEventListener('pointerup', function (ev) { finish(ev, false); });
    handle.addEventListener('pointercancel', function (ev) { finish(ev, true); });
    handle.addEventListener('lostpointercapture', function (ev) {
      if (app.dragging && app.dragging.handle === handle) finish(ev, true);
    });
    // 键盘：Enter / Space 由原生 button 触发 click（detail === 0）→ 选中；方向键微调 1 圈
    handle.addEventListener('click', function (ev) {
      if (ev.detail === 0) {
        ev.preventDefault();
        app.selected = { planIndex: planIndex, stopIndex: stopIndex };
        render();
      }
    });
    handle.addEventListener('keydown', function (ev) {
      if (app.dragging) return;
      var delta = 0;
      if (ev.key === 'ArrowLeft' || ev.key === 'ArrowDown') delta = -1;
      else if (ev.key === 'ArrowRight' || ev.key === 'ArrowUp') delta = 1;
      if (!delta) return;
      ev.preventDefault();
      var current = Number(plan.pit_laps[stopIndex]);
      var next = clampBoundary(current + delta, limits.min, limits.max);
      app.selected = { planIndex: planIndex, stopIndex: stopIndex };
      if (next !== current) {
        app.errors = { plans: {}, global: '' };
        chooseBoundary(planIndex, stopIndex, next);
      }
    });
  }

  // 精确圈数输入（选中蓝线后出现在卡片右侧）
  function parsePitInput(raw, limits) {
    var text = String(raw === null || raw === undefined ? '' : raw).trim();
    if (!/^\d+$/.test(text)) {
      return { ok: false, message: '请输入整数圈数（' + limits.min + '–' + limits.max + ' 圈），不能留空或输入小数、负数、字母。' };
    }
    var n = Number(text);
    if (!isFinite(n) || Math.floor(n) !== n || n < limits.min || n > limits.max) {
      return { ok: false, message: '圈数必须在 ' + limits.min + '–' + limits.max + ' 之间（受相邻进站与总圈数约束），本次输入未提交。' };
    }
    return { ok: true, value: n };
  }

  function buildPitInput(view, plan, planIndex, stopIndex) {
    var limits = boundaryLimits(view.total, plan.pit_laps, stopIndex);
    var current = Number(plan.pit_laps[stopIndex]);
    var box = el('div', 'pit-input-box');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'Plan ' + plan.id + ' 第 ' + (stopIndex + 1) + ' 次进站精确圈数');
    var label = el('span', 'pit-input-label');
    label.appendChild(document.createTextNode('Plan ' + plan.id + ' · 第 '));
    label.appendChild(el('b', '', String(stopIndex + 1)));
    label.appendChild(document.createTextNode(' 次进站：第'));
    box.appendChild(label);

    var dec = el('button', 'mini-btn', '−');
    dec.type = 'button';
    dec.setAttribute('data-focus-key', 'pit-dec-' + planIndex + '-' + stopIndex);
    dec.setAttribute('aria-label', 'Plan ' + plan.id + ' 第 ' + (stopIndex + 1) + ' 次进站圈数减 1');
    dec.title = '进站圈数减 1';
    dec.disabled = current <= limits.min;
    if (!dec.disabled) dec.addEventListener('click', function () { chooseBoundary(planIndex, stopIndex, current - 1, { focusKey: 'pit-input-' + planIndex + '-' + stopIndex }); });
    box.appendChild(dec);

    var input = el('input', 'pit-input');
    input.type = 'number';
    input.min = String(limits.min);
    input.max = String(limits.max);
    input.step = '1';
    input.value = String(current);
    input.setAttribute('inputmode', 'numeric');
    input.setAttribute('data-focus-key', 'pit-input-' + planIndex + '-' + stopIndex);
    input.setAttribute('aria-label', 'Plan ' + plan.id + ' 第 ' + (stopIndex + 1) + ' 次进站圈数（' + limits.min + '–' + limits.max + ' 圈）');
    input.setAttribute('aria-describedby', 'pit-hint-' + planIndex);
    box.appendChild(input);

    var inc = el('button', 'mini-btn', '+');
    inc.type = 'button';
    inc.setAttribute('data-focus-key', 'pit-inc-' + planIndex + '-' + stopIndex);
    inc.setAttribute('aria-label', 'Plan ' + plan.id + ' 第 ' + (stopIndex + 1) + ' 次进站圈数加 1');
    inc.title = '进站圈数加 1';
    inc.disabled = current >= limits.max;
    if (!inc.disabled) inc.addEventListener('click', function () { chooseBoundary(planIndex, stopIndex, current + 1, { focusKey: 'pit-input-' + planIndex + '-' + stopIndex }); });
    box.appendChild(inc);

    box.appendChild(el('span', 'pit-unit', '圈结束'));

    function commitInput() {
      // 非法：不提交、恢复最近合法值、在对应计划附近给出说明
      var parsed = parsePitInput(input.value, limits);
      if (!parsed.ok) {
        app.errors.plans[planIndex] = parsed.message;
        setPlanMessage(planIndex, parsed.message);
        input.value = String(current);
        input.setAttribute('aria-invalid', 'true');
        return;
      }
      if (parsed.value === current) {
        delete app.errors.plans[planIndex];
        setPlanMessage(planIndex, '');
        input.value = String(current);
        input.removeAttribute('aria-invalid');
        return;
      }
      input.dataset.done = '1';
      input.removeAttribute('aria-invalid');
      delete app.errors.plans[planIndex];
      app.selected = { planIndex: planIndex, stopIndex: stopIndex };
      chooseBoundary(planIndex, stopIndex, parsed.value, { focusKey: 'pit-input-' + planIndex + '-' + stopIndex });
    }

    input.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        commitInput();
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        input.value = String(current);
        input.removeAttribute('aria-invalid');
        delete app.errors.plans[planIndex];
        setPlanMessage(planIndex, '');
        input.blur();
      }
    });
    input.addEventListener('blur', function () {
      if (input.dataset.done === '1') return;
      commitInput();
    });
    input.addEventListener('focus', function () { try { input.select(); } catch (err) { /* 忽略 */ } });

    var hint = el('div', 'pit-input-hint');
    hint.id = 'pit-hint-' + planIndex;
    hint.textContent = '合法范围第 ' + limits.min + '–' + limits.max + ' 圈（相邻进站为 ' + (stopIndex > 0 ? ('第 ' + plan.pit_laps[stopIndex - 1] + ' 圈') : '起点') + ' 与 ' + (stopIndex < plan.pit_laps.length - 1 ? ('第 ' + plan.pit_laps[stopIndex + 1] + ' 圈') : ('第 ' + view.total + ' 圈')) + '）。按 Enter 或移开焦点提交，Esc 取消。';
    box.appendChild(hint);
    return box;
  }

  function setPlanMessage(planIndex, message) {
    var card = els.plansHost.querySelector('.plan-card[data-plan-index="' + planIndex + '"]');
    if (!card) return;
    var existing = card.querySelector('.plan-msg');
    if (!message) { if (existing && existing.parentNode) existing.parentNode.removeChild(existing); return; }
    if (existing) existing.parentNode.removeChild(existing);
    card.appendChild(buildPlanMessage(message));
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：图例与页脚
  // ══════════════════════════════════════════════════════════════════════════
  function renderWbFoot(view) {
    var host = els.wbFoot;
    clear(host);
    var legend = el('div', 'legend');
    legend.setAttribute('aria-label', '轮胎颜色图例');
    COMPOUNDS.forEach(function (c) {
      var item = el('span', 'legend-item');
      item.appendChild(el('span', 'legend-swatch legend-swatch--' + c));
      item.appendChild(el('span', '', c + ' ' + COMPOUND_LABELS[c]));
      legend.appendChild(item);
    });
    var pitItem = el('span', 'legend-item legend-pit');
    pitItem.appendChild(el('span', 'legend-pit-mark'));
    pitItem.appendChild(el('span', '', '蓝色竖线 = 进站边界'));
    legend.appendChild(pitItem);
    host.appendChild(legend);
    var note;
    if (view.mode === 'live') note = '草稿仅保存在本机，不会发送给 AI；只有“保存并锁定”后的计划才对 AI 生效。';
    else if (view.mode === 'manual') note = '手动来源 · 总圈数由玩家设置；草稿仅保存在本机，保存并锁定后才对 AI 生效。';
    else if (view.mode === 'revision') note = '修订草稿尚未生效；保存修订成功前，原已保存策略继续执行。';
    else if (view.mode === 'locked') note = '只读：整份策略已保存并锁定，本场不可再次编辑；当前计划由主 AI 按隐藏控制协议切换。';
    else note = '等待遥测：进入正赛或强制设置前，草稿不可编辑、不可保存。';
    host.appendChild(el('span', 'draft-note', note));
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  渲染：遮罩层（等待正赛 / 强制设置表单 / 手动模式重新设置）
  // ══════════════════════════════════════════════════════════════════════════
  function renderCover(view) {
    var layer = els.coverLayer;
    var show = isCoverShown(view);
    var covered = view.mode === 'covered';
    var dialogMode = app.manualDialogOpen && !covered;
    setInert(els.wbTop, show);
    setInert(els.board, show);
    setInert(els.wbFoot, show);
    if (!show) {
      layer.hidden = true;
      clear(layer);
      return;
    }
    layer.hidden = false;
    clear(layer);
    var panel = el('div', 'cover-panel');
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-labelledby', 'coverTitle');
    panel.appendChild(el('span', 'cover-eyebrow', dialogMode ? 'MANUAL DISTANCE SETUP' : 'LIVE RACE REQUIRED'));
    var icon = el('span', 'cover-icon');
    icon.setAttribute('aria-hidden', 'true');
    icon.appendChild(svgIcon('flag'));
    panel.appendChild(icon);
    var titleText = dialogMode ? '重新设置总圈数' : '目前尚未检测到正在进行正赛，请进入正赛';
    panel.appendChild(el('h2', 'cover-title', titleText)).id = 'coverTitle';
    panel.appendChild(el('p', 'cover-text', dialogMode
      ? '确认后将按新的总圈数重新生成默认草稿模板（Plan A · 1 停 · SOFT → MEDIUM），当前未保存的手动草稿会被替换。'
      : '进入正赛后，总圈数会自动从实时遥测载入并约束整份策略；也可以先离线赛前推演，通过强制设置模式手动输入本场总圈数。'));

    var formVisible = covered ? app.forceFormOpen : true;
    if (formVisible) {
      panel.appendChild(buildForceForm(dialogMode));
    } else {
      var actions = el('div', 'cover-actions');
      var force = el('button', 'btn btn--amber btn--lg', '强制设置模式');
      force.type = 'button';
      force.setAttribute('data-focus-key', 'force-btn');
      force.addEventListener('click', openForceForm);
      actions.appendChild(force);
      panel.appendChild(actions);
    }
    panel.appendChild(el('p', 'cover-hint', dialogMode
      ? '取消不会改动当前手动草稿；重新设置将以新输入的总圈数重置默认模板。'
      : (covered && !app.forceFormOpen ? '下方为默认草稿模板示意（58 圈为占位值）：强制设置或进入正赛后，才有可编辑的真实草稿。' : '输入 2–999 之间的整数总圈数；按 Enter 确认，Esc 取消回到遮罩。')));
    layer.appendChild(panel);
  }

  function setInert(node, flag) {
    if (!node) return;
    if (flag) { node.setAttribute('inert', ''); node.setAttribute('aria-hidden', 'true'); }
    else { node.removeAttribute('inert'); node.removeAttribute('aria-hidden'); }
  }

  function buildForceForm(dialogMode) {
    var form = el('div', 'force-form');
    var label = el('label', 'force-label', '手动输入总圈数（' + MIN_TOTAL_LAPS + '–' + MAX_TOTAL_LAPS + ' 的整数）');
    label.htmlFor = 'forceInput';
    form.appendChild(label);
    var row = el('div', 'force-row');
    var input = el('input', 'force-input');
    input.id = 'forceInput';
    input.type = 'text';
    input.setAttribute('inputmode', 'numeric');
    input.setAttribute('autocomplete', 'off');
    input.placeholder = '例如 58';
    input.maxLength = 6;
    input.value = app.forceValue || '';
    input.setAttribute('data-focus-key', 'force-input');
    input.setAttribute('aria-label', '手动输入总圈数（2–999 的整数）');
    input.setAttribute('aria-describedby', 'forceError');
    input.disabled = !!app.forceBusy;
    if (app.forceError) input.setAttribute('aria-invalid', 'true');
    var errEl = el('div', 'force-error');
    errEl.id = 'forceError';
    errEl.setAttribute('role', 'alert');
    if (app.forceError) errEl.textContent = app.forceError;
    input.addEventListener('input', function () {
      app.forceValue = input.value;
      if (app.forceError) {
        app.forceError = '';
        errEl.textContent = '';
        input.removeAttribute('aria-invalid');
      }
    });
    input.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') { ev.preventDefault(); submitManual(); }
      else if (ev.key === 'Escape') { ev.preventDefault(); cancelForce(); }
    });
    row.appendChild(input);
    row.appendChild(el('span', 'force-unit', '圈'));
    form.appendChild(row);
    form.appendChild(errEl);
    var actions = el('div', 'force-actions');
    var confirm = el('button', 'btn btn--amber', app.forceBusy ? '正在确认…' : '确认总圈数');
    confirm.type = 'button';
    confirm.setAttribute('data-focus-key', 'force-confirm');
    confirm.disabled = !!app.forceBusy;
    confirm.addEventListener('click', submitManual);
    actions.appendChild(confirm);
    var cancel = el('button', 'btn btn--ghost', '取消');
    cancel.type = 'button';
    cancel.setAttribute('data-focus-key', 'force-cancel');
    cancel.disabled = !!app.forceBusy;
    cancel.addEventListener('click', cancelForce);
    actions.appendChild(cancel);
    form.appendChild(actions);
    void dialogMode;
    return form;
  }

  function focusForceInput() {
    var input = document.getElementById('forceInput');
    if (input) { try { input.focus({ preventScroll: true }); input.select(); } catch (err) { input.focus(); } }
  }

  function openForceForm() {
    app.forceFormOpen = true;
    app.forceError = '';
    app.forceValue = '';
    render();
    focusForceInput();
  }

  function openManualDialog(view) {
    app.manualDialogOpen = true;
    app.forceFormOpen = true;
    app.forceError = '';
    app.forceValue = String(view.total);
    render();
    focusForceInput();
  }

  function cancelForce() {
    if (app.forceBusy) return;
    var wasDialog = app.manualDialogOpen;
    app.manualDialogOpen = false;
    app.forceFormOpen = false;
    app.forceError = '';
    app.forceValue = '';
    render();
    if (!wasDialog) {
      var btn = document.querySelector('[data-focus-key="force-btn"]');
      if (btn) { try { btn.focus({ preventScroll: true }); } catch (err) { btn.focus(); } }
    }
  }

  async function submitManual() {
    if (app.forceBusy) return;
    var raw = String(app.forceValue === null || app.forceValue === undefined ? '' : app.forceValue).trim();
    var n = null;
    if (/^\d{1,6}$/.test(raw)) n = Number(raw);
    if (n === null || !validateTotalLaps(n).ok) {
      app.forceError = TOTAL_LAPS_ERROR;
      render();
      focusForceInput();
      return;
    }
    app.forceBusy = true;
    app.forceError = '';
    render();
    try {
      var data = await api('POST', '/api/strategy/manual', { total_laps: n });
      app.state = data.state;
      app.forceBusy = false;
      app.forceFormOpen = false;
      app.manualDialogOpen = false;
      app.forceValue = '';
      app.forceError = '';
      app.selected = null;
      resetErrors();
      showToast('已进入手动设置模式（总圈数 ' + n + ' 圈）');
      render();
    } catch (err) {
      app.forceBusy = false;
      app.forceError = (err && err.message) ? err.message : '设置失败，请重试';
      render();
      focusForceInput();
    }
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  草稿同步（串行队列；本地乐观更新，失败则从服务器恢复）
  // ══════════════════════════════════════════════════════════════════════════
  function queueDraft(plans, options) {
    var view = computeView();
    if (!view.editable || !app.state || !app.state.draft) return;
    var clean = normalizePlansForSend(plans);
    app.state.draft.plans = clean;
    app.pendingDraft = { total: app.state.draft.total_laps, plans: clean };
    resetErrors();
    sanitizeSelection();
    render();
    flushDraft();
    void options;
  }

  async function flushDraft() {
    if (app.draftBusy) return;
    app.draftBusy = true;
    try {
      while (app.pendingDraft) {
        var job = app.pendingDraft;
        app.pendingDraft = null;
        try {
          var data = await api('POST', '/api/strategy/draft', { total_laps: job.total, plans: job.plans });
          if (!app.pendingDraft) {
            app.state = data.state;
            resetErrors();
            sanitizeSelection();
          }
        } catch (err) {
          app.pendingDraft = null;
          setServerError(err);
          try {
            var fresh = await api('GET', '/api/strategy');
            app.state = fresh.state;
            sanitizeSelection();
            sanitizeDialogs(computeView());
          } catch (err2) { /* 保留错误提示与旧界面；轮询稍后重试 */ }
          return;
        }
      }
    } finally {
      app.draftBusy = false;
      render();
      if (app.queuedSave) {
        app.queuedSave = false;
        if (!app.errors.global) onSave();
      }
    }
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  编辑动作（仅在可编辑视图下调用；每次生成完整的新 plans 并同步）
  // ══════════════════════════════════════════════════════════════════════════
  function changeStops(planIndex, newStops) {
    var view = computeView();
    if (!view.editable) return;
    var plans = clonePlans(view.plans);
    var plan = plans[planIndex];
    if (!plan) return;
    var resized;
    try {
      resized = resizePlan(plan, newStops, view.total);
    } catch (err) {
      app.errors = { plans: {}, global: err.message || '无法调整停站数' };
      render();
      return;
    }
    plan.compounds = resized.compounds;
    plan.pit_laps = resized.pit_laps;
    plan.id = planLetter(planIndex);
    if (app.selected && app.selected.planIndex === planIndex && app.selected.stopIndex >= plan.pit_laps.length) app.selected = null;
    queueDraft(plans);
  }

  function onCycleCompound(planIndex, stintIndex) {
    var view = computeView();
    if (!view.editable) return;
    var plans = clonePlans(view.plans);
    var plan = plans[planIndex];
    if (!plan || !Array.isArray(plan.compounds) || stintIndex < 0 || stintIndex >= plan.compounds.length) return;
    plan.compounds[stintIndex] = cycleCompound(plan.compounds[stintIndex]);
    queueDraft(plans);
  }

  function chooseBoundary(planIndex, stopIndex, value, options) {
    var view = computeView();
    if (!view.editable) return;
    var plans = clonePlans(view.plans);
    var plan = plans[planIndex];
    if (!plan || !Array.isArray(plan.pit_laps) || stopIndex < 0 || stopIndex >= plan.pit_laps.length) return;
    var limits = boundaryLimits(view.total, plan.pit_laps, stopIndex);
    var next = clampBoundary(value, limits.min, limits.max);
    if (next === Number(plan.pit_laps[stopIndex])) { render(); return; }
    plan.pit_laps[stopIndex] = next;
    plan.id = planLetter(planIndex);
    app.selected = { planIndex: planIndex, stopIndex: stopIndex };
    queueDraft(plans, options);
    if (options && options.focusKey) {
      // render() 在 queueDraft 中同步执行；记录待恢复焦点供下一次 render 使用
      var target = document.querySelector('[data-focus-key="' + options.focusKey + '"]');
      if (target && typeof target.focus === 'function') { try { target.focus({ preventScroll: true }); } catch (err) { target.focus(); } }
    }
  }

  function onAddPlan() {
    var view = computeView();
    if (!view.editable) return;
    var plans = clonePlans(view.plans);
    if (plans.length >= MAX_PLANS) return;
    var nextIndex = plans.length;
    plans.push({ id: planLetter(nextIndex), compounds: ['SOFT', 'MEDIUM'], pit_laps: defaultPitLaps(view.total, 1) });
    app.selected = null;
    queueDraft(plans);
  }

  function onRemovePlan(planIndex) {
    var view = computeView();
    if (!view.editable) return;
    var plans = clonePlans(view.plans);
    if (plans.length <= MIN_PLANS || planIndex < 0 || planIndex >= plans.length) return;
    plans.splice(planIndex, 1);
    plans.forEach(function (p, i) { p.id = planLetter(i); });
    app.selected = null;
    queueDraft(plans);
  }

  function resetPlanToDefault(planIndex) {
    var view = computeView();
    if (!view.editable) return;
    var plans = clonePlans(view.plans);
    var plan = plans[planIndex];
    if (!plan) return;
    var oldStops = Array.isArray(plan.pit_laps) ? plan.pit_laps.length : 1;
    var stops = Math.min(MAX_STOPS, Math.max(MIN_STOPS, oldStops), Math.max(1, view.total - 1));
    var compounds = fitCompounds((plan.compounds || []).map(function (c) { return COMPOUNDS.indexOf(String(c).toUpperCase()) >= 0 ? String(c).toUpperCase() : 'MEDIUM'; }), stops + 1);
    plan.compounds = compounds;
    plan.pit_laps = defaultPitLaps(view.total, stops);
    plan.id = planLetter(planIndex);
    app.selected = null;
    queueDraft(plans);
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  保存 / 修订 / 保持原策略
  // ══════════════════════════════════════════════════════════════════════════
  function mapValidationErrors(validation) {
    var byPlan = {};
    validation.errors.forEach(function (item) {
      if (item.planIndex >= 0 && byPlan[item.planIndex] === undefined) byPlan[item.planIndex] = item.message;
    });
    return byPlan;
  }

  async function onSave() {
    var view = computeView();
    if (!view.editable || app.saving || app.actionBusy) return;
    if (app.draftBusy || app.pendingDraft) {
      app.queuedSave = true;
      showToast('正在同步草稿，随后自动保存…');
      return;
    }
    var draft = app.state && app.state.draft;
    if (!draft) { resetErrors(); app.errors.global = '当前没有可保存的草稿'; render(); return; }
    var total = draft.total_laps;
    var plans = clonePlans(draft.plans);
    var validation = validatePlans(total, plans);
    if (!validation.ok) {
      app.errors = { plans: mapValidationErrors(validation), global: '无法保存：请先修正标记出的计划错误。' };
      render();
      return;
    }
    if (view.mode === 'revision' && !view.hasLive) {
      app.errors = { plans: {}, global: '实时正赛遥测已中断，恢复后才能保存修订。' };
      render();
      return;
    }
    app.saving = true;
    resetErrors();
    render();
    try {
      var data = await api('POST', '/api/strategy/save', { total_laps: total, plans: normalizePlansForSend(plans) });
      app.state = data.state;
      app.saving = false;
      app.queuedSave = false;
      app.selected = null;
      resetErrors();
      showToast(view.mode === 'revision' ? '修订策略已保存并生效（revision ' + data.state.saved.revision + '）' : '策略已保存并锁定，现已对 AI 生效');
      render();
    } catch (err) {
      app.saving = false;
      setServerError(err);
      if (err && (err.code === 'locked' || err.code === 'live_unavailable' || err.status === 409)) {
        try {
          var fresh = await api('GET', '/api/strategy');
          app.state = fresh.state;
          sanitizeSelection();
          sanitizeDialogs(computeView());
        } catch (err2) { /* 保留错误提示 */ }
      }
      render();
    }
  }

  async function onRequestRevision() {
    if (app.actionBusy || app.saving) return;
    app.actionBusy = true;
    resetErrors();
    render();
    try {
      var data = await api('POST', '/api/strategy/revision', {});
      app.state = data.state;
      app.actionBusy = false;
      app.selected = null;
      resetErrors();
      showToast('已进入修订编辑：原策略继续生效，保存修订后才切换');
      render();
    } catch (err) {
      app.actionBusy = false;
      setServerError(err);
      try {
        var fresh = await api('GET', '/api/strategy');
        app.state = fresh.state;
        sanitizeSelection();
        sanitizeDialogs(computeView());
      } catch (err2) { /* 保留错误提示 */ }
      render();
    }
  }

  async function onCancelRevision(toastText) {
    if (app.actionBusy || app.saving) return;
    app.actionBusy = true;
    resetErrors();
    render();
    try {
      var data = await api('POST', '/api/strategy/revision/cancel', {});
      app.state = data.state;
      app.actionBusy = false;
      app.selected = null;
      resetErrors();
      showToast(toastText || '已取消修订，继续按原策略执行');
      render();
    } catch (err) {
      app.actionBusy = false;
      setServerError(err);
      render();
    }
  }

  // ══════════════════════════════════════════════════════════════════════════
  //  加载与轮询
  // ══════════════════════════════════════════════════════════════════════════
  async function loadState() {
    app.loadStatus = 'loading';
    app.loadError = '';
    render();
    try {
      var data = await api('GET', '/api/strategy');
      app.state = data.state;
      app.loadStatus = 'ready';
      resetErrors();
      app.selected = null;
      render();
    } catch (err) {
      app.loadStatus = 'error';
      app.loadError = (err && err.message) ? err.message : '加载失败，请重试';
      render();
    }
  }

  async function poll() {
    if (document.hidden || app.polling || app.draftBusy || app.pendingDraft || app.saving || app.actionBusy || app.forceBusy || app.dragging) return;
    if (app.forceFormOpen || app.manualDialogOpen) return;
    if (app.loadStatus !== 'ready') return;
    var active = document.activeElement;
    if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.tagName === 'SELECT')) return;
    app.polling = true;
    try {
      var data = await api('GET', '/api/strategy');
      if (app.draftBusy || app.pendingDraft || app.saving || app.actionBusy || app.dragging || app.forceFormOpen || app.manualDialogOpen) return;
      if (JSON.stringify(data.state) === JSON.stringify(app.state)) return;
      app.state = data.state;
      resetErrors();
      sanitizeSelection();
      sanitizeDialogs(computeView());
      render();
    } catch (err) { /* 轮询失败保持当前界面，等待下一次或用户操作 */ }
    finally { app.polling = false; }
  }

  function init() {
    els.srcChip = document.getElementById('srcChip');
    els.srcText = document.getElementById('srcText');
    els.activeChip = document.getElementById('activeChip');
    els.bootState = document.getElementById('bootState');
    els.stage = document.getElementById('stage');
    els.bannerHost = document.getElementById('bannerHost');
    els.workbench = document.getElementById('workbench');
    els.wbTop = document.getElementById('wbTop');
    els.board = document.getElementById('board');
    els.plansHost = document.getElementById('plansHost');
    els.wbFoot = document.getElementById('wbFoot');
    els.coverLayer = document.getElementById('coverLayer');
    els.toast = document.getElementById('toast');
    if (!els.plansHost || !els.workbench) return;
    window.addEventListener('resize', function () { layoutAllTracks(); });
    setInterval(poll, 2500);
    loadState();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
