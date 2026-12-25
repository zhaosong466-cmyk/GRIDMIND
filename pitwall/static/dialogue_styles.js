/* GRIDMIND · dialogue_styles.js — /styles 页面逻辑（无外部依赖、无 innerHTML） */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  let styles = [];
  let activeId = 'default';
  let selectedId = 'default';
  let apiReady = false;
  let serverMock = false;
  let loadedOnce = false;
  let busy = false;
  let toastTimer = null;
  let voicePack = [];
  let voicePackLabel = '';
  let voicePackFor = '';
  let packLoaded = false;
  let lastTrialResultText = '';
  let playingSeq = [];

  const PRESETS = [
    { label: '正赛 · 进站窗口', scene: '正赛第 22 圈，你在 P4，medium 胎已跑 18 圈抓地下降，后车距你 1.1 秒，问现在要不要进站抢 undercut。' },
    { label: '排位 · 出场圈', scene: '排位赛 Q3 出场圈，还有 4 分钟 Q3 结束，前面有一台慢车压速，车手问能不能跟上。' },
    { label: '正赛 · 车手烦躁', scene: '正赛刚被人挤出赛道丢了位置，车手很恼火抱怨判罚不公，当前赛车没有明显损伤。' },
    { label: '安全车 · 策略抉择', scene: '安全车刚出动，我们还没进过站，赛道位置不错，车手问要不要趁现在进站换胎。' },
  ];
  const EN_PRESETS = [
    { label: 'Race · Pit window', scene: 'Race lap 22, P4 on 18-lap mediums losing grip, car behind 1.1s back. Driver asks whether to box now for the undercut.' },
    { label: 'Qualifying · Out lap', scene: 'Qualifying Q3 out lap, 4 minutes left, a slow car ahead is holding the queue. Driver asks if he can follow it closely.' },
    { label: 'Race · Frustrated driver', scene: 'Driver was forced off track and lost a position. He is furious about the stewards. No visible car damage.' },
    { label: 'Race · Safety car / VSC', scene: 'Safety car just deployed and we have not pitted yet. Driver asks whether to take the free pit window now.' },
  ];
  let presetsLangMode = '';

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function showToast(text, tone) {
    const t = $('dsToast');
    t.textContent = text;
    t.dataset.tone = tone || 'info';
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 3600);
  }

  function currentStyle() {
    return styles.find((s) => s.id === selectedId) || styles[0];
  }

  /* ── 页面内原声片段直接播放（MP3，不经 TTS 合成） ── */
  function markPlayingCards(active) {
    const urls = new Set(playingSeq.map((u) => u.url));
    document.querySelectorAll('[data-audio-url]').forEach((row) => {
      const u = row.getAttribute('data-audio-url');
      row.classList.toggle('is-playing', Boolean(active && u && urls.has(u)));
    });
  }

  function playUrlsSeq(urls) {
    const au = $('packAudio');
    playingSeq = (urls || []).map((u) => (typeof u === 'string' ? { url: u } : u));
    if (!playingSeq.length) return;
    if (au._gmEnded) {
      au.removeEventListener('ended', au._gmEnded);
      au._gmEnded = null;
    }
    au.onerror = null;
    au.onended = null;
    let idx = 0;
    markPlayingCards(true);
    const step = () => {
      if (idx >= playingSeq.length) {
        markPlayingCards(false);
        playingSeq = [];
        return;
      }
      const cur = playingSeq[idx];
      au.src = cur.url;
      au.play().catch(() => {
        markPlayingCards(false);
        showToast('浏览器无法自动播放音频，请再点一次播放按钮。', 'error');
      });
      idx += 1;
    };
    au._gmEnded = step;
    au.addEventListener('ended', step);
    step();
  }

  function playPackIds(ids, message, styleId) {
    const q = styleId ? `?style_id=${encodeURIComponent(styleId)}` : '';
    const urls = (ids || []).map((id) => `/api/gp-voice/audio/${encodeURIComponent(id)}${q}`);
    playUrlsSeq(urls);
    if (message) showToast(message, 'ok');
  }

  async function apiGet(path) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 12000);
    try {
      const r = await fetch(path, { signal: ctrl.signal, cache: 'no-store' });
      const data = await r.json();
      if (!r.ok || data.ok === false) throw new Error(data.message || ('HTTP ' + r.status));
      return data;
    } finally { clearTimeout(timer); }
  }

  async function apiPost(path, body, timeoutMs) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs || 15000);
    try {
      const r = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
        signal: ctrl.signal,
      });
      const data = await r.json();
      return data || { ok: false, message: '响应为空' };
    } catch (err) {
      if (err && err.name === 'AbortError') return { ok: false, message: '请求超时，模型响应较慢，请稍后重试。' };
      return { ok: false, message: String(err && err.message || err) };
    } finally { clearTimeout(timer); }
  }

  function renderRail() {
    const list = $('styleList');
    list.textContent = '';
    $('styleCount').textContent = String(styles.length);
    $('activeName').textContent = (styles.find((s) => s.id === activeId) || {}).name || '默认风格';
    $('activeChip').dataset.loading = 'false';

    for (const st of styles) {
      const btn = el('button', 'ds-style-item' + (st.id === selectedId ? ' is-selected' : ''));
      btn.type = 'button';
      btn.setAttribute('role', 'option');
      btn.setAttribute('aria-selected', st.id === selectedId ? 'true' : 'false');
      btn.dataset.styleId = st.id;

      const top = el('div', 'ds-style-item-top');
      top.appendChild(el('b', '', st.short_label || st.name));
      if (st.id === activeId) top.appendChild(el('span', 'ds-mini-pill', '当前使用'));
      else if (st.id === selectedId) top.appendChild(el('span', 'ds-mini-pill ds-mini-pill--muted', '预览中'));
      else top.appendChild(el('span', 'ds-mini-pill ds-mini-pill--muted', '可选'));

      btn.appendChild(top);
      btn.appendChild(el('p', '', st.tagline || st.name));
      btn.addEventListener('click', () => {
        selectedId = st.id;
        renderRail();
        renderDetail();
      });
      list.appendChild(btn);
    }
  }

  function renderVoicePackGrid() {
    const grid = $('voicePackGrid');
    grid.textContent = '';
    $('voicePackCount').textContent = `${voicePack.length} 段`;
    $('voicePackTitle').textContent = `固定 ${voicePackLabel || '工程师'} 英文原声库`;
    for (const c of voicePack) {
      const row = el('div', 'ds-pack-item');
      const audioUrl = c.audio_url || `/api/gp-voice/audio/${encodeURIComponent(c.id)}?style_id=${encodeURIComponent(selectedId)}`;
      row.setAttribute('data-audio-url', audioUrl);
      const info = el('div');
      info.appendChild(el('b', '', c.zh_summary || c.text_en));
      info.appendChild(el('span', 'en', c.text_en || ''));
      info.appendChild(el('span', 'dur', `${c.duration_s || '?'} 秒 · ${c.id}`));
      const btn = el('button', 'ds-pack-play', '▶ 播放');
      btn.type = 'button';
      btn.addEventListener('click', () => {
        playUrlsSeq([{ url: audioUrl }]);
      });
      row.append(info, btn);
      grid.appendChild(row);
    }
  }

  function speakerSvg() {
    const svgNS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.9');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    for (const d of ['M11 5 6 9H2v6h4l5 4V5Z', 'M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14']) {
      const p = document.createElementNS(svgNS, 'path');
      p.setAttribute('d', d);
      svg.appendChild(p);
    }
    return svg;
  }

  function renderDetail() {
    const st = currentStyle();
    if (!st) return;
    selectedId = st.id;
    const isCurrent = st.id === activeId;
    const isPack = st.kind === 'gp_audio_replay';

    $('dEnglish').textContent = st.english || st.id;
    $('dName').textContent = st.name;
    $('dTagline').textContent = st.tagline || '';
    $('dDescription').textContent = st.description || '';
    const circusNotice = st.circus_notice || '';
    $('dCircusNotice').hidden = !circusNotice;
    $('dCircusNoticeText').textContent = circusNotice.replace(/^🤡\s*马戏团表演预警[：:]\s*/, '');

    const badge = $('dBadge');
    badge.textContent = isCurrent ? '● 当前生效' : '预览中 · 点击启用';
    badge.className = 'ds-badge' + (isCurrent ? ' is-active' : '');

    const applyBtn = $('applyBtn');
    applyBtn.textContent = isCurrent ? '当前正在使用此风格' : `使用「${st.short_label || st.name}」`;
    applyBtn.className = 'ds-btn ds-btn--orange' + (isCurrent ? ' is-current' : '');
    applyBtn.disabled = isCurrent || busy;

    $('ttsBtn').textContent = isPack ? '试听代表原声' : '试听代表语音';

    const tags = $('dTags');
    tags.textContent = '';
    for (const tag of st.tags || []) tags.appendChild(el('span', 'ds-tag', tag));

    const prov = st.provenance || {};
    $('dProvenanceNote').textContent = prov.note || '该风格由内置工程师提示词驱动，不叠加额外风格层。';
    $('dTermsNote').textContent = prov.terms_note || '朗读由本地双语 Piper 语音引擎完成：中文正文与英文术语分别使用对应声线合成。';
    if (isPack) {
      const packSlug = String(st.voice_pack_id || 'gp').toUpperCase();
      $('voicePackEyebrow').textContent = `ORIGINAL ${packSlug} VOICE PACK`;
      $('voicePackTitle').textContent = `固定 ${packSlug === 'GP' ? 'GP' : packSlug} 英文原声库`;
    }

    const statsDl = $('dStats');
    statsDl.textContent = '';
    const stats = st.stats || {};
    for (const key of Object.keys(stats)) {
      const row = el('div', 'ds-stat');
      row.appendChild(el('dt', '', key));
      row.appendChild(el('dd', '', String(stats[key])));
      statsDl.appendChild(row);
    }

    const samples = $('dSamples');
    samples.textContent = '';
    const dialogues = (st.sample_dialogues || []).slice();
    if (!dialogues.length && (st.preview_lines || []).length) {
      dialogues.push({ context: '代表语句试听', driver: '（单句示例）', engineer: st.preview_lines[0] });
    }
    for (const item of dialogues) {
      const box = el('div', 'ds-sample');
      box.appendChild(el('div', 'ds-sample-ctx', item.context || '典型场景'));
      const dBubble = el('div', 'ds-bubble-driver');
      dBubble.appendChild(el('div', 'ds-bubble-role', 'DRIVER · 车手'));
      dBubble.appendChild(el('div', '', item.driver || ''));
      box.appendChild(dBubble);

      const eBubble = el('div', 'ds-bubble-eng');
      eBubble.appendChild(el('div', 'ds-bubble-role', isPack ? `${String(st.voice_pack_id || 'gp').toUpperCase()} CLIPS · AI 选段映射结果` : 'ENGINEER · 此风格工程师'));
      const lineRow = el('div', 'ds-eng-line');
      lineRow.appendChild(el('div', '', item.engineer || ''));
      const sBtn = el('button', 'ds-speak-btn');
      sBtn.type = 'button';
      sBtn.title = item.clip_id ? '试听这条映射到的真实英文原声' : '用本地语音试听这句（自动中英混读）';
      sBtn.appendChild(speakerSvg());
      sBtn.addEventListener('click', () => {
        if (item.clip_id) playPackIds([item.clip_id], '', st.id);
        else playTts(st.id, String(item.engineer || '').slice(0, 118));
      });
      lineRow.appendChild(sBtn);
      eBubble.appendChild(lineRow);
      if (item.source_en) eBubble.appendChild(el('div', 'ds-source-en', item.source_en));
      box.appendChild(eBubble);
      samples.appendChild(box);
    }

    $('voicePackCard').hidden = !isPack;
    if (isPack) {
      if (voicePackFor !== st.id) {
        voicePack = [];
        voicePackLabel = '';
        packLoaded = false;
        renderVoicePackGrid();
        loadVoicePack();
      } else {
        renderVoicePackGrid();
        if (!packLoaded) loadVoicePack();
      }
    }
    if (!busy) {
      $('trialRunBtn').textContent = isPack ? '让 AI 归纳并选段' : '调用模型试跑';
      if (isPack) {
        $('trialRunBtn').textContent = (apiReady ? '' : '(本地规则) ') + '归纳并匹配原声';
      }
    }
    const mode = st.kind === 'english_original' ? 'en' : 'zh';
    if (presetsLangMode !== mode) renderTrialPresets(mode);
    renderTrialMode();
  }

  async function loadVoicePack() {
    try {
      const st = currentStyle();
      if (!st) return;
      const d = await apiGet(`/api/gp-voice?style_id=${encodeURIComponent(st.id)}`);
      if (!currentStyle() || currentStyle().id !== st.id) return;
      voicePack = Array.isArray(d.clips) ? d.clips : [];
      voicePackLabel = d.engineer_label || st.short_label || '';
      voicePackFor = st.id;
      packLoaded = true;
      const intro = $('voicePackIntro');
      if (intro) {
        const scope = st.id === 'santi_audio_replay' ? '2026 巴塞罗那站之后公开真实英文无线电' : '2025 赛季公开真实英文无线电';
        intro.textContent = `以下均为对应工程师 ${scope}中切出的固定短句（已剔除所有含真实车手姓名的片段；屏幕中文摘要不送入 TTS）。点右侧按钮直接在浏览器中播放原声，无需合成。`;
      }
      if (st && st.kind === 'gp_audio_replay' && !$('voicePackCard').hidden) renderVoicePackGrid();
    } catch (_err) { /* toast on user click */ }
  }

  function renderTrialMode() {
    const st = currentStyle();
    const isPack = st && st.kind === 'gp_audio_replay';
    const pill = $('trialModePill');
    if (isPack) {
      if (apiReady) {
        pill.textContent = '真实模型选段 · 只选固定原声';
        pill.dataset.tone = 'live';
        $('trialHint').textContent = '给一句模拟场上需求，AI 会理解需求后归纳并选出 1–3 段固定英文原声。页面不自动在你的扬声器里播（可点下方按钮试听选中的原声）；切到正式对话后将在游戏音频引擎播放原声。';
      } else {
        pill.textContent = serverMock ? '演示模式 · 本地规则选段' : '未配置模型 API · 本地规则选段';
        pill.dataset.tone = 'mock';
        $('trialHint').textContent = '未连接真实模型时也能用本地场景规则选段并试听原声。配好 API 后这里就会由 AI 理解场上需求来挑 1–3 段固定原声。';
      }
      return;
    }
    if (apiReady) {
      pill.textContent = '真实模型 · 消耗少量额度';
      pill.dataset.tone = 'live';
      $('trialHint').textContent = '已配置模型 API。点击试跑会向你的模型接口发送一次请求（简短上下文、少量 token），结果不会写入赛控台对话记录，也不会自动混进正式比赛上下文。';
    } else if (serverMock) {
      pill.textContent = '演示模式 · 返回本地示例';
      pill.dataset.tone = 'mock';
      $('trialHint').textContent = '当前是本地演示模式（不会调用真实模型）。试跑返回该风格的预置示例文本；你也可以直接点上方“试听代表语音”用本地 TTS 试听。';
    } else {
      pill.textContent = '未配置模型 API · 返回本地示例';
      pill.dataset.tone = 'mock';
      $('trialHint').textContent = '尚未配置可用的模型 API，试跑只返回该风格预置的示例文本。填入 API 后可直接用真实模型试一句；也可以先点“试听代表语音”。';
    }
  }

  function renderTrialPresets(mode) {
    const useMode = mode || 'zh';
    presetsLangMode = useMode;
    const data = useMode === 'en' ? EN_PRESETS : PRESETS;
    const wrap = $('trialPresets');
    wrap.textContent = '';
    data.forEach((p, idx) => {
      const b = el('button', 'ds-preset-btn' + (idx === 0 ? ' is-active' : ''), p.label);
      b.type = 'button';
      b.addEventListener('click', () => {
        $('trialScenario').value = p.scene;
        wrap.querySelectorAll('.ds-preset-btn').forEach((n) => n.classList.remove('is-active'));
        b.classList.add('is-active');
      });
      wrap.appendChild(b);
    });
    $('trialScenario').value = data[0].scene;
  }

  async function loadAll() {
    $('dsLoading').hidden = false;
    $('dsError').hidden = true;
    $('dsDetail').hidden = true;
    try {
      const data = await apiGet('/api/styles');
      styles = Array.isArray(data.styles) ? data.styles : [];
      activeId = data.active || 'default';
      apiReady = !!data.api_ready;
      serverMock = !!data.mock;
      if (!loadedOnce) {
        selectedId = activeId;
        loadedOnce = true;
      }
      if (!styles.some((s) => s.id === selectedId)) selectedId = activeId;
      if (!styles.some((s) => s.id === selectedId) && styles.length) selectedId = styles[0].id;
      renderRail();
      renderDetail();
      $('dsLoading').hidden = true;
      $('dsDetail').hidden = false;
    } catch (err) {
      $('dsLoading').hidden = true;
      $('dsError').hidden = false;
      $('dsErrorText').textContent = String(err && err.message || err) + '（如服务正在启动，请点重新加载。）';
    }
  }

  async function applySelected() {
    if (busy) return;
    const st = currentStyle();
    if (!st || st.id === activeId) return;
    busy = true;
    const btn = $('applyBtn');
    btn.disabled = true;
    btn.textContent = '正在应用…';
    const res = await apiPost('/api/styles/select', { style_id: st.id });
    busy = false;
    if (res.ok) {
      activeId = res.active || st.id;
      renderRail();
      renderDetail();
      showToast(res.message || '对话风格已切换', 'ok');
      $('actionStatus').textContent = '已保存，立即对下一轮回复与播报生效';
    } else {
      renderDetail();
      showToast(res.message || '切换失败', 'error');
    }
  }

  async function playTts(styleId, text) {
    const res = await apiPost('/api/styles/tts', { style_id: styleId, text: text || '' }, 15000);
    if (res.ok) {
      showToast(res.message || '已开始语音试听', 'ok');
      if (!text) $('actionStatus').textContent = res.message || '';
    } else {
      showToast(res.message || '语音试听失败', 'error');
    }
  }

  function renderTrialClips(clips) {
    const box = $('trialClips');
    box.textContent = '';
    if (!Array.isArray(clips) || !clips.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    const seqUrls = clips.map((c) => c.audio_url || `/api/gp-voice/audio/${encodeURIComponent(c.id)}`);
    const allBtn = el('button', 'ds-btn ds-btn--orange ds-btn--sm', `▶ 连播选中的 ${clips.length} 段原声`);
    allBtn.type = 'button';
    allBtn.style.marginBottom = '8px';
    allBtn.addEventListener('click', () => playUrlsSeq(seqUrls));
    box.appendChild(allBtn);

    for (let i = 0; i < clips.length; i++) {
      const c = clips[i];
      const row = el('div', 'ds-trial-clip-row');
      row.setAttribute('data-audio-url', seqUrls[i]);
      const left = el('div');
      left.appendChild(el('b', '', `${i + 1}. “${c.text_en || ''}”`));
      left.appendChild(el('span', '', `${c.zh_summary || ''}（${c.duration_s || '?'}s）`));
      const pBtn = el('button', 'ds-pack-play', '▶ 试听');
      pBtn.type = 'button';
      pBtn.addEventListener('click', () => playUrlsSeq([seqUrls[i]]));
      row.append(left, pBtn);
      box.appendChild(row);
    }
  }

  async function runTrial() {
    if (busy) return;
    const st = currentStyle();
    if (!st) return;
    busy = true;
    const btn = $('trialRunBtn');
    btn.disabled = true;
    btn.textContent = st.kind === 'gp_audio_replay' ? '正在理解并选段…' : '模型思考中…';
    $('trialStatus').textContent = '正在请求（最长约 40 秒）…';
    const res = await apiPost('/api/styles/trial', { style_id: st.id, scenario: $('trialScenario').value }, 42000);
    busy = false;
    btn.disabled = false;
    btn.textContent = st.kind === 'gp_audio_replay' ? '归纳并匹配原声' : '调用模型试跑';
    $('trialStatus').textContent = '';
    $('trialResultMessage').textContent = '';
    if (res.ok) {
      lastTrialResultText = res.text || '';
      $('trialResult').textContent = lastTrialResultText;
      const b = $('trialBadge');
      b.textContent = res.clips ? (res.simulated ? '本地规则选段结果' : 'AI 选段结果（原声 ID 已匹配）') : (res.simulated ? '演示示例（未调模型）' : '真实模型试跑');
      b.dataset.tone = res.simulated ? 'mock' : 'live';
      $('trialResultMessage').textContent = res.message || '';
      renderTrialClips(res.clips || []);
      $('trialSpeakActions').hidden = Boolean(res.clips && res.clips.length);
      $('trialResultBox').hidden = false;
    } else {
      renderTrialClips([]);
      $('trialSpeakActions').hidden = false;
      showToast(res.message || '试跑失败', 'error');
      lastTrialResultText = res.message || '试跑失败';
      $('trialResult').textContent = lastTrialResultText;
      $('trialBadge').textContent = '试跑未成功';
      $('trialBadge').dataset.tone = 'mock';
      $('trialResultBox').hidden = false;
    }
  }

  function bind() {
    $('applyBtn').addEventListener('click', applySelected);
    $('refreshBtn').addEventListener('click', loadAll);
    $('retryBtn').addEventListener('click', loadAll);
    $('ttsBtn').addEventListener('click', () => {
      const st = currentStyle();
      if (st && st.kind === 'gp_audio_replay') {
        if (st.id === 'gp_audio_replay') playPackIds(['box_understood', 'push_free_now'], '', st.id);
        else if (voicePackFor === st.id && voicePack.length) playPackIds(voicePack.slice(0, 2).map((c) => c.id), '', st.id);
        else playTts(st.id, '');
      }
      else playTts(selectedId, '');
    });
    $('trialRunBtn').addEventListener('click', runTrial);
    $('trialSpeakBtn').addEventListener('click', () => {
      const st = currentStyle();
      const text = (lastTrialResultText || '').slice(0, 118);
      if (text && st) playTts(st.id, text);
    });
    renderTrialPresets();
    setInterval(async () => {
      try {
        const s = await apiGet('/api/state');
        const cur = (s && s.ai && s.ai.dialogue_style) || (s && s.settings && s.settings.dialogue_style);
        if (cur && cur !== activeId) {
          activeId = cur;
          renderRail();
          if (!$('dsDetail').hidden) renderDetail();
        }
      } catch (_err) { /* offline tolerable */ }
    }, 8000);
  }

  bind();
  loadAll();
})();
