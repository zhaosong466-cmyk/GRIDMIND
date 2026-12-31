/* ============================================================================
 * GRIDMIND · history.js — 历史会话只读页
 * ────────────────────────────────────────────────────────────────────────────
 * 只调用 GET /api/history/sessions 与 GET /api/history/sessions/{id}。
 * 所有归档内容（车手名、赛道名、消息正文等）只经 textContent 写入 DOM；
 * 不使用 innerHTML / outerHTML / insertAdjacentHTML / eval。本页没有任何编辑、
 * 删除、发送或设置入口，也不读取或显示 API Key。
 *
 * 纯函数（供 Node 直接 require 做单元测试）挂在 module.exports；DOM 初始化
 * 只在存在 document 的浏览器环境执行。
 * ========================================================================== */
(function () {
  'use strict';

  var CATEGORY_LABELS = {
    practice: '练习赛',
    qualifying: '排位赛',
    sprint_qualifying: '冲刺排位赛',
    race: '正赛',
    time_trial: '计时赛',
    unknown: '未知会话'
  };
  var ARCHIVE_REASON_LABELS = {
    session_ended: '比赛结束',
    category_changed: '切换比赛阶段',
    new_session: '新会话',
    manual_reset: '手动重置对话'
  };
  var ROLE_LABELS = { user: '玩家', assistant: '工程师', system: '系统' };
  var ORIGIN_LABELS = { text: '文字', voice: '语音', proactive: '主动', fixed: '固定播报' };
  var KNOWN_GROUPS = ['practice', 'qualifying', 'sprint_qualifying', 'race', 'time_trial', 'unknown'];
  var REASON_GLYPHS = { manual_reset: '↺', session_ended: '', category_changed: '⇄', new_session: '+' };
  var WAVE_HEIGHTS = [10, 20, 34, 16, 42, 26, 12, 36, 56, 30, 18, 46, 24, 38, 14, 28, 10];

  // ────────────────────────────── 纯函数 ──────────────────────────────
  function pad2(n) { return (n < 10 ? '0' : '') + n; }

  function toDate(ts) {
    var n = Number(ts);
    if (!isFinite(n) || ts === null || ts === undefined || ts === '') return null;
    var d = new Date(n * 1000);
    if (isNaN(d.getTime())) return null;
    return d;
  }

  /** 本地时间 YYYY-MM-DD HH:MM:SS；无效时间显示“—”（不编造）。 */
  function fmtDateTime(ts) {
    var d = toDate(ts);
    if (!d) return '—';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) +
      ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  /** 本地时钟 HH:MM:SS（消息时间戳）。 */
  function fmtClock(ts) {
    var d = toDate(ts);
    if (!d) return '—';
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function textOrEmpty(value) {
    return typeof value === 'string' ? value.trim() : '';
  }

  function displayDriver(session) {
    var name = textOrEmpty(session && session.driver_name);
    return name || '未知车手';
  }

  function driverKey(session) {
    var name = textOrEmpty(session && session.driver_name);
    return name ? 'name:' + name : 'unknown';
  }

  /** 赛道：有名称用名称，否则“赛道 #id”，两者都缺省为“未知赛道”。 */
  function displayTrack(session) {
    if (!session) return '未知赛道';
    var name = textOrEmpty(session.track_name);
    if (name) return name;
    var id = session.track_id;
    if (id !== null && id !== undefined && id !== '' && isFinite(Number(id))) return '赛道 #' + Number(id);
    return '未知赛道';
  }

  function groupOf(session) {
    var g = session && session.group;
    return KNOWN_GROUPS.indexOf(g) >= 0 ? g : 'unknown';
  }

  function categoryLabel(session) {
    var label = textOrEmpty(session && session.category_label);
    return label || CATEGORY_LABELS[groupOf(session)];
  }

  function reasonOf(session) {
    var r = session && session.archive_reason;
    return (r === 'session_ended' || r === 'category_changed' || r === 'new_session' || r === 'manual_reset') ? r : 'unknown';
  }

  function reasonLabel(session) {
    var reason = reasonOf(session);
    if (reason === 'unknown') return textOrEmpty(session && session.archive_reason_label) || '归档记录';
    return textOrEmpty(session && session.archive_reason_label) || ARCHIVE_REASON_LABELS[reason];
  }

  /**
   * 来源判定：固定播报 > 主动 > 语音 > 文字。
   * 服务层助手消息的提问来源在 meta.source；固定播报/直接播报在 meta.direct 或 kind。
   */
  function messageOrigin(msg) {
    if (!msg || typeof msg !== 'object') return 'text';
    var meta = (msg.meta && typeof msg.meta === 'object') ? msg.meta : {};
    var kind = typeof msg.kind === 'string' ? msg.kind.toLowerCase() : '';
    var source = typeof msg.source === 'string' ? msg.source.toLowerCase() : '';
    var metaSource = typeof meta.source === 'string' ? meta.source.toLowerCase() : '';
    if (meta.direct === true || kind === 'fixed' || kind === 'direct' || kind === 'announcement' || kind === 'broadcast') return 'fixed';
    if (msg.role === 'assistant' && kind === 'proactive') return 'proactive';
    if (source === 'voice' || metaSource === 'voice') return 'voice';
    return 'text';
  }

  function originLabel(origin) { return ORIGIN_LABELS[origin] || ORIGIN_LABELS.text; }

  function roleOf(msg) {
    return msg && ROLE_LABELS[msg.role] ? msg.role : 'system';
  }

  /** 按车手分组：组顺序 = 每位车手最新一条记录在倒序列表中的出现顺序；组内保持倒序。 */
  function groupByDriver(sessions) {
    var map = {};
    var order = [];
    (Array.isArray(sessions) ? sessions : []).forEach(function (s) {
      var key = driverKey(s);
      if (!map[key]) {
        map[key] = { key: key, name: displayDriver(s), unknown: !textOrEmpty(s && s.driver_name), sessions: [] };
        order.push(key);
      }
      map[key].sessions.push(s);
    });
    return order.map(function (key) { return map[key]; });
  }

  /** 布局核心：由 pit_laps 计算每个 stint 的起止圈（仅用于校验/测试与提示，不存储派生值）。 */
  function stintRanges(totalLaps, pitLaps) {
    var total = Number(totalLaps);
    var pits = Array.isArray(pitLaps) ? pitLaps.map(Number) : [];
    var ranges = [];
    var start = 1;
    for (var i = 0; i < pits.length; i += 1) {
      ranges.push({ start: start, end: pits[i], laps: pits[i] - start + 1 });
      start = pits[i] + 1;
    }
    ranges.push({ start: start, end: total, laps: total - start + 1 });
    return ranges;
  }

  var Core = {
    CATEGORY_LABELS: CATEGORY_LABELS,
    ARCHIVE_REASON_LABELS: ARCHIVE_REASON_LABELS,
    ROLE_LABELS: ROLE_LABELS,
    ORIGIN_LABELS: ORIGIN_LABELS,
    pad2: pad2,
    fmtDateTime: fmtDateTime,
    fmtClock: fmtClock,
    displayDriver: displayDriver,
    driverKey: driverKey,
    displayTrack: displayTrack,
    groupOf: groupOf,
    categoryLabel: categoryLabel,
    reasonOf: reasonOf,
    reasonLabel: reasonLabel,
    messageOrigin: messageOrigin,
    originLabel: originLabel,
    roleOf: roleOf,
    groupByDriver: groupByDriver,
    stintRanges: stintRanges
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = Core;
  }
  if (typeof document === 'undefined') return;

  // ────────────────────────────── 浏览器状态 ──────────────────────────────
  var state = {
    sessions: [],
    view: 'all',
    selectedId: null,
    detail: null,
    listStatus: 'idle',   // idle | loading | ready | error
    listError: '',
    detailStatus: 'idle', // idle | loading | ready | error
    detailError: '',
    listSeq: 0,
    detailSeq: 0,
    loaded: false
  };
  var els = {};

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function svgRefresh() {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    var p1 = document.createElementNS(ns, 'path');
    p1.setAttribute('d', 'M20 11.5A8 8 0 1 0 17.8 17');
    var p2 = document.createElementNS(ns, 'path');
    p2.setAttribute('d', 'M20 5.5v6h-6');
    svg.appendChild(p1);
    svg.appendChild(p2);
    return svg;
  }

  function errorMessage(err, fallback) {
    if (err && typeof err.message === 'string' && err.message) return err.message;
    return fallback || '未知错误';
  }

  async function fetchJSON(url) {
    var resp;
    try {
      resp = await fetch(url, { cache: 'no-store', headers: { 'Accept': 'application/json' } });
    } catch (err) {
      throw new Error('无法连接本地服务，请确认 GRIDMIND 正在运行后重试');
    }
    var data = null;
    try {
      data = await resp.json();
    } catch (err) {
      if (!resp.ok) throw new Error('加载失败（HTTP ' + resp.status + '）');
      throw new Error('返回内容无法解析，请重试');
    }
    if (!resp.ok || !data || data.ok !== true) {
      var msg = data && typeof data.message === 'string' && data.message ? data.message : '加载失败（HTTP ' + resp.status + '）';
      throw new Error(msg);
    }
    return data;
  }

  function isSummary(s) {
    return !!(s && typeof s === 'object' && typeof s.id === 'string' && /^his_[a-z0-9_]+$/.test(s.id));
  }

  function normalizeDetail(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error('会话数据格式异常');
    var messages = Array.isArray(raw.messages) ? raw.messages.filter(function (m) { return m && typeof m === 'object'; }).map(function (m) {
      var copy = {};
      Object.keys(m).forEach(function (k) { copy[k] = m[k]; });
      copy.text = typeof m.text === 'string' ? m.text : (m.text === null || m.text === undefined ? '' : String(m.text));
      return copy;
    }) : [];
    var out = {};
    Object.keys(raw).forEach(function (k) { out[k] = raw[k]; });
    out.messages = messages;
    return out;
  }

  // ────────────────────────────── 工具条 ──────────────────────────────
  function renderToolbar() {
    var total = state.sessions.length;
    var groups = groupByDriver(state.sessions);
    var loadingFirst = state.listStatus === 'loading' && !state.loaded;
    els.statCount.textContent = loadingFirst ? '…' : String(total);
    els.countAll.textContent = String(total);
    els.countDrivers.textContent = String(groups.length);
    var tabs = [[els.tabAll, 'all'], [els.tabDriver, 'driver']];
    tabs.forEach(function (pair) {
      var active = state.view === pair[1];
      pair[0].classList.toggle('is-active', active);
      pair[0].setAttribute('aria-selected', active ? 'true' : 'false');
      pair[0].tabIndex = active ? 0 : -1;
    });
    els.viewHint.textContent = state.view === 'driver'
      ? '按车手分组 · 每位车手仅列出其本人的归档记录，最新记录在前'
      : '按结束时间倒序 · 点击任意记录查看只读对话';
    els.refreshBtn.disabled = state.listStatus === 'loading';
    els.refreshBtn.classList.toggle('is-busy', state.listStatus === 'loading');
  }

  // ────────────────────────────── 列表 ──────────────────────────────
  function buildStateBlock(kind, title, text, actionLabel, action) {
    var box = el('div', 'state-block' + (kind === 'error' ? ' state-block--error' : ''));
    if (kind === 'error') box.setAttribute('role', 'alert');
    box.appendChild(el('span', 'state-emblem' + (kind === 'error' ? ' state-emblem--error' : ''))).setAttribute('aria-hidden', 'true');
    box.appendChild(el('h3', 'state-title', title));
    if (text) box.appendChild(el('p', 'state-text', text));
    if (actionLabel && typeof action === 'function') {
      var btn = el('button', 'btn btn--ghost btn--sm', actionLabel);
      btn.type = 'button';
      btn.addEventListener('click', action);
      box.appendChild(btn);
    }
    return box;
  }

  function buildLoadingRow(text) {
    var row = el('div', 'state-loading');
    row.setAttribute('role', 'status');
    row.appendChild(el('span', 'spinner'));
    row.appendChild(el('span', '', text));
    return row;
  }

  function buildReasonBadge(session) {
    var reason = reasonOf(session);
    var badge = el('span', 'reason-badge reason--' + reason);
    var glyph = REASON_GLYPHS[reason];
    if (glyph) {
      var g = el('span', 'reason-glyph', glyph);
      g.setAttribute('aria-hidden', 'true');
      badge.appendChild(g);
    }
    badge.appendChild(el('span', '', reasonLabel(session)));
    return badge;
  }

  function buildCard(session) {
    var selected = session.id === state.selectedId;
    var group = groupOf(session);
    var reason = reasonOf(session);
    var driver = displayDriver(session);
    var track = displayTrack(session);
    var category = categoryLabel(session);
    var phase = textOrEmpty(session.phase_label);
    var started = fmtDateTime(session.started_at);
    var ended = fmtDateTime(session.ended_at);
    var count = Number(session.message_count);
    if (!isFinite(count) || count < 0) count = 0;

    var btn = el('button', 'session-card' + (selected ? ' is-active' : ''));
    btn.type = 'button';
    btn.setAttribute('data-id', session.id);
    btn.setAttribute('data-group', group);
    btn.setAttribute('data-reason', reason);
    btn.setAttribute('aria-pressed', selected ? 'true' : 'false');
    btn.setAttribute('aria-label', driver + '，' + category + '，' + track + '，' + reasonLabel(session) + '，' + started + ' 至 ' + ended + '，' + count + ' 条消息');
    btn.addEventListener('click', function () { loadDetail(session.id); });

    var top = el('span', 'sc-top');
    top.appendChild(el('span', 'cat-chip cat--' + group, category));
    if (phase && phase !== category) top.appendChild(el('span', 'phase-tag', phase));
    top.appendChild(buildReasonBadge(session));
    btn.appendChild(top);

    var drvRow = el('span', 'drv-row');
    drvRow.appendChild(el('span', 'drv-name', driver));
    var team = textOrEmpty(session.team_name);
    if (team) drvRow.appendChild(el('span', 'drv-team', team));
    var car = session.car_number;
    if (car !== null && car !== undefined && car !== '') drvRow.appendChild(el('span', 'drv-number', '#' + car));
    btn.appendChild(drvRow);

    var trackRow = el('span', 'card-track');
    var mark = el('span', 'track-mark');
    mark.setAttribute('aria-hidden', 'true');
    trackRow.appendChild(mark);
    trackRow.appendChild(el('span', 'track-name', track));
    btn.appendChild(trackRow);

    var meta = el('span', 'card-meta');
    meta.appendChild(el('span', 'card-time', started + ' → ' + ended));
    meta.appendChild(el('span', 'card-count', count === 0 ? '无消息' : count + ' 条消息'));
    btn.appendChild(meta);
    return btn;
  }

  function renderList() {
    var host = els.archiveList;
    clear(host);
    if (state.listStatus === 'error') {
      host.appendChild(buildStateBlock('error', '归档列表加载失败', state.listError, '重试', function () { loadSessions({ reloadDetail: true }); }));
      return;
    }
    if (state.listStatus === 'loading' && !state.loaded) {
      host.appendChild(buildLoadingRow('正在读取归档会话…'));
      return;
    }
    if (!state.loaded) return;
    if (!state.sessions.length) {
      host.appendChild(buildStateBlock('empty', '暂无归档会话', '完成一场对话并结束、切换会话或手动重置后，归档记录会出现在这里。'));
      return;
    }
    if (state.view === 'driver') {
      groupByDriver(state.sessions).forEach(function (group) {
        var section = el('section', 'driver-group');
        section.setAttribute('data-driver-key', group.key);
        section.setAttribute('aria-label', group.name + ' 的历史会话');
        var head = el('div', 'driver-head');
        var sigil = el('span', 'driver-sigil' + (group.unknown ? ' driver-sigil--unknown' : ''), group.unknown ? '?' : group.name.charAt(0).toUpperCase());
        sigil.setAttribute('aria-hidden', 'true');
        head.appendChild(sigil);
        head.appendChild(el('span', 'driver-name', group.name));
        head.appendChild(el('span', 'driver-count', group.sessions.length + ' 场'));
        var rule = el('span', 'driver-rule');
        rule.setAttribute('aria-hidden', 'true');
        head.appendChild(rule);
        section.appendChild(head);
        var list = el('div', 'group-list');
        group.sessions.forEach(function (session) { list.appendChild(buildCard(session)); });
        section.appendChild(list);
        host.appendChild(section);
      });
      return;
    }
    state.sessions.forEach(function (session) { host.appendChild(buildCard(session)); });
  }

  // ────────────────────────────── 阅读区 ──────────────────────────────
  function buildWave() {
    var wave = el('div', 'wave');
    wave.setAttribute('aria-hidden', 'true');
    WAVE_HEIGHTS.forEach(function (h, i) {
      var bar = el('i');
      bar.style.setProperty('--h', h + 'px');
      bar.style.setProperty('--d', (i * 0.09).toFixed(2) + 's');
      wave.appendChild(bar);
    });
    return wave;
  }

  function buildPlaceholder(title, text, options) {
    options = options || {};
    var box = el('div', 'reader-placeholder');
    box.appendChild(buildWave());
    box.appendChild(el('h2', '', title));
    box.appendChild(el('p', '', text));
    if (options.tags && options.tags.length) {
      var tags = el('div', 'placeholder-tags');
      options.tags.forEach(function (t) { tags.appendChild(el('span', 'placeholder-tag', t)); });
      box.appendChild(tags);
    }
    box.appendChild(el('div', 'placeholder-note', options.note || 'GRIDMIND · READ-ONLY ARCHIVE'));
    return box;
  }

  function buildReaderState(title, text, actionLabel, action, isError) {
    var box = el('div', 'reader-state');
    if (isError) box.setAttribute('role', 'alert');
    var emblem = el('span', 'state-emblem' + (isError ? ' state-emblem--error' : ''));
    emblem.setAttribute('aria-hidden', 'true');
    box.appendChild(emblem);
    box.appendChild(el('h2', 'reader-state-title', title));
    if (text) box.appendChild(el('p', 'reader-state-text', text));
    if (actionLabel && typeof action === 'function') {
      var btn = el('button', 'btn btn--ink', actionLabel);
      btn.type = 'button';
      btn.addEventListener('click', action);
      box.appendChild(btn);
    }
    box.appendChild(el('div', 'reader-state-hint', 'READ-ONLY · LOCAL ARCHIVE'));
    return box;
  }

  function buildReaderLoading(text) {
    var box = el('div', 'reader-loading');
    box.setAttribute('role', 'status');
    box.appendChild(el('span', 'spinner spinner--ink'));
    box.appendChild(el('span', '', text));
    return box;
  }

  function factBlock(label, value, extraClass) {
    var wrap = el('div', 'fact' + (extraClass ? ' ' + extraClass : ''));
    wrap.appendChild(el('dt', '', label));
    wrap.appendChild(el('dd', extraClass === 'fact--manual' ? '' : (extraClass === 'fact--num' ? 'fact-num' : ''), value));
    return wrap;
  }

  function buildMessage(msg) {
    var role = roleOf(msg);
    var origin = messageOrigin(msg);
    var article = el('article', 'msg msg--' + role);
    article.setAttribute('data-role', role);
    article.setAttribute('data-origin', origin);

    var meta = el('div', 'msg-meta');
    var whoClass = role === 'user' ? 'who who--driver' : (role === 'assistant' ? 'who who--eng' : 'who who--sys');
    meta.appendChild(el('span', whoClass, ROLE_LABELS[role]));
    meta.appendChild(el('span', 'origin origin--' + origin, originLabel(origin)));
    if (msg.interrupted === true) meta.appendChild(el('span', 'msg-flag', '被打断'));
    if (msg.pending === true) meta.appendChild(el('span', 'msg-flag', '生成中'));
    meta.appendChild(el('span', 'msg-time', fmtClock(msg.created_at)));
    article.appendChild(meta);

    var text = typeof msg.text === 'string' ? msg.text : '';
    var bubble = el('div', 'bubble bubble--' + role, text || '（空消息）');
    article.appendChild(bubble);
    return article;
  }

  function buildDocument(detail) {
    var doc = el('div', 'doc');
    var group = groupOf(detail);
    var messages = Array.isArray(detail.messages) ? detail.messages : [];
    var driver = displayDriver(detail);
    var category = categoryLabel(detail);
    var phase = textOrEmpty(detail.phase_label);
    var reason = reasonOf(detail);
    var started = fmtDateTime(detail.started_at);
    var ended = fmtDateTime(detail.ended_at);
    var track = displayTrack(detail);
    var team = textOrEmpty(detail.team_name);
    var car = detail.car_number;
    var phases = Array.isArray(detail.phases) ? detail.phases.filter(function (p) { return typeof p === 'string' && p.trim(); }) : [];

    // 抬头
    var head = el('header', 'doc-head');
    var headTop = el('div', 'doc-head-top');
    headTop.appendChild(el('span', 'doc-eyebrow', 'ARCHIVED RADIO LOG · 只读对话'));
    var badges = el('div', 'doc-badges');
    badges.appendChild(el('span', 'cat-chip cat--' + group, category));
    badges.appendChild(buildReasonBadge(detail));
    headTop.appendChild(badges);
    head.appendChild(headTop);

    head.appendChild(el('h2', 'doc-title', driver));
    var sub = el('div', 'doc-sub');
    var subParts = [];
    if (team) subParts.push(['team', team]);
    if (car !== null && car !== undefined && car !== '') subParts.push(['num', '车号 #' + car]);
    subParts.push(['track', track]);
    subParts.forEach(function (part, i) {
      if (i > 0) {
        var sep = el('span', 'doc-sub-sep', '·');
        sep.setAttribute('aria-hidden', 'true');
        sub.appendChild(sep);
      }
      sub.appendChild(el('span', 'doc-sub-item doc-sub-item--' + part[0], part[1]));
    });
    head.appendChild(sub);

    var facts = el('dl', 'doc-facts');
    facts.appendChild(factBlock('会话类别', category));
    facts.appendChild(factBlock('最后阶段', phase || '—'));
    facts.appendChild(factBlock('归档原因', reasonLabel(detail), reason === 'manual_reset' ? 'fact--manual' : ''));
    facts.appendChild(factBlock('开始时间', started, 'fact--num'));
    facts.appendChild(factBlock('结束时间', ended, 'fact--num'));
    facts.appendChild(factBlock('消息条数', messages.length + ' 条'));
    head.appendChild(facts);

    if (phases.length) {
      var track_ = el('div', 'phase-track');
      track_.setAttribute('aria-label', '本会话经历的阶段');
      track_.appendChild(el('span', 'pt-label', '阶段轨迹'));
      var lastShown = '';
      phases.forEach(function (p, i) {
        if (i > 0) {
          var arrow = el('span', 'pt-arrow', '→');
          arrow.setAttribute('aria-hidden', 'true');
          track_.appendChild(arrow);
        }
        var isLast = i === phases.length - 1;
        track_.appendChild(el('span', 'phase-node' + (isLast ? ' is-last' : ''), p));
        lastShown = p;
      });
      head.appendChild(track_);
    }
    doc.appendChild(head);

    // 对话
    var rule = el('div', 'doc-rule');
    rule.appendChild(el('b', '', '对话记录'));
    rule.appendChild(el('span', '', '· ' + messages.length + ' 条 · 按时间顺序'));
    doc.appendChild(rule);

    var transcript = el('div', 'transcript');
    if (!messages.length) {
      var empty = el('div', 'transcript-empty');
      empty.appendChild(el('strong', '', '本会话没有可显示的消息'));
      empty.appendChild(el('span', '', '这条归档记录中没有玩家或工程师的对话内容。'));
      transcript.appendChild(empty);
    } else {
      messages.forEach(function (msg) { transcript.appendChild(buildMessage(msg)); });
    }
    doc.appendChild(transcript);
    return doc;
  }

  function renderReader() {
    var host = els.readerPane;
    clear(host);
    if (state.listStatus === 'error' && !(state.detail && state.detailStatus === 'ready')) {
      host.appendChild(buildReaderState('历史会话加载失败', state.listError || '无法读取本地归档', '重试', function () { loadSessions({ reloadDetail: true }); }, true));
      return;
    }
    if ((state.listStatus === 'loading' && !state.loaded) || state.listStatus === 'idle') {
      host.appendChild(buildReaderLoading('正在读取本地归档…'));
      return;
    }
    if (!state.sessions.length) {
      host.appendChild(buildPlaceholder('暂无归档会话', '当前还没有已归档的对话。比赛结束、切换会话类别或手动重置对话后，可在这里回顾。', { note: 'GRIDMIND · HISTORY ARCHIVE' }));
      return;
    }
    if (state.detailStatus === 'error') {
      host.appendChild(buildReaderState('无法打开这条会话', state.detailError || '加载会话详情失败', '重试', function () { loadDetail(state.selectedId); }, true));
      return;
    }
    if (state.detailStatus === 'loading' || !state.detail) {
      host.appendChild(buildReaderLoading('正在打开只读对话…'));
      return;
    }
    host.appendChild(buildDocument(state.detail));
    host.scrollTop = 0;
  }

  // ────────────────────────────── 数据加载 ──────────────────────────────
  async function loadSessions(options) {
    options = options || {};
    var seq = ++state.listSeq;
    state.listStatus = 'loading';
    state.listError = '';
    renderToolbar();
    renderList();
    if (!state.detail) renderReader();
    try {
      var data = await fetchJSON('/api/history/sessions');
      if (seq !== state.listSeq) return;
      if (!Array.isArray(data.sessions)) throw new Error('归档列表返回格式异常');
      var sessions = data.sessions.filter(isSummary);
      state.sessions = sessions;
      state.loaded = true;
      state.listStatus = 'ready';
      var exists = state.selectedId && sessions.some(function (s) { return s.id === state.selectedId; });
      if (!exists) {
        state.selectedId = null;
        state.detail = null;
        state.detailStatus = 'idle';
        state.detailError = '';
        state.detailSeq += 1;
        renderToolbar();
        renderList();
        if (sessions.length) { loadDetail(sessions[0].id); } else { renderReader(); }
        return;
      }
      renderToolbar();
      renderList();
      if (options.reloadDetail || state.detailStatus === 'error' || !state.detail) {
        loadDetail(state.selectedId);
      } else {
        renderReader();
      }
    } catch (err) {
      if (seq !== state.listSeq) return;
      state.listStatus = 'error';
      state.listError = errorMessage(err, '加载历史会话列表失败');
      renderToolbar();
      renderList();
      renderReader();
    }
  }

  async function loadDetail(id) {
    if (!id) return;
    var seq = ++state.detailSeq;
    state.selectedId = id;
    state.detail = null;
    state.detailStatus = 'loading';
    state.detailError = '';
    renderList();
    renderReader();
    try {
      var data = await fetchJSON('/api/history/sessions/' + encodeURIComponent(id));
      if (seq !== state.detailSeq || state.selectedId !== id) return;
      var detail = normalizeDetail(data.session);
      detail.id = detail.id || id;
      state.detail = detail;
      state.detailStatus = 'ready';
      renderReader();
    } catch (err) {
      if (seq !== state.detailSeq || state.selectedId !== id) return;
      state.detailStatus = 'error';
      state.detailError = errorMessage(err, '加载会话详情失败');
      renderReader();
    }
  }

  function setView(view) {
    if (view !== 'all' && view !== 'driver') return;
    if (state.view === view) return;
    state.view = view;
    renderToolbar();
    renderList();
  }

  function init() {
    els.archiveList = document.getElementById('archiveList');
    els.readerPane = document.getElementById('readerPane');
    els.statCount = document.getElementById('statCount');
    els.countAll = document.getElementById('countAll');
    els.countDrivers = document.getElementById('countDrivers');
    els.tabAll = document.getElementById('tabAll');
    els.tabDriver = document.getElementById('tabDriver');
    els.viewHint = document.getElementById('viewHint');
    els.refreshBtn = document.getElementById('refreshBtn');
    if (!els.archiveList || !els.readerPane) return;
    // 刷新按钮内的图标由脚本重建，保证无任何内联脚本/外部资源依赖。
    els.refreshBtn.replaceChildren(svgRefresh());
    els.refreshBtn.appendChild(el('span', '', '刷新'));

    els.tabAll.addEventListener('click', function () { setView('all'); });
    els.tabDriver.addEventListener('click', function () { setView('driver'); });
    els.refreshBtn.addEventListener('click', function () { loadSessions({ reloadDetail: true }); });
    // 键盘：左右方向键在“所有对话 / 按车手”两个 tab 间切换（WAI-ARIA tabs 约定）。
    [els.tabAll, els.tabDriver].forEach(function (tab) {
      tab.addEventListener('keydown', function (ev) {
        if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
        ev.preventDefault();
        var next = state.view === 'all' ? 'driver' : 'all';
        setView(next);
        (next === 'all' ? els.tabAll : els.tabDriver).focus();
      });
    });
    renderToolbar();
    renderList();
    renderReader();
    loadSessions();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
