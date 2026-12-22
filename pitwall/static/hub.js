/* ============================================================================
 * GRIDMIND · hub.js — v1.1 主页增强层（独立于 app.js，不改其后端连接）
 *   · 顶栏注入：当前车手（state.career.driver_name）、「生涯档案」(/career)、「素材」
 *   · 自定义素材弹窗：logo / avatar / background（自动应用 CSS/IMG）与
 *     radio_open / radio_close 提示音（本地文件校验、上传、预览、重置）
 *   · 赛后提醒：右下角滑入小窗（不抢焦点、不自动打开），关闭调用 notice/ack
 *   · 自行连接 /ws，读取 state.career / career_notice / custom_assets；断线退避 + REST 兜底
 *   · 所有服务端文本均以 textContent 写入，不拼 innerHTML
 * ========================================================================== */
(() => {
  'use strict';
  if (window.__gmHubLoaded) return;
  window.__gmHubLoaded = true;

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
  const MAX_AUDIO_BYTES = 20 * 1024 * 1024;
  const MAX_AUDIO_SECONDS = 10.0;
  const IMAGE_EXT = /\.(png|jpe?g|webp)$/i;
  const AUDIO_EXT = /\.(mp3|wav|ogg|oga|m4a|aac|flac)$/i;

  const $ = (id) => document.getElementById(id);
  const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const fmtSize = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

  /* ── DOM 小工具（绝不使用 innerHTML） ─────────────────────────────────── */
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      if (props.class) node.className = props.class;
      if (props.text !== undefined) node.textContent = String(props.text);
      if (props.attrs) Object.keys(props.attrs).forEach((k) => {
        const v = props.attrs[k];
        if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? '' : String(v));
      });
      if (props.props) Object.assign(node, props.props);
      if (props.on) Object.keys(props.on).forEach((k) => node.addEventListener(k, props.on[k]));
    }
    const add = (child) => {
      if (child === null || child === undefined || child === false) return;
      if (Array.isArray(child)) { child.forEach(add); return; }
      node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    };
    children.forEach(add);
    return node;
  }

  const ICON_SPECS = {
    career: [['rect', { x: 3, y: 5, width: 18, height: 14, rx: 2.2 }], ['circle', { cx: 8.2, cy: 11, r: 2.1 }], ['path', { d: 'M5.2 16.2c.7-1.5 1.7-2.2 3-2.2s2.3.7 3 2.2M13.5 9.5h4.5M13.5 13h3.2' }]],
    assets: [['path', { d: 'M4 7h8M17 7h3M4 17h3M12 17h8' }], ['circle', { cx: 14.5, cy: 7, r: 2.4 }], ['circle', { cx: 9.5, cy: 17, r: 2.4 }]],
    upload: [['path', { d: 'M12 16V4M7.5 8.5 12 4l4.5 4.5M4 16.5v2.2A1.3 1.3 0 0 0 5.3 20h13.4a1.3 1.3 0 0 0 1.3-1.3v-2.2' }]],
    reset: [['path', { d: 'M4 5v5h5M5.2 10.2A8 8 0 1 1 6 16.8' }]],
    play: [['path', { d: 'M8.2 5.4v13.2L18.6 12z', fill: 'currentColor', stroke: 'none' }]],
    close: [['path', { d: 'M6 6l12 12M18 6 6 18' }]],
    flag: [['path', { d: 'M5 21V4M5 5h11l-2.4 4L16 13H5' }]],
    arrow: [['path', { d: 'M5 12h13M12.5 6l6 6-6 6' }]],
    image: [['rect', { x: 3, y: 5, width: 18, height: 14, rx: 2.2 }], ['circle', { cx: 8.2, cy: 10, r: 1.6 }], ['path', { d: 'M4 17l5-4.6 4 3.6 3-2.7 4 3.7' }]],
    warn: [['path', { d: 'M12 4 2.8 20h18.4L12 4Z' }], ['path', { d: 'M12 10v4.5M12 17.2v.3' }]],
    check: [['path', { d: 'M5 12.5 10 17.5 19.5 7' }]],
    info: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M12 10.6V17M12 7.2v.3' }]],
    audio: [['path', { d: 'M4 13v-2M8 17V7M12 20V4M16 16V8M20 13v-2' }]],
    radio: [['circle', { cx: 12, cy: 12, r: 2.4 }], ['path', { d: 'M8.2 8.2a5.4 5.4 0 0 0 0 7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6M5.3 5.3a9.5 9.5 0 0 0 0 13.4M18.7 5.3a9.5 9.5 0 0 1 0 13.4' }]],
    shield: [['path', { d: 'M12 3 4.5 6v6c0 4.4 3 7.6 7.5 9 4.5-1.4 7.5-4.6 7.5-9V6L12 3Z' }], ['path', { d: 'M8.5 12 11 14.5 15.6 9.6' }]],
  };

  function svgIcon(name, size) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.8');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    if (size) { svg.setAttribute('width', String(size)); svg.setAttribute('height', String(size)); }
    (ICON_SPECS[name] || ICON_SPECS.info).forEach(([tag, attrs]) => {
      const n = document.createElementNS(SVG_NS, tag);
      Object.keys(attrs).forEach((k) => n.setAttribute(k, attrs[k]));
      svg.appendChild(n);
    });
    return svg;
  }

  /* ── 运行时状态 ───────────────────────────────────────────────────────── */
  const hub = {
    driverName: null,
    assets: { branding: {}, cues: {} },
    assetsSig: '',
    notice: null,
    noticeShownId: null,
    dismissedNoticeId: null,
    ackBusy: false,
    assetsOpen: false,
    uploadingSlot: null,
    wsOpen: false,
    wsAttempt: 0,
    modalReturnFocus: null,
  };
  let ws = null;
  let wsTimer = 0;
  let wsFallbackTimer = 0;
  let wsHadFrame = false;
  let assetsRoot = null;
  let assetsBox = null;
  let assetsCards = new Map();
  let assetsLastFocus = null;
  let hubConfirmState = null;
  let noticeBox = null;
  let noticeHideTimer = 0;
  let hubToastStack = null;
  let confirmRoot = null;
  const localPreviews = new Map(); // slot -> { url, name, size, kind, uploaded, failed }

  const SLOTS = [
    { slot: 'logo', kind: 'image', title: '品牌徽标', en: 'BRAND MARK', desc: '替换顶栏与 HUD 的 GRIDMIND 徽标，建议使用透明底方形图。PNG/JPG/WebP，≤15MB。', accept: 'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp', icon: 'image' },
    { slot: 'avatar', kind: 'image', title: '工程师头像', en: 'ENGINEER AVATAR', desc: '替换对话记录、正在研判与主动策略卡上的工程师头像。PNG/JPG/WebP，≤15MB。', accept: 'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp', icon: 'career' },
    { slot: 'background', kind: 'image', title: '赛控台背景', en: 'DESK BACKGROUND', desc: '以低透明度叠在石墨台面下，自动压暗以保证面板与记录纸可读。PNG/JPG/WebP，≤15MB。', accept: 'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp', icon: 'image' },
    { slot: 'radio_open', kind: 'audio', title: '按下发话提示音', en: 'RADIO OPEN CUE', desc: '按下 PTT 的瞬间优先播放。MP3/WAV/OGG/M4A/AAC/FLAC，≤20MB 且不超过 10 秒。', accept: 'audio/*,.mp3,.wav,.ogg,.oga,.m4a,.aac,.flac', icon: 'audio' },
    { slot: 'radio_close', kind: 'audio', title: '松开按键尾音', en: 'RADIO CLOSE CUE', desc: '松开 PTT 结束本轮拾音时播放的收尾提示音。MP3/WAV/OGG/M4A/AAC/FLAC，≤20MB 且不超过 10 秒。', accept: 'audio/*,.mp3,.wav,.ogg,.oga,.m4a,.aac,.flac', icon: 'audio' },
    { slot: 'telemetry_online', kind: 'audio', title: '遥测上线提示音', en: 'TELEMETRY LINK ONLINE', desc: '首次收到有效遥测或新会话上线时播放一次；断流后重新上线也会再次提示。默认是原创三连上行确认音，可替换为自定义音频。MP3/WAV/OGG/M4A/AAC/FLAC，≤20MB 且不超过 10 秒。', accept: 'audio/*,.mp3,.wav,.ogg,.oga,.m4a,.aac,.flac', icon: 'audio' },
  ];

  function slotDef(slot) { return SLOTS.find((d) => d.slot === slot) || null; }

  function normalizeAssets(raw) {
    const src = isObj(raw) ? raw : {};
    const b = isObj(src.branding) ? src.branding : {};
    const c = isObj(src.cues) ? src.cues : {};
    return { branding: b, cues: c };
  }

  /* ── Toast / 确认框 ───────────────────────────────────────────────────── */
  function ensureToastStack() {
    if (hubToastStack && document.body.contains(hubToastStack)) return;
    hubToastStack = el('div', { class: 'hub-toast-stack toast-stack', attrs: { 'aria-live': 'polite', 'aria-atomic': 'true' } });
    document.body.appendChild(hubToastStack);
  }

  function hubToast(message, tone, duration) {
    ensureToastStack();
    const text = String(message === undefined || message === null ? '' : message).trim();
    if (!text) return;
    const kind = ['success', 'error', 'info'].includes(tone) ? tone : 'info';
    while (hubToastStack.children.length >= 4) hubToastStack.removeChild(hubToastStack.firstElementChild);
    const icoText = kind === 'success' ? '✓' : (kind === 'error' ? '!' : 'i');
    const node = el('div', { class: 'toast', attrs: { 'data-tone': kind, title: '点击关闭' } },
      el('span', { class: 'toast-ico', text: icoText }),
      el('span', { class: 'toast-msg', text })
    );
    hubToastStack.appendChild(node);
    let removed = false;
    let timer = 0;
    const remove = () => {
      if (removed) return;
      removed = true;
      clearTimeout(timer);
      node.classList.add('is-leaving');
      window.setTimeout(() => { if (node.parentNode) node.parentNode.removeChild(node); }, 220);
    };
    const ttl = duration || 3600;
    timer = window.setTimeout(remove, kind === 'error' ? Math.max(ttl, 4800) : ttl);
    node.addEventListener('click', remove);
  }

  function ensureConfirm() {
    if (confirmRoot) return;
    const kicker = el('span', { class: 'hub-confirm-kicker', attrs: { id: 'hubConfirmKicker' }, text: 'PLEASE CONFIRM' });
    const title = el('h3', { attrs: { id: 'hubConfirmTitle' }, text: '确认操作？' });
    const text = el('p', { attrs: { id: 'hubConfirmText' } });
    const cancelBtn = el('button', { class: 'btn btn--ghost', attrs: { type: 'button', id: 'hubConfirmCancel' }, text: '取消' });
    const okBtn = el('button', { class: 'btn btn--danger', attrs: { type: 'button', id: 'hubConfirmOk' }, text: '确认' });
    const box = el('section', { class: 'hub-confirm-box', attrs: { role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': 'hubConfirmTitle', 'aria-describedby': 'hubConfirmText' } },
      kicker, title, text,
      el('div', { class: 'hub-confirm-actions' }, cancelBtn, okBtn)
    );
    const backdrop = el('div', { class: 'hub-confirm-backdrop', on: { click: () => resolveHubConfirm(false) } });
    confirmRoot = el('div', { class: 'hub-confirm-root', attrs: { id: 'hubConfirmRoot' }, props: { hidden: true } }, backdrop, box);
    confirmRoot.__parts = { kicker, title, text, cancelBtn, okBtn, box };
    document.body.appendChild(confirmRoot);
    cancelBtn.addEventListener('click', () => resolveHubConfirm(false));
    okBtn.addEventListener('click', () => resolveHubConfirm(true));
  }

  function hubConfirm(opts) {
    ensureConfirm();
    return new Promise((resolve) => {
      if (hubConfirmState) { const old = hubConfirmState; hubConfirmState = null; old.resolve(false); }
      hubConfirmState = { resolve, prevFocus: document.activeElement instanceof HTMLElement ? document.activeElement : null };
      const p = confirmRoot.__parts;
      p.kicker.textContent = opts.kicker || 'PLEASE CONFIRM';
      p.title.textContent = opts.title || '确认操作？';
      p.text.textContent = opts.text || '';
      p.cancelBtn.textContent = opts.cancelLabel || '取消';
      p.okBtn.textContent = opts.okLabel || '确认';
      p.okBtn.className = `btn ${opts.tone === 'danger' ? 'btn--danger' : 'btn--orange'}`;
      confirmRoot.hidden = false;
      window.requestAnimationFrame(() => { if (hubConfirmState) { try { p.cancelBtn.focus({ preventScroll: true }); } catch (_e) { /* ignore */ } } });
    });
  }

  function resolveHubConfirm(ok) {
    if (!hubConfirmState) return;
    const state = hubConfirmState;
    hubConfirmState = null;
    confirmRoot.hidden = true;
    if (state.prevFocus && document.contains(state.prevFocus)) {
      try { state.prevFocus.focus({ preventScroll: true }); } catch (_e) { /* ignore */ }
    }
    state.resolve(!!ok);
  }

  /* ── HTTP ─────────────────────────────────────────────────────────────── */
  async function hubFetch(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs || 30000);
    try {
      const resp = await fetch(url, { cache: 'no-store', ...(options || {}), signal: controller.signal });
      let data = null;
      try { data = await resp.json(); } catch (_e) { data = null; }
      if (isObj(data)) {
        if (typeof data.ok === 'boolean') {
          if (!data.ok && !data.message) data.message = `请求失败（HTTP ${resp.status}）`;
          return data;
        }
        return { ...data, ok: resp.ok, ...(resp.ok ? {} : { message: data.message || `请求失败（HTTP ${resp.status}）` }) };
      }
      return { ok: resp.ok, message: resp.ok ? undefined : `请求失败（HTTP ${resp.status}）` };
    } catch (err) {
      const aborted = err && err.name === 'AbortError';
      return { ok: false, message: aborted ? '请求超时，请稍后重试' : '无法连接本地服务，请确认 GRIDMIND 正在运行' };
    } finally {
      clearTimeout(timer);
    }
  }

  async function hubPostJson(url, body, timeoutMs) {
    return hubFetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }, timeoutMs || 30000);
  }

  let hubResetBusy = false;
  async function resetCurrentChat() {
    if (hubResetBusy) return;
    const btn = document.getElementById('hubResetChatBtn');
    hubResetBusy = true;
    if (btn) btn.disabled = true;
    try {
      const res = await hubPostJson('/api/action', { action: 'clear_chat' }, 15000);
      if (res && res.ok) hubToast('当前对话已重置；车手档案、素材与当前遥测不受影响', 'success', 2600);
      else hubToast((res && res.message) || '重置对话失败，请稍后重试', 'error', 3600);
    } finally {
      hubResetBusy = false;
      if (btn) btn.disabled = false;
    }
  }

  /* ── 顶栏注入 + 背景层 ───────────────────────────────────────────────── */
  function injectTopbar() {
    const actions = document.querySelector('.top-actions');
    if (actions) {
      const careerLink = el('a', { class: 'hub-top-link hub-top-link--career', attrs: { id: 'hubCareerLink', href: '/career', title: '打开车手生涯档案 · CAREER LEDGER' } }, svgIcon('career'), el('span', { text: '生涯档案' }));
      const assetsBtn = el('button', { class: 'hub-top-link', attrs: { id: 'hubAssetsBtn', type: 'button', title: '自定义 Logo、工程师头像、背景与无线电提示音' }, on: { click: openAssetsModal } }, svgIcon('assets'), el('span', { text: '素材' }));
      const resetBtn = el('button', { class: 'hub-top-link hub-top-link--reset', attrs: { id: 'hubResetChatBtn', type: 'button', title: '一键重置当前实时对话 · 保留车手档案、设置和当前赛况' }, on: { click: resetCurrentChat } }, el('span', { text: '↺' }), el('span', { text: '重置对话' }));
      actions.insertBefore(careerLink, actions.firstChild);
      actions.insertBefore(assetsBtn, careerLink.nextSibling);
      actions.insertBefore(resetBtn, assetsBtn.nextSibling);
    }
    const status = document.querySelector('.top-status');
    if (status) {
      const chip = el('a', { class: 'hub-driver-chip is-empty', attrs: { id: 'hubDriverChip', href: '/career', title: '尚未选择车手 · 点击打开车手生涯档案' } },
        el('span', { class: 'hub-driver-k', text: '车手' }),
        el('b', { attrs: { id: 'hubDriverName' }, text: '未选择车手' })
      );
      status.insertBefore(chip, status.firstChild);
    }
    if (!document.getElementById('gmBgLayer')) {
      const layer = el('div', { class: 'gm-bg-layer', attrs: { id: 'gmBgLayer', 'aria-hidden': 'true' }, props: { hidden: true } });
      document.body.insertBefore(layer, document.body.firstChild);
    }
  }

  function renderDriverChip() {
    const chip = $('hubDriverChip');
    const nameEl = $('hubDriverName');
    if (!chip || !nameEl) return;
    const name = hub.driverName && String(hub.driverName).trim();
    chip.classList.toggle('is-empty', !name);
    nameEl.textContent = name || '未选择车手';
    chip.title = name ? `当前车手：${name} · 点击打开车手生涯档案` : '尚未选择车手 · 点击打开车手生涯档案新建或导入';
  }

  function safeCssUrl(url) { return `url("${String(url).replace(/["\\\n\r]/g, '')}")`; }

  function applyAssets() {
    const b = isObj(hub.assets.branding) ? hub.assets.branding : {};
    const logo = isObj(b.logo) ? b.logo : {};
    const avatar = isObj(b.avatar) ? b.avatar : {};
    const bg = isObj(b.background) ? b.background : {};

    document.querySelectorAll('.brand-mark').forEach((mark) => {
      let img = mark.querySelector(':scope > img.gm-custom-logo');
      if (logo.custom && logo.url) {
        if (!img) { img = document.createElement('img'); img.className = 'gm-custom-logo'; img.alt = ''; mark.appendChild(img); }
        if (img.getAttribute('src') !== logo.url) img.src = logo.url;
        mark.classList.add('has-custom-logo');
      } else {
        if (img) img.remove();
        mark.classList.remove('has-custom-logo');
      }
    });

    if (avatar.custom && avatar.url) {
      document.body.classList.add('gm-has-avatar');
      document.documentElement.style.setProperty('--gm-avatar', safeCssUrl(avatar.url));
    } else {
      document.body.classList.remove('gm-has-avatar');
      document.documentElement.style.removeProperty('--gm-avatar');
    }

    const layer = $('gmBgLayer');
    if (bg.custom && bg.url) {
      document.body.classList.add('gm-has-bg');
      if (layer) { layer.style.backgroundImage = safeCssUrl(bg.url); layer.hidden = false; }
    } else {
      document.body.classList.remove('gm-has-bg');
      if (layer) { layer.hidden = true; layer.style.backgroundImage = ''; }
    }
  }

  /* ── 赛后提醒小窗 ─────────────────────────────────────────────────────── */
  function ensureNotice() {
    if (noticeBox) return;
    noticeBox = el('aside', { class: 'hub-notice', attrs: { id: 'hubNotice', role: 'status', 'aria-live': 'polite', 'aria-label': '赛后归档提醒' }, props: { hidden: true } });
    document.body.appendChild(noticeBox);
  }

  function fmtNoticeTime(ts) {
    if (typeof ts !== 'number' || !Number.isFinite(ts)) return '';
    const d = new Date(ts * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function hideNotice(immediate) {
    if (!noticeBox) return;
    noticeBox.classList.remove('is-in');
    clearTimeout(noticeHideTimer);
    const finish = () => { if (!noticeBox.classList.contains('is-in')) { noticeBox.hidden = true; noticeBox.textContent = ''; } };
    if (immediate) { finish(); return; }
    noticeHideTimer = window.setTimeout(finish, 380);
  }

  function showNotice(notice) {
    ensureNotice();
    clearTimeout(noticeHideTimer);
    const id = String(notice.id || '');
    hub.noticeShownId = id;
    hub.notice = notice;
    noticeBox.textContent = '';
    const closeBtn = el('button', { class: 'hub-notice-close', attrs: { type: 'button', 'aria-label': '关闭赛后提醒', title: '关闭提醒（不再自动弹出）' }, on: { click: ackNotice } }, svgIcon('close'));
    const head = el('div', { class: 'hub-notice-head' },
      el('span', { class: 'hub-notice-stamp' }, svgIcon('flag')),
      el('span', { class: 'hub-notice-kicker', text: 'POST-RACE BRIEF · 赛后归档提醒' }),
      closeBtn
    );
    const title = el('h3', { text: notice.title ? String(notice.title) : '比赛已结束' });
    const detail = el('p', { text: notice.detail ? String(notice.detail) : '把本场积分榜、赛车性能或分站成绩截图收进车手生涯档案，下一场工程师就能读懂你的赛季。' });
    const timeText = fmtNoticeTime(notice.created_at);
    const meta = el('div', { class: 'hub-notice-meta', text: timeText ? `${timeText} · 车手生涯档案` : '车手生涯档案 · 截图识别后自动入库' });
    const openBtn = el('button', { class: 'btn btn--orange', attrs: { type: 'button', title: '前往车手生涯档案整理本场数据' }, on: { click: () => { window.location.href = '/career'; } } }, svgIcon('arrow'), el('span', { text: '打开生涯档案' }));
    const actions = el('div', { class: 'hub-notice-actions' }, openBtn);
    noticeBox.append(head, title, detail, meta, actions);
    noticeBox.__closeBtn = closeBtn;
    noticeBox.__openBtn = openBtn;
    closeBtn.disabled = false;
    noticeBox.hidden = false;
    window.requestAnimationFrame(() => {
      if (hub.noticeShownId === id && noticeBox) noticeBox.classList.add('is-in');
    });
  }

  function handleNotice(notice) {
    hub.notice = isObj(notice) ? notice : null;
    if (!hub.notice || !hub.notice.id) {
      hub.noticeShownId = null;
      hideNotice(false);
      return;
    }
    const id = String(hub.notice.id);
    if (hub.dismissedNoticeId === id) { hideNotice(false); return; }
    if (hub.noticeShownId === id && noticeBox && !noticeBox.hidden) return;
    showNotice(hub.notice);
  }

  async function ackNotice() {
    const notice = hub.notice;
    if (!notice || !notice.id || hub.ackBusy) return;
    hub.ackBusy = true;
    if (noticeBox && noticeBox.__closeBtn) noticeBox.__closeBtn.disabled = true;
    const res = await hubPostJson('/api/career/notice/ack', {}, 10000);
    hub.ackBusy = false;
    if (res && res.ok) {
      hub.dismissedNoticeId = String(notice.id);
      hub.noticeShownId = null;
      hideNotice(false);
      hubToast('已关闭赛后提醒，可随时在「生涯档案」继续归档', 'info', 2600);
    } else {
      if (noticeBox && noticeBox.__closeBtn) noticeBox.__closeBtn.disabled = false;
      hubToast((res && res.message) || '关闭提醒失败，请重试', 'error');
    }
  }

  /* ── 自定义素材弹窗 ───────────────────────────────────────────────────── */
  function makeActionButton(cls, iconName, label, onClick) {
    const labelEl = el('span', { text: label });
    const btn = el('button', { class: cls, attrs: { type: 'button' }, on: { click: onClick } }, iconName ? svgIcon(iconName) : null, labelEl);
    return { btn, labelEl };
  }

  function ensureAssetsModal() {
    if (assetsRoot) return;
    const grid = el('div', { class: 'hub-assets-grid' });
    const importInputs = [];
    SLOTS.forEach((def) => {
      const preview = el('div', { class: `hub-asset-preview${def.kind === 'audio' ? ' hub-asset-preview--audio' : ''}${def.slot === 'avatar' ? ' hub-asset-preview--avatar' : ''}${def.slot === 'background' ? ' hub-asset-preview--background' : ''}` });
      const badge = el('span', { class: 'hub-asset-badge', text: '默认' });
      const top = el('div', { class: 'hub-asset-top' },
        el('span', { class: 'hub-asset-name', text: def.title }),
        badge,
        el('span', { class: 'hub-asset-en', text: def.en })
      );
      const desc = el('p', { class: 'hub-asset-desc', text: def.desc });
      const meta = el('div', { class: 'hub-asset-meta', text: '' });
      const input = el('input', { props: { type: 'file', hidden: true, accept: def.accept }, attrs: { 'aria-hidden': 'true', tabindex: '-1' } });
      importInputs.push({ def, input });
      const importAction = makeActionButton('btn btn--ghost btn--sm', 'upload', '导入 / 替换', () => {
        if (hub.uploadingSlot) { hubToast('正在导入素材，请稍候…', 'info', 1800); return; }
        input.value = '';
        input.click();
      });
      let playAction = null;
      if (def.kind === 'audio') {
        playAction = makeActionButton('btn btn--ghost btn--sm', 'play', '试听', () => playAudioSlot(def.slot));
      }
      const resetAction = makeActionButton('btn btn--danger btn--sm', 'reset', '恢复默认', () => resetAsset(def.slot));
      resetAction.btn.hidden = true;
      const actions = el('div', { class: 'hub-asset-actions' }, importAction.btn, playAction ? playAction.btn : null, resetAction.btn, input);
      const card = el('div', { class: 'hub-asset-card' + (def.kind === 'audio' ? ' hub-asset-card--audio' : ''), attrs: { 'data-slot': def.slot } },
        preview, top, desc, meta, actions);
      assetsCards.set(def.slot, { def, card, preview, badge, meta, input, importAction, playAction, resetAction });
      grid.appendChild(card);
      input.addEventListener('change', () => {
        const f = input.files && input.files[0];
        input.value = '';
        if (f) handleAssetFile(def, f);
      });
    });

    const closeBtn = el('button', { class: 'icon-btn', attrs: { type: 'button', id: 'hubAssetsClose', 'aria-label': '关闭素材设置', title: '关闭（Esc）' }, on: { click: closeAssetsModal } }, svgIcon('close'));
    const doneBtn = el('button', { class: 'btn btn--paper', attrs: { type: 'button' }, on: { click: closeAssetsModal }, text: '完成' });
    const head = el('header', { class: 'hub-assets-head' },
      el('div', { class: 'hub-assets-title' },
        el('span', { class: 'eyebrow', text: 'CUSTOM ASSETS · LOCAL ONLY' }),
        el('h2', { attrs: { id: 'hubAssetsTitle' }, text: '自定义素材' }),
        el('p', { text: '把 GRIDMIND 换成你的车队风格。图片会立即应用到赛控台；提示音为本地自定义素材，不上传，也不会离开本机。' })
      ),
      closeBtn
    );
    const body = el('div', { class: 'hub-assets-body' }, grid);
    const foot = el('footer', { class: 'hub-assets-foot' },
      el('p', {}, el('b', { text: '本地存储 · 不上传' }), '　图片 PNG/JPG/WebP ≤15MB；提示音 MP3/WAV/OGG/M4A/AAC/FLAC ≤20MB、≤10 秒。'),
      doneBtn
    );
    assetsBox = el('section', { class: 'hub-assets-box', attrs: { role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'hubAssetsTitle' } }, head, body, foot);
    const backdrop = el('div', { class: 'hub-assets-backdrop', on: { click: () => closeAssetsModal() } });
    assetsRoot = el('div', { class: 'hub-assets-root', attrs: { id: 'hubAssetsRoot' }, props: { hidden: true } }, backdrop, assetsBox);
    document.body.appendChild(assetsRoot);
  }

  function assetStateFor(slot) {
    const def = slotDef(slot);
    if (!def) return { custom: false, url: null, label: '' };
    if (def.kind === 'image') {
      const item = hub.assets.branding && hub.assets.branding[slot];
      return { custom: !!(item && item.custom && item.url), url: item && item.url ? String(item.url) : null };
    }
    const item = hub.assets.cues && hub.assets.cues[slot];
    return { custom: !!(item && item.custom), label: item && item.label ? String(item.label) : def.title };
  }

  function audioBars(count, seed) {
    const wrap = el('div', { class: 'hub-audio-art' });
    for (let i = 0; i < count; i += 1) {
      const h = Math.round(6 + 26 * Math.abs(Math.sin(i * 0.72 + seed)));
      wrap.appendChild(el('i', { props: { style: `height:${h}px` } }));
    }
    return wrap;
  }

  function updateAssetsModal() {
    if (!assetsRoot) return;
    SLOTS.forEach((def, idx) => {
      const c = assetsCards.get(def.slot);
      if (!c) return;
      const st = assetStateFor(def.slot);
      const lp = localPreviews.get(def.slot);
      const busy = hub.uploadingSlot === def.slot;
      c.card.classList.toggle('is-busy', busy);
      c.badge.textContent = busy ? '导入中…' : (st.custom ? '已自定义' : '默认');
      c.badge.classList.toggle('is-custom', !busy && st.custom);

      // preview
      c.preview.textContent = '';
      if (def.kind === 'image') {
        const url = (lp && !lp.uploaded) ? lp.url : (st.url || (lp ? lp.url : null));
        if (url) {
          const img = el('img', { attrs: { alt: `${def.title}预览`, draggable: 'false' } });
          img.src = url;
          c.preview.appendChild(img);
        } else {
          c.preview.appendChild(el('div', { class: 'hub-slot-placeholder' }, svgIcon(def.icon, 26), el('span', { text: '尚未自定义 · 使用内置图形' })));
        }
      } else {
        const stateText = busy ? '正在解码并导入音频…' : (lp ? `本地文件 · ${lp.name}` : (st.custom ? '已自定义 · 按下/松开时由引擎播放' : '内置原创提示音 · 由后端合成'));
        const art = audioBars(22, idx + 1);
        if (st.custom || lp) art.classList.add('is-custom');
        c.preview.append(art, el('div', { class: 'hub-audio-info' }, el('b', { text: busy ? '导入中…' : (lp ? lp.name : (st.custom ? def.title + ' · 已自定义' : def.title + ' · 内置原创')) }), el('span', { text: stateText })));
      }

      // meta
      let metaText;
      let local = false;
      if (busy) { metaText = `正在导入并校验 ${lp ? lp.name : '素材'}…`; }
      else if (lp && lp.uploaded) { metaText = `已导入并生效 · ${lp.name}`; local = true; }
      else if (lp && lp.failed) { metaText = `上次导入失败（未应用）· 本地预览 ${lp.name}`; local = true; }
      else if (lp) { metaText = `本地预览 · ${lp.name}`; local = true; }
      else if (st.custom) { metaText = def.kind === 'image' ? '已应用自定义素材 · 自动适配尺寸与裁切' : '已应用自定义提示音 · 下次按键立即使用'; }
      else { metaText = def.kind === 'image' ? '当前使用默认 GRIDMIND 视觉' : '当前使用内置原创无线电提示音'; }
      c.meta.textContent = metaText;
      c.meta.classList.toggle('is-local', local);
      c.meta.title = metaText;

      // actions
      c.importAction.labelEl.textContent = busy ? '导入中…' : '导入 / 替换';
      c.importAction.btn.disabled = !!hub.uploadingSlot;
      if (c.playAction) {
        c.playAction.btn.disabled = !!busy;
        const canBackend = def.slot === 'radio_open';
        c.playAction.btn.title = lp ? '用本地文件试听所选提示音' : (canBackend ? '调用后端试听当前按下发话提示音' : '尾音在松开 PTT 时播放；导入时即可本地试听所选文件');
        c.playAction.btn.classList.toggle('is-muted', !lp && !canBackend);
      }
      c.resetAction.btn.hidden = !(st.custom && !busy && !hub.uploadingSlot);
      c.input.disabled = !!busy || !!hub.uploadingSlot;
    });
  }

  async function refreshAssetsState() {
    const res = await hubFetch('/api/custom-assets/state', { method: 'GET' }, 8000);
    if (res && res.ok && (isObj(res.branding) || isObj(res.cues))) {
      hub.assets = normalizeAssets({ branding: res.branding, cues: res.cues });
      hub.assetsSig = '';
      applyAssets();
      updateAssetsModal();
    }
  }

  function openAssetsModal() {
    ensureAssetsModal();
    if (hub.assetsOpen) return;
    hub.assetsOpen = true;
    assetsLastFocus = document.activeElement instanceof HTMLElement ? document.activeElement : $('hubAssetsBtn');
    updateAssetsModal();
    assetsRoot.hidden = false;
    window.requestAnimationFrame(() => {
      const close = $('hubAssetsClose');
      if (close) { try { close.focus({ preventScroll: true }); } catch (_e) { /* ignore */ } }
    });
    refreshAssetsState();
  }

  function closeAssetsModal() {
    if (!hub.assetsOpen) return;
    hub.assetsOpen = false;
    assetsRoot.hidden = true;
    if (assetsLastFocus && document.contains(assetsLastFocus)) {
      try { assetsLastFocus.focus({ preventScroll: true }); } catch (_e) { /* ignore */ }
    }
    assetsLastFocus = null;
  }

  function validateImageFile(file) {
    if (!file) return '未选择文件';
    if (file.size > MAX_IMAGE_BYTES) return `图片 ${file.name} 超过 15MB 限制（${fmtSize(file.size)}）`;
    const okType = ['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || IMAGE_EXT.test(file.name);
    if (!okType) return `仅支持 PNG/JPG/WebP 图片：${file.name}`;
    return '';
  }

  function validateAudioFileBasics(file) {
    if (!file) return '未选择文件';
    if (file.size > MAX_AUDIO_BYTES) return `音频 ${file.name} 超过 20MB 限制（${fmtSize(file.size)}）`;
    const okType = (file.type && file.type.startsWith('audio/')) || AUDIO_EXT.test(file.name);
    if (!okType) return `仅支持 MP3/WAV/OGG/M4A/AAC/FLAC 音频：${file.name}`;
    return '';
  }

  function probeAudioDuration(file) {
    return new Promise((resolve) => {
      const url = URL.createObjectURL(file);
      const audio = new Audio();
      let done = false;
      let guard = 0;
      const finish = (value) => {
        if (done) return;
        done = true;
        clearTimeout(guard);
        URL.revokeObjectURL(url);
        resolve(value);
      };
      audio.preload = 'metadata';
      audio.addEventListener('loadedmetadata', () => { finish(Number.isFinite(audio.duration) ? audio.duration : null); });
      audio.addEventListener('error', () => finish(null));
      guard = window.setTimeout(() => finish(null), 5000);
      audio.src = url;
    });
  }

  async function handleAssetFile(def, file) {
    if (hub.uploadingSlot) { hubToast('正在导入其他素材，请稍候…', 'info', 1800); return; }
    let error = '';
    if (def.kind === 'image') {
      error = validateImageFile(file);
    } else {
      error = validateAudioFileBasics(file);
      if (!error) {
        const dur = await probeAudioDuration(file);
        if (dur === null) error = `无法读取音频时长，请确认 ${file.name} 是完整可播放的音频文件`;
        else if (dur > MAX_AUDIO_SECONDS + 0.05) error = `音频时长 ${dur.toFixed(1)} 秒，超过 10 秒上限，请裁剪后重试`;
      }
    }
    if (error) { hubToast(error, 'error'); return; }

    const localUrl = URL.createObjectURL(file);
    const previous = localPreviews.get(def.slot);
    if (previous && previous.url) { try { URL.revokeObjectURL(previous.url); } catch (_e) { /* ignore */ } }
    const lp = { url: localUrl, name: file.name, size: file.size, kind: def.kind, uploaded: false, failed: false };
    localPreviews.set(def.slot, lp);
    hub.uploadingSlot = def.slot;
    updateAssetsModal();

    const fd = new FormData();
    fd.append('slot', def.slot);
    fd.append('file', file, file.name);
    const res = await hubFetch('/api/custom-assets/upload', { method: 'POST', body: fd }, 60000);
    hub.uploadingSlot = null;
    if (res && res.ok) {
      lp.uploaded = true;
      lp.failed = false;
      if (isObj(res.assets) || isObj(res.branding)) {
        hub.assets = normalizeAssets(isObj(res.assets) ? res.assets : { branding: res.branding, cues: res.cues });
        hub.assetsSig = '';
      }
      applyAssets();
      updateAssetsModal();
      hubToast(res.message || '自定义素材已导入并立即生效', 'success');
    } else {
      lp.uploaded = false;
      lp.failed = true;
      updateAssetsModal();
      hubToast((res && res.message) || '素材导入失败，请检查文件格式后重试', 'error');
    }
  }

  function playAudioSlot(slot) {
    const def = slotDef(slot);
    if (!def || def.kind !== 'audio') return;
    const lp = localPreviews.get(slot);
    if (lp && lp.url) {
      try {
        const audio = new Audio(lp.url);
        const p = audio.play();
        if (p && typeof p.catch === 'function') p.catch(() => hubToast('浏览器阻止了本地试听，请再次点击「试听」', 'info', 2400));
      } catch (_e) { hubToast('无法播放本地试听文件', 'error'); }
      return;
    }
    if (slot === 'radio_open' || slot === 'radio_close' || slot === 'telemetry_online') {
      hubPostJson('/api/action', { action: 'play_chime', kind: slot }, 15000).then((res) => {
        if (res && res.ok) hubToast(res.message || '已通过后端试听当前提示音', 'info', 2800);
        else hubToast((res && res.message) || '试听提示音失败', 'error');
      });
    } else {
      hubToast('松开按键尾音会在松开 PTT 时播放；导入文件后可在弹窗内本地试听。', 'info', 3200);
    }
  }

  async function resetAsset(slot) {
    const def = slotDef(slot);
    if (!def || hub.uploadingSlot) return;
    const ok = await hubConfirm({
      kicker: 'RESET CUSTOM ASSET',
      title: `恢复默认${def.title}？`,
      text: `已导入的自定义${def.kind === 'image' ? '图片' : '提示音'}将从本机移除，恢复 GRIDMIND 默认${def.kind === 'image' ? '外观' : '原创提示音'}。`,
      okLabel: '恢复默认', cancelLabel: '取消', tone: 'danger',
    });
    if (!ok) return;
    hub.uploadingSlot = slot;
    updateAssetsModal();
    const res = await hubPostJson('/api/custom-assets/reset', { slot }, 20000);
    hub.uploadingSlot = null;
    if (res && res.ok) {
      const prev = localPreviews.get(slot);
      if (prev && prev.url) { try { URL.revokeObjectURL(prev.url); } catch (_e) { /* ignore */ } }
      localPreviews.delete(slot);
      if (isObj(res.assets) || isObj(res.branding)) {
        hub.assets = normalizeAssets(isObj(res.assets) ? res.assets : { branding: res.branding, cues: res.cues });
        hub.assetsSig = '';
      }
      applyAssets();
      updateAssetsModal();
      hubToast(res.message || '已恢复默认', 'success');
    } else {
      updateAssetsModal();
      hubToast((res && res.message) || '恢复默认失败，请重试', 'error');
    }
  }

  /* ── 键盘：Esc / Tab trap（捕获阶段，只处理我们自己的浮层） ──────────── */
  function focusables(root) {
    if (!root) return [];
    return Array.from(root.querySelectorAll('button, [href], input, select, textarea, [tabindex]')).filter((n) => {
      if (n.disabled) return false;
      if (n.tabIndex < 0) return false;
      if (n.hidden) return false;
      if (n.closest('[hidden]')) return false;
      return n.offsetParent !== null || n.getClientRects().length > 0;
    });
  }

  function trapTab(ev, root) {
    const items = focusables(root);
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

  function onHubKeydown(ev) {
    if (hubConfirmState) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopImmediatePropagation(); resolveHubConfirm(false); return; }
      if (ev.key === 'Tab') { ev.stopImmediatePropagation(); trapTab(ev, confirmRoot && confirmRoot.__parts ? confirmRoot.__parts.box : null); }
      return;
    }
    if (hub.assetsOpen && assetsRoot) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopImmediatePropagation(); closeAssetsModal(); return; }
      if (ev.key === 'Tab') { ev.stopImmediatePropagation(); trapTab(ev, assetsBox); }
    }
  }

  /* ── 状态读取：独立 WebSocket + REST 兜底 ────────────────────────────── */
  function applyHubState(state) {
    if (!isObj(state)) return;
    const career = isObj(state.career) ? state.career : {};
    const name = career.driver_name ? String(career.driver_name) : '';
    if (name !== hub.driverName) { hub.driverName = name; renderDriverChip(); }
    if (isObj(state.custom_assets)) {
      const sig = JSON.stringify(state.custom_assets);
      if (sig !== hub.assetsSig) {
        hub.assetsSig = sig;
        hub.assets = normalizeAssets(state.custom_assets);
        applyAssets();
        if (hub.assetsOpen) updateAssetsModal();
      }
    }
    if ('career_notice' in state) handleNotice(state.career_notice);
  }

  async function fetchHubState() {
    const res = await hubFetch('/api/state', { method: 'GET' }, 6000);
    if (res && res.ok !== false && (isObj(res.career) || isObj(res.connection) || isObj(res.app))) {
      const copy = { ...res };
      delete copy.ok;
      applyHubState(copy);
    }
  }

  function scheduleHubReconnect() {
    hub.wsOpen = false;
    hub.wsAttempt = Math.min(hub.wsAttempt + 1, 12);
    const base = Math.min(8000, 600 * Math.pow(1.7, hub.wsAttempt - 1));
    const delay = Math.round(base * (0.85 + Math.random() * 0.3));
    clearTimeout(wsTimer);
    wsTimer = window.setTimeout(connectHubWS, delay);
  }

  function connectHubWS() {
    if (!location.host) return;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      try { ws.onclose = null; ws.onerror = null; ws.onmessage = null; ws.close(); } catch (_e) { /* ignore */ }
    }
    let socket;
    try {
      socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws`);
    } catch (_e) { scheduleHubReconnect(); return; }
    ws = socket;
    wsHadFrame = false;
    socket.onopen = () => {
      if (ws !== socket) return;
      hub.wsOpen = true;
      hub.wsAttempt = 0;
      try { socket.send(JSON.stringify({ type: 'snapshot' })); } catch (_e) { /* ignore */ }
      clearTimeout(wsFallbackTimer);
      wsFallbackTimer = window.setTimeout(() => { if (ws === socket && !wsHadFrame) fetchHubState(); }, 1200);
    };
    socket.onmessage = (ev) => {
      if (ws !== socket) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch (_e) { return; }
      if (!isObj(msg)) return;
      if ((msg.type === 'snapshot' || msg.type === 'state') && isObj(msg.state)) {
        wsHadFrame = true;
        clearTimeout(wsFallbackTimer);
        applyHubState(msg.state);
      } else if (msg.type === 'patch') {
        wsHadFrame = true;
        clearTimeout(wsFallbackTimer);
        fetchHubState();
      }
    };
    socket.onerror = () => { /* onclose 触发重连 */ };
    socket.onclose = () => {
      if (ws !== socket) return;
      clearTimeout(wsFallbackTimer);
      ws = null;
      scheduleHubReconnect();
    };
  }

  function initHub() {
    injectTopbar();
    ensureToastStack();
    ensureNotice();
    ensureConfirm();
    renderDriverChip();
    applyAssets();
    document.addEventListener('keydown', onHubKeydown, true);
    fetchHubState();
    connectHubWS();
    window.setInterval(() => { if (!hub.wsOpen && !document.hidden) fetchHubState(); }, 5000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) fetchHubState(); });
    // 捕捉运行期由其它脚本替换/新增的 .brand-mark（HUD 层）——低频兜底
    window.setInterval(() => { if (document.body.classList.contains('gm-has-avatar') || hub.assets.branding.logo && hub.assets.branding.logo.custom) applyAssets(); }, 2500);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initHub, { once: true });
  else initHub();
})();
