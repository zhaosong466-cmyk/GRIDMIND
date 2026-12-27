/* GRIDMIND · CAREER LEDGER frontend (vanilla ES2020, no external resources). */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const E = {};
  const DOCMETA = {
    standings: {title:'年度积分榜', sub:'R&D · 正赛/冲刺赛名次矩阵 · TOT为正赛+冲刺赛合计积分', prompt:'prompt_standings', eyebrow:'R&D CHAMPIONSHIP STANDINGS', note:'已按真实参考图校准：识别 R&D → STANDINGS 名次矩阵；正赛/冲刺赛表格分开显示，TOT 都是两项合计，不可重复相加。滚动页请把上/下半段一起多选上传。'},
    performance: {title:'研发性能', sub:'R&D · Performance · Progress History 折线 · 横轴为生涯累计场次', prompt:'prompt_performance', eyebrow:'R&D PERFORMANCE HISTORY', note:'已按真实参考图校准：仅转录 Progress History 的图例、可见相对走势、横轴生涯比赛场次与底部名次原文；无逐点标签，不捏造精确评分。'},
    race_result: {title:'分站成绩', sub:'每站比赛成绩 · 预置口径待实际分站截图校准', prompt:'prompt_race_result', eyebrow:'RACE RESULT', note:'预置版：尚待真实分站成绩页面截图校准；可先使用并人工核对每列字段。'},
  };
  let ST = null, selectedSeason = null, editing = null, busy = false;
  let vision = {open:false, docType:null, seasonId:null, roundId:null, files:[], jobId:null, poll:null, targetName:''};
  let formSubmit = null, confirmOk = null;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function btn(text, cls, onClick, title) {
    const b = el('button', 'btn ' + (cls || 'btn--ghost'), text); b.type = 'button';
    if (title) b.title = title;
    if (onClick) b.addEventListener('click', onClick);
    return b;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  async function api(path, opts) {
    const o = opts || {};
    if (o.body && typeof o.body === 'string') { o.headers = Object.assign({'Content-Type':'application/json'}, o.headers||{}); }
    const res = await fetch(path, o);
    let data;
    try { data = await res.json(); } catch (e) { throw new Error('服务器返回了无法解析的内容（HTTP ' + res.status + '）'); }
    if (!res.ok && data.ok !== false) data.ok = false;
    if (data.ok === false && !o.allowFail) throw new Error(data.message || ('HTTP ' + res.status));
    return data;
  }
  async function post(path, body, allowFail) { return api(path, {method:'POST', body:JSON.stringify(body||{}), allowFail}); }
  function toast(msg, kind) {
    const box = $('toastStack'); if (!box) return;
    const t = el('div', 'toast' + (kind ? ' toast--' + kind : ''));
    t.appendChild(el('span', 'toast-ico', kind === 'error' ? '!' : '✓'));
    t.appendChild(el('span', 'toast-msg', msg)); box.appendChild(t);
    setTimeout(() => { if (t.parentNode) t.parentNode.removeChild(t); }, kind === 'error' ? 6500 : 3600);
  }
  async function refresh(useState) {
    try {
      ST = Object.assign({}, ST || {}, useState || await api('/api/career/state'));
      const c = ST.career;
      if (c && c.seasons.length) {
        if (!selectedSeason || !c.seasons.some(s => s.id === selectedSeason)) selectedSeason = c.seasons[c.seasons.length - 1].id;
      } else selectedSeason = null;
      render();
    } catch (e) { renderLoadError(e.message || String(e)); }
  }
  function renderLoadError(msg) {
    const ws = $('workspace'); clear(ws).classList.remove('ws-loading');
    ws.appendChild(el('div', 'ws-error', '无法读取生涯档案：' + msg + '。请确认 GRIDMIND 服务正在运行后刷新。'));
  }
  function currentSeason() { const c = ST && ST.career; return c ? c.seasons.find(s => s.id === selectedSeason) || null : null; }
  function initials(name) { return (name || '?').trim().slice(0, 2).toUpperCase(); }
  function fmtDate(v) { if (!v) return '—'; const d = typeof v === 'number' ? new Date(v * 1000) : new Date(v); return isNaN(d) ? String(v) : d.toLocaleString('zh-CN', {month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'}); }

  // ------------------------------------------------------------ render
  function render() {
    if (!ST) return;
    const c = ST.career;
    $('driverCount').textContent = String((ST.profiles || []).length);
    $('hdDriverName').textContent = c ? c.profile.display_name : '未选择车手';
    const ready = ST.vision && ST.vision.ready;
    $('hdVisionText').textContent = ready ? '识图链路就绪 · ' + (ST.vision.model || '') : '识图待配置模型';
    $('hdVisionChip').dataset.state = ready ? 'ready' : 'idle';
    // branding
    const assets = ST.assets || {};
    if (assets.branding && assets.branding.logo && assets.branding.logo.custom) {
      $('brandMark').style.background = 'center/contain no-repeat url("' + assets.branding.logo.url + '")';
      $('ledgerBg').style.backgroundImage = assets.branding.background && assets.branding.background.custom ? 'linear-gradient(rgba(10,13,14,.88),rgba(10,13,14,.94)),url("' + assets.branding.background.url + '")' : '';
      if (assets.branding.background && assets.branding.background.custom) $('ledgerBg').style.backgroundSize = 'cover';
      $('archivistAvatar').style.background = assets.branding.avatar && assets.branding.avatar.custom ? 'center/cover no-repeat url("' + assets.branding.avatar.url + '")' : '';
    } else {
      $('ledgerBg').style.backgroundImage = assets.branding && assets.branding.background && assets.branding.background.custom ? 'linear-gradient(rgba(10,13,14,.88),rgba(10,13,14,.94)),url("' + assets.branding.background.url + '")' : '';
      if (assets.branding && assets.branding.background && assets.branding.background.custom) { $('ledgerBg').style.backgroundSize = 'cover'; }
      if (assets.branding && assets.branding.avatar && assets.branding.avatar.custom) $('archivistAvatar').style.background = 'center/cover no-repeat url("' + assets.branding.avatar.url + '")';
    }
    renderDrivers(); renderWorkspace(); fillSettings();
  }
  function renderDrivers() {
    const box = clear($('driverList'));
    if (!ST.profiles.length) { box.appendChild(el('div', 'driver-empty', '还没有车手档案。点击右上角「新建」开始。')); return; }
    ST.profiles.forEach(p => {
      const active = ST.active_id === p.id;
      const item = el('div', 'driver-item' + (active ? ' is-active' : '')); item.setAttribute('role','listitem');
      const badge = el('span', 'driver-badge', initials(p.name)); item.appendChild(badge);
      const txt = el('div', 'driver-txt'); txt.appendChild(el('b', null, p.name)); txt.appendChild(el('small', null, active ? '当前档案 · 实时对话已绑定' : '点击切换读取此档案')); item.appendChild(txt);
      const select = el('button', 'driver-select'); select.type = 'button'; select.setAttribute('aria-label', '切换到 ' + p.name); select.title = '切换并读取此车手档案';
      select.addEventListener('click', async () => { if (active) return; try { const r = await post('/api/career/driver/select', {driver_id:p.id}); ST = Object.assign({}, ST, r.state); selectedSeason = null; editing = null; await refresh(r.state); toast('已切换到 ' + p.name + '，实时对话使用独立历史'); } catch(e) { toast(e.message,'error'); } });
      item.appendChild(select); box.appendChild(item);
    });
  }
  function renderWorkspace() {
    const ws = $('workspace'); clear(ws).classList.remove('ws-loading');
    if (!ST.career) {
      const wrap = el('div', 'ws-inner'); const card = el('div', 'empty-card empty-hero');
      card.appendChild(el('span', 'eyebrow', 'NO DRIVER SELECTED')); card.appendChild(el('h2', null, '建立第一位车手的生涯档案'));
      card.appendChild(el('p', null, '每个车手拥有完全独立的一份长期记忆文件，包含多个赛季的积分榜、研发性能和分站成绩。切换车手时 AI 只读取对应历史；实时遥测与语音对话不受影响。'));
      const acts = el('div', 'empty-actions'); acts.appendChild(btn('新建车手档案','btn--orange btn--lg', () => openDriverForm(null))); card.appendChild(acts); wrap.appendChild(card); ws.appendChild(wrap); return;
    }
    const c = ST.career; const wrap = el('div', 'ws-inner'); ws.appendChild(wrap);
    // Hero
    const hero = el('section', 'driver-hero');
    hero.appendChild(el('div', 'driver-badge', initials(c.profile.display_name)));
    const main = el('div', 'dh-main'); main.appendChild(el('span', 'eyebrow', 'DRIVER CAREER ARCHIVE · 独立长期记忆'));
    main.appendChild(el('h2', null, c.profile.display_name));
    main.appendChild(el('p', 'dh-team', [c.profile.team || '未填写车队', c.profile.car_number ? '车号 ' + c.profile.car_number : '', c.seasons.length + ' 个赛季'].filter(Boolean).join(' · ')));
    if (c.profile.notes) main.appendChild(el('p', 'dh-notes', c.profile.notes));
    hero.appendChild(main);
    const stats = el('div', 'dh-stats');
    [['赛季',c.seasons.length],['分站',c.seasons.reduce((a,s)=>a+s.rounds.length,0)],['截图证据',c.attachments.length]].forEach(([k,v]) => { const d=el('div','dh-stat'); d.appendChild(el('b',null,String(v))); d.appendChild(el('small',null,k)); stats.appendChild(d); });
    hero.appendChild(stats);
    const acts = el('div', 'dh-actions'); acts.appendChild(btn('编辑车手资料','btn--ghost btn--sm', () => openDriverForm(c.profile))); acts.appendChild(btn('导出此车手','btn--ghost btn--sm', exportCareer)); acts.appendChild(btn('删除','btn--quiet-danger btn--sm', deleteDriver)); hero.appendChild(acts); wrap.appendChild(hero);
    // Seasons
    const sec = el('section', 'season-section'); const sh = el('div', 'section-bar');
    const st = el('div', 'section-title'); st.appendChild(el('span', 'eyebrow', 'SEASON ARCHIVE')); st.appendChild(el('h3', null, '赛季档案')); sh.appendChild(st);
    const shacts = el('div', 'sh-actions'); shacts.appendChild(btn('＋ 新增赛季','btn--paper btn--sm', () => openSeasonForm(null))); sh.appendChild(shacts); sec.appendChild(sh); wrap.appendChild(sec);
    if (!c.seasons.length) { const empty = el('div','empty-card'); empty.appendChild(el('h3',null,'尚未添加赛季')); empty.appendChild(el('p',null,'先建立 2025 或其他历史赛季，再上传积分榜、研发性能或分站成绩截图。')); const a=el('div','empty-actions'); a.appendChild(btn('添加首个赛季','btn--orange',()=>openSeasonForm(null))); empty.appendChild(a); sec.appendChild(empty); return; }
    const tabs = el('div', 'season-tabs'); tabs.setAttribute('role','tablist');
    c.seasons.slice().reverse().forEach(s => { const t=el('button','season-tab'+(s.id===selectedSeason?' is-active':'')); t.type='button'; t.setAttribute('role','tab'); t.setAttribute('aria-selected', s.id===selectedSeason?'true':'false'); t.appendChild(el('span','st-year',s.year||'—')); t.appendChild(el('span','st-main',s.label)); const stat=el('span','status-pill',s.status==='active'?'进行中':s.status==='completed'?'已完成':'历史'); t.appendChild(stat); t.addEventListener('click',()=>{ selectedSeason=s.id; editing=null; renderWorkspace(); }); tabs.appendChild(t); });
    sec.appendChild(tabs);
    const season = currentSeason(); if (season) wrap.appendChild(renderSeason(season));
  }
  function renderSeason(s) {
    const frag = document.createDocumentFragment();
    const head = el('div', 'season-head');
    head.appendChild(el('div', 'season-info')); head.appendChild(el('h3', null, s.label));
    const meta = el('div', 'sh-meta'); meta.appendChild(el('span', null, '年份 ' + (s.year||'—'))); meta.appendChild(el('span', null, '系列 ' + (s.series||'F1'))); if (s.team) meta.appendChild(el('span', null, '车队 ' + s.team)); meta.appendChild(el('span', null, s.status==='active'?'进行中':s.status==='completed'?'已完成':'历史')); head.appendChild(meta);
    if (s.notes) head.appendChild(el('p', 'sh-notes', s.notes));
    const acts = el('div', 'sh-actions'); acts.appendChild(btn('编辑赛季','btn--ghost btn--sm',()=>openSeasonForm(s))); acts.appendChild(btn('导出赛季','btn--ghost btn--sm',()=>exportSeason(s.id))); acts.appendChild(btn('删除赛季','btn--quiet-danger btn--sm',()=>deleteSeason(s))); head.appendChild(acts); frag.appendChild(head);
    // document blocks
    for (const dt of ['standings','performance']) frag.appendChild(renderDocBlock(s, dt, null, s[dt]));
    frag.appendChild(renderRoundsBlock(s));
    return frag;
  }
  function sourceLine(doc) { const parts=[]; if(doc.source) parts.push(doc.source.type==='vision'?'来源：视觉识图':'来源：手工编辑'); if(doc.confidence!==null && doc.confidence!==undefined) parts.push('置信度 '+Math.round(doc.confidence*100)+'%'); if(doc.source && doc.source.updated_at) parts.push('更新 '+fmtDate(doc.source.updated_at)); return parts.join(' · '); }
  function renderDocBlock(season, docType, round, doc) {
    const key = season.id + ':' + docType + ':' + (round ? round.id : '');
    const meta = DOCMETA[docType]; const sec = el('section', 'ledger-doc'); sec.dataset.docKey = key;
    const hd = el('div', 'doc-head');
    const tw = el('div', 'doc-title-wrap'); const ico = el('span', 'doc-ico', docType==='standings'?'积分':docType==='performance'?'性能':'分站'); tw.appendChild(ico);
    const tt = el('div'); tt.appendChild(el('span', 'eyebrow', meta.eyebrow)); tt.appendChild(el('h4', 'doc-title', round ? ('R' + round.round + ' · ' + round.name + ' — ' + meta.title) : meta.title)); tt.appendChild(el('p', 'doc-brief', round ? '保存本站比赛成绩、发车与积分等页面可见信息' : meta.sub)); tw.appendChild(tt); hd.appendChild(tw);
    const acts = el('div', 'doc-actions');
    if (!editing || editing.key !== key) {
      if (doc) acts.appendChild(btn('快捷编辑','btn--ghost btn--sm',()=>{ editing={key, doc:JSON.parse(JSON.stringify(doc))}; renderWorkspace(); }));
      const vb = btn(doc?'重新识图':'添加截图并识别','btn--orange btn--sm',()=>openVision(docType, season.id, round ? round.id : null)); acts.appendChild(vb);
      if (!doc) acts.appendChild(btn('手工新建','btn--ghost btn--sm',()=>{ editing={key, doc:templateDoc(docType)}; renderWorkspace(); }));
      if (doc) acts.appendChild(btn('清除','btn--quiet-danger btn--sm',()=>clearDoc(season.id, docType, round ? round.id : null)));
    }
    hd.appendChild(acts); sec.appendChild(hd);
    if (!doc && (!editing || editing.key !== key)) { const empty=el('div','doc-empty'); empty.appendChild(el('b',null,'尚未录入')); empty.appendChild(el('p',null,'点击「添加截图并识别」，或手工新建一份表格。识图是独立的视觉 API 对话，不会进入实时无线电。')); sec.appendChild(empty); return sec; }
    if (editing && editing.key === key) { sec.appendChild(renderEditor(season, docType, round, editing.doc, key)); return sec; }
    const metaLine = el('div', 'ld-meta'); metaLine.appendChild(el('span', 'source-badge', sourceLine(doc))); if (doc.period) metaLine.appendChild(el('span', null, '周期：'+doc.period)); sec.appendChild(metaLine);
    sec.appendChild(renderTables(doc));
    if (doc.uncertainties && doc.uncertainties.length) { const w=el('div','ld-warning ld-warning--compact'); w.appendChild(el('b',null,'需要人工核对：')); w.appendChild(el('span',null,doc.uncertainties.join('；'))); sec.appendChild(w); }
    if (doc.notes && doc.notes.length) { const n=el('div','ld-notes'); n.textContent='备注：'+doc.notes.join('；'); sec.appendChild(n); }
    return sec;
  }
  function renderTables(doc) {
    const box = el('div', 'doc-table-wrap'); const tables = el('div', 'ld-table'); 
    doc.tables.forEach((t, ti) => {
      if (ti) box.appendChild(el('div', 'doc-brief', ''));
      const card = el('div', 'ledger-doc'); card.style.padding='12px 14px'; card.style.marginBottom='12px'; card.style.background='rgba(255,255,255,.025)';
      card.appendChild(el('h5', 'doc-title', t.title));
      const wrap = el('div', 'doc-table-wrap'); wrap.style.marginTop='8px'; const tb = el('table', 'ld-table-el'); tb.style.width='100%';
      const thead = el('thead'); const hr = el('tr'); t.columns.forEach(c => hr.appendChild(el('th', null, c.label))); thead.appendChild(hr); tb.appendChild(thead);
      const tbody = el('tbody'); t.rows.forEach(row => { const tr=el('tr'); t.columns.forEach(c => { const v=row[c.key]; tr.appendChild(el('td', v===null||v===undefined?'is-null':'', v===null||v===undefined?'—':String(v))); }); tbody.appendChild(tr); }); tb.appendChild(tbody); wrap.appendChild(tb); card.appendChild(wrap); box.appendChild(card);
    });
    return box;
  }
  function roundColumns(prefix, count) {
    const codes=['AUS','CHN','JPN','BHR','SAU','MIA','MCO','ESP','CAN','AUT','AUT','GBR','BEL','HUN','NLD','ITA','AZE','SGP','USA','MEX','BRA','VGS','QAT','UAE'];
    return Array.from({length:count},(_,i)=>({key:prefix+String(i+1).padStart(2,'0'),label:codes[i]||('R'+(i+1))}));
  }
  function templateDoc(dt) {
    if (dt==='standings') {
      const cols=[{key:'driver',label:'车手'},{key:'team',label:'车队'},...roundColumns('r',24),{key:'total_points',label:'TOT'}];
      const row=Object.fromEntries(cols.map(c=>[c.key,c.key==='driver'||c.key==='team'?'':null])); row.total_points=0;
      return {document_type:dt,title:'Standings',period:'',tables:[{key:'race_standings',title:'Season N · 正赛名次矩阵',columns:cols,rows:[row]}],notes:[],confidence:null,uncertainties:[]};
    }
    if (dt==='performance') return {document_type:dt,title:'R&D · PERFORMANCE · Progress History',period:'',tables:[{key:'rnd_progress_teams',title:'R&D Performance · 车队图例与相对走势',columns:[{key:'legend_order',label:'图例顺序'},{key:'team',label:'车队'},{key:'line_color',label:'曲线颜色'},{key:'trend',label:'可见相对走势'}],rows:[{legend_order:1,team:'',line_color:'',trend:''}]},{key:'rnd_progress_axis',title:'R&D Performance · 横轴刻度与底部名次',columns:[{key:'tick',label:'生涯比赛场次'},{key:'bottom_result',label:'底部名次原文'}],rows:[{tick:1,bottom_result:null}]}],notes:[],confidence:null,uncertainties:[]};
    return {document_type:dt,title:'正赛成绩',period:'',tables:[{key:'race_result',title:'正赛成绩',columns:[{key:'finish_position',label:'名次'},{key:'driver',label:'车手'},{key:'team',label:'车队'},{key:'points',label:'积分'}],rows:[{finish_position:1,driver:'',team:'',points:0}]}],notes:[],confidence:null,uncertainties:[]};
  }
  function propField(label, value, onInput, multiline, placeholder) {
    const l = el('label', 'de-field'); l.appendChild(el('span', 'field-label', label));
    const n = multiline ? el('textarea','de-textarea') : el('input','de-input'); if (!multiline) n.type='text'; n.value = value===null||value===undefined?'':String(value); if (placeholder) n.placeholder=placeholder;
    n.addEventListener('input', ()=>onInput(n.value)); l.appendChild(n); return l;
  }
  function renderEditor(season, docType, round, doc, key) {
    const ed = el('div', 'doc-editor');
    const grid = el('div', 'de-extra-grid'); grid.appendChild(propField('文档标题',doc.title,v=>doc.title=v,false)); grid.appendChild(propField('周期 / 截至轮次',doc.period,v=>doc.period=v,false)); ed.appendChild(grid);
    doc.tables.forEach((t, ti) => {
      const box = el('div', 'de-table'); const th = el('div', 'de-table-head'); th.appendChild(el('b', 'de-table-title', t.title)); const rem = btn('删除整表','de-mini-btn de-mini-btn--danger btn--sm',()=>{ doc.tables.splice(ti,1); renderWorkspace(); }); th.appendChild(rem); box.appendChild(th);
      t.columns.forEach((c, ci) => {
        const group = el('div', 'de-col'); const gh = el('div', 'de-table-head'); const inp = el('input', 'de-col-input'); inp.type='text'; inp.value=c.label; inp.addEventListener('input',()=>{ c.label=inp.value; }); gh.appendChild(inp); gh.appendChild(btn('删列','de-mini-btn de-mini-btn--danger btn--sm',()=>{ if(t.columns.length<=1){toast('至少保留一列','error');return;} const ck=c.key; t.columns.splice(ci,1); t.rows.forEach(r=>delete r[ck]); renderWorkspace(); })); group.appendChild(gh);
        t.rows.forEach((row,ri) => { const line=el('div','de-row'); line.appendChild(el('span','de-rowno',String(ri+1))); const inp2=el('input','de-input de-cell'); inp2.type='text'; const v=row[c.key]; inp2.value=v===null||v===undefined?'':String(v); inp2.addEventListener('input',()=>{ const s=inp2.value; if(s==='') row[c.key]=null; else if(/^-?\d+(\.\d+)?$/.test(s)) row[c.key]=Number(s); else row[c.key]=s; }); line.appendChild(inp2); line.appendChild(btn('×','de-mini-btn de-mini-btn--danger',()=>{ t.rows.splice(ri,1); if(!t.rows.length) t.rows.push(Object.fromEntries(t.columns.map(c=>[c.key,null]))); renderWorkspace(); })); group.appendChild(line); }); group.appendChild(btn('＋ 增行','de-mini-btn',()=>{ t.rows.push(Object.fromEntries(t.columns.map(c=>[c.key,null]))); renderWorkspace(); })); box.appendChild(group);
      });
      ed.appendChild(box);
    });
    const addT = btn('＋ 添加数据表','de-mini-btn',()=>{ const i=doc.tables.length+1; const cols=[{key:'c1',label:'列 1'},{key:'c2',label:'列 2'},{key:'c3',label:'列 3'}]; doc.tables.push({key:'table_'+i,title:'数据表 '+i,columns:cols,rows:[Object.fromEntries(cols.map(c=>[c.key,'']))]}); renderWorkspace(); }); ed.appendChild(addT);
    const extra = el('div', 'de-extra-grid'); ed.appendChild(extra);
    const foot = el('div', 'doc-actions'); foot.style.marginTop='12px'; foot.appendChild(btn('保存修改','btn--orange btn--sm',()=>saveEditedDoc(season,docType,round,doc,key))); foot.appendChild(btn('取消','btn--ghost btn--sm',()=>{ editing=null; renderWorkspace(); })); ed.appendChild(foot); return ed;
  }
  async function saveEditedDoc(season, docType, round, doc, key) {
    if (!doc.tables.length || doc.tables.some(t=>!t.rows.length)) { toast('至少保留一个数据表，每表至少一行','error'); return; }
    try { const payload={season_id:season.id,doc_type:docType,document:doc}; if(round) payload.round_id=round.id; const r=await post('/api/career/document/save',payload); ST = Object.assign({}, ST, r.state); editing=null; selectedSeason=season.id; render(); toast('已保存，下一次 AI 对话立即使用最新档案'); } catch(e) { toast(e.message,'error'); }
  }
  function renderRoundsBlock(s) {
    const sec = el('section', 'ledger-doc rounds-block');
    const hd = el('div', 'doc-head'); const tw=el('div','doc-title-wrap'); tw.appendChild(el('span','doc-ico','站')); const tt=el('div'); tt.appendChild(el('span','eyebrow','GRAND PRIX LOG')); tt.appendChild(el('h4','doc-title','分站成绩与历史截图')); tt.appendChild(el('p','doc-brief','逐站添加截图或手工录入，构成车手生涯的完整赛季轨迹')); tw.appendChild(tt); hd.appendChild(tw); const acts=el('div','doc-actions'); acts.appendChild(btn('＋ 添加分站','btn--orange btn--sm',()=>openRoundForm(null))); hd.appendChild(acts); sec.appendChild(hd);
    if (!s.rounds.length) { const e=el('div','doc-empty'); e.appendChild(el('b',null,'尚无分站记录')); e.appendChild(el('p',null,'添加一个分站后，可为该站上传成绩截图或手工填写。')); sec.appendChild(e); return sec; }
    s.rounds.forEach(r => { const card=el('div','round-card'); card.style.marginBottom='16px'; const rh=el('div','round-head'); const info=el('div','round-info'); info.appendChild(el('span','round-id','R'+(r.round||'?'))); info.appendChild(el('b',null,r.name||'分站')); rh.appendChild(info); const ra=el('div','round-actions'); ra.appendChild(btn('编辑分站','btn--ghost btn--sm',()=>openRoundForm(r))); ra.appendChild(btn('删除','btn--quiet-danger btn--sm',()=>deleteRound(r))); rh.appendChild(ra); card.appendChild(rh); if(r.notes) card.appendChild(el('p','sh-notes',r.notes)); card.appendChild(renderDocBlock(s,'race_result',r,r.race_result)); sec.appendChild(card); });
    return sec;
  }

  // ------------------------------------------------------------ forms / confirm
  function openForm(cfg) {
    $('formTitle').textContent = cfg.title; $('formKicker').textContent = cfg.kicker || 'EDIT RECORD'; $('formSub').textContent = cfg.sub || cfg.subtitle || ''; $('formSubmit').textContent = cfg.submitText || '保存'; $('formError').hidden = true; const box=clear($('formFields'));
    cfg.fields.forEach(f => {
      const label=el('label','field'); label.appendChild(el('span','field-label',f.label + (f.required?' *':'')));
      let input; if(f.type==='textarea'){ input=el('textarea','textarea'); input.rows=f.rows||3; } else if(f.type==='select'){ input=el('select','input'); (f.options||[]).forEach(o=>{const op=el('option',null,o.label||o); op.value=o.value!==undefined?o.value:o; input.appendChild(op);}); } else { input=el('input','input'); input.type='text'; }
      input.name=f.name; input.value=f.value===null||f.value===undefined?'':String(f.value); if(f.placeholder) input.placeholder=f.placeholder; if(f.required) input.required=true; label.appendChild(input); if(f.hint) label.appendChild(el('small','field-hint',f.hint)); box.appendChild(label);
    });
    formSubmit=async (values)=>{ if(busy)return; busy=true; $('formSubmit').disabled=true; $('formError').hidden=true; try { await cfg.onSubmit(values); $('formRoot').hidden=true; } catch(e) { $('formError').textContent=e.message||String(e); $('formError').hidden=false; } finally { busy=false; $('formSubmit').disabled=false; } };
    $('formRoot').hidden=false; const first=box.querySelector('input,textarea,select'); if(first) setTimeout(()=>first.focus(),40);
  }
  function closeForm(){ $('formRoot').hidden=true; formSubmit=null; }
  $('recordForm').addEventListener('submit', ev=>{ ev.preventDefault(); if(!formSubmit)return; const v={}; $('formFields').querySelectorAll('input,textarea,select').forEach(n=>{ if(n.name) v[n.name]=n.value; }); formSubmit(v); });
  $('formCancel').addEventListener('click', closeForm); $('formBackdrop').addEventListener('click', closeForm);
  function openConfirm(cfg) { $('confirmTitle').textContent=cfg.title||'确认操作？'; $('confirmText').textContent=cfg.text||''; $('confirmKicker').textContent=cfg.kicker||'PLEASE CONFIRM'; $('confirmOk').textContent=cfg.okText||'确认'; $('confirmOk').className='btn '+(cfg.danger?'btn--danger':'btn--orange'); confirmOk=cfg.onOk; $('confirmRoot').hidden=false; }
  function closeConfirm(){ $('confirmRoot').hidden=true; confirmOk=null; }
  $('confirmCancel').addEventListener('click',closeConfirm); $('confirmBackdrop').addEventListener('click',closeConfirm); $('confirmOk').addEventListener('click',async()=>{ const fn=confirmOk; if(!fn)return; $('confirmOk').disabled=true; try{ await fn(); } catch(e){ toast(e.message||String(e),'error'); } finally{$('confirmOk').disabled=false; closeConfirm();} });

  function openDriverForm(profile) {
    const edit=!!profile; const c=ST.career;
    openForm({title:edit?'编辑车手资料':'新建车手档案',kicker:edit?'EDIT DRIVER':'NEW DRIVER',sub:edit?'修改资料不会切换车手；保存后生涯记忆立即更新。':'每个车手有独立的一份生涯档案文件；创建后自动切换，实时对话会进入新手手的独立历史。',submitText:edit?'保存资料':'创建并切换',
      fields:[{name:'display_name',label:'车手名称',value:edit?c.profile.display_name:'',required:true,placeholder:'例如：玩家的车手名'},{name:'team',label:'车队',value:edit?c.profile.team:'',placeholder:'例如：Ferrari / My Team'},{name:'car_number',label:'车号',value:edit?c.profile.car_number:'',placeholder:'例：16'},{name:'notes',label:'备注',type:'textarea',value:edit?c.profile.notes:'',placeholder:'驾驶风格、目标、习惯等，可稍后编辑'}],
      onSubmit: async v => { const r=edit?await post('/api/career/driver/update',Object.assign({driver_id:c.driver_id},v)):await post('/api/career/driver/create',v); editing=null; selectedSeason=null; ST = Object.assign({}, ST, r.state); render(); toast(r.message||'已保存'); }
    });
  }
  function openSeasonForm(season) {
    const edit=!!season;
    openForm({title:edit?'编辑赛季':'新增赛季',kicker:'SEASON RECORD',sub:'一个车手的所有赛季都保存在同一份生涯文件；新赛季默认作为当前档案。',submitText:edit?'保存赛季':'添加赛季',
      fields:[{name:'label',label:'赛季名称',value:edit?season.label:'',required:true,placeholder:'例如：2025 新秀赛季 / 2024 F2'},{name:'year',label:'年份',value:edit?season.year:String(new Date().getFullYear()),placeholder:'2025'},{name:'series',label:'系列',value:edit?season.series:'F1',placeholder:'F1 / F2 / F3'},{name:'team',label:'效力车队',value:edit?season.team:'',placeholder:'可选'},{name:'status',label:'状态',type:'select',value:edit?season.status:'active',options:[{value:'active',label:'进行中 / 当前赛季'},{value:'completed',label:'已完成'},{value:'historical',label:'历史归档'}]},{name:'notes',label:'赛季备注',type:'textarea',value:edit?season.notes:'',placeholder:'赛季目标、规则、辅助设置等'}],
      onSubmit: async v => { const r=edit?await post('/api/career/season/update',Object.assign({season_id:season.id},v)):await post('/api/career/season/create',v); ST = Object.assign({}, ST, r.state); if(r.season) selectedSeason=r.season.id; editing=null; render(); toast(r.message||'已保存'); }
    });
  }
  function openRoundForm(round) {
    const season=currentSeason(); if(!season)return; const edit=!!round;
    openForm({title:edit?'编辑分站':'添加分站',kicker:'GRAND PRIX RECORD',sub:season.label+' · 可记录每站名称、轮次和成绩截图。',submitText:edit?'保存分站':'添加分站',
      fields:[{name:'round',label:'轮次 / 站号',value:edit?round.round:String(season.rounds.length+1),placeholder:'1 / Sprint 等'},{name:'name',label:'分站名称',value:edit?round.name:'',required:true,placeholder:'例如：澳大利亚大奖赛 / 巴林大奖赛'},{name:'notes',label:'分站备注',type:'textarea',value:edit?round.notes:'',placeholder:'赛道、天气、策略或结果备注'}],
      onSubmit: async v => { const r=edit?await post('/api/career/round/update',Object.assign({season_id:season.id,round_id:round.id},v)):await post('/api/career/round/create',Object.assign({season_id:season.id},v)); ST = Object.assign({}, ST, r.state); selectedSeason=season.id; editing=null; render(); toast(r.message||'已保存'); }
    });
  }
  async function deleteDriver(){ const c=ST.career; if(!c)return; openConfirm({title:'删除车手档案？',text:'将永久删除「'+c.profile.display_name+'」的全部 '+c.seasons.length+' 个赛季、截图证据与长期记忆，无法恢复。建议先导出该车手备份。',danger:true,okText:'确认删除',onOk:async()=>{ const r=await post('/api/career/driver/delete',{driver_id:c.driver_id}); ST = Object.assign({}, ST, r.state); selectedSeason=null; editing=null; await refresh(r.state); toast(r.message||'已删除'); }}); }
  async function deleteSeason(s){ openConfirm({title:'删除赛季？',text:'将删除「'+s.label+'」的积分榜、研发性能、分站及证据引用，无法恢复。可先导出单赛季备份。',danger:true,okText:'删除赛季',onOk:async()=>{ const r=await post('/api/career/season/delete',{season_id:s.id}); ST = Object.assign({}, ST, r.state); selectedSeason=null; editing=null; render(); toast(r.message||'已删除'); }}); }
  async function deleteRound(r){ const s=currentSeason(); if(!s)return; openConfirm({title:'删除分站？',text:'将删除 '+r.name+' 的分站成绩与相关证据引用，无法恢复。',danger:true,okText:'删除分站',onOk:async()=>{ const res=await post('/api/career/round/delete',{season_id:s.id,round_id:r.id}); ST = Object.assign({}, ST, res.state); selectedSeason=s.id; editing=null; render(); toast(res.message||'已删除'); }}); }
  async function clearDoc(seasonId,dt,rid){ openConfirm({title:'清除这份档案？',text:'将清除该'+(dt==='standings'?'年度积分榜':dt==='performance'?'研发性能':'分站成绩')+'内容并立即对下一次 AI 对话生效；截图证据仍保留直到删除。',danger:true,okText:'确认清除',onOk:async()=>{ const b={season_id:seasonId,doc_type:dt}; if(rid)b.round_id=rid; const r=await post('/api/career/document/clear',b); ST = Object.assign({}, ST, r.state); selectedSeason=seasonId; editing=null; render(); toast(r.message||'已清除'); }}); }

  // ------------------------------------------------------------ vision
  function promptKey(dt){ return DOCMETA[dt].prompt; }
  function refreshVisionUI() {
    if(!vision.open) return; const ready=ST.vision && ST.vision.ready;
    $('visionStateBox').dataset.state = ready?'ready':'idle'; $('visionStateText').textContent = ready ? ('识图已就绪 · 独立对话 · 模型 ' + ST.vision.model + '（与实时语音互不混用）') : '尚未配置可用模型：请先在页面设置填写 API 与视觉模型；截图已选文件会保留。';
    const key=promptKey(vision.docType); const ta=$('visionPromptInput'); if(document.activeElement!==ta) ta.value=(ST.settings&&ST.settings[key])||''; $('visionPromptCount').textContent=String(ta.value.length);
    $('visionPromptType').textContent=DOCMETA[vision.docType].title; $('visionTitle').textContent='添加截图并识别'; $('visionSubtitle').textContent=DOCMETA[vision.docType].title+(vision.targetName?' · '+vision.targetName:'')+' · 最多20张/次'; const pn=$('visionPromptNote'); if(pn) pn.textContent=DOCMETA[vision.docType].note+' 固定 JSON 输出协议由后端自动追加且不可覆盖；此处只编辑内容提示词。'; renderVisionFiles();
    const running=!!(vision.job && vision.job.status==='running'||vision.job&&vision.job.status==='queued'); $('visionSubmitBtn').disabled=!vision.files.length||running; $('visionSubmitBtn').textContent=running?'识别中…':(vision.job&&vision.job.status==='error'?'重试识别':'开始识别');
    if(vision.job){ const j=vision.job; const state=j.status==='done'?'done':j.status==='error'?'error':'running'; $('visionJobBox').dataset.state=state; $('visionJobTitle').textContent=j.status==='done'?'识别完成并已写入档案':j.status==='error'?'识别失败 · 旧档案未被覆盖':'识图进行中 · 独立视觉对话'; $('visionJobDetail').textContent=j.message||j.error||''; } else { $('visionJobBox').dataset.state='idle'; $('visionJobTitle').textContent='等待添加截图'; $('visionJobDetail').textContent='选择截图后点击「开始识别」；同一赛季的积分榜滚动上/下半段、正赛/冲刺赛分类请在这一轮一起多选，程序会合并；图片会发送给已配置的视觉 API 并消耗额度。'; }
  }
  function fmtSize(n){ return n>1048576?(n/1048576).toFixed(1)+' MB':Math.max(1,Math.round(n/1024))+' KB'; }
  function renderVisionFiles(){
    const g=clear($('visionFileGrid')); $('visionFileCount').textContent=String(vision.files.length); $('visionFileSize').textContent=fmtSize(vision.files.reduce((a,f)=>a+f.file.size,0));
    vision.files.forEach((f,i)=>{ const card=el('div','file-card'); const img=el('img','file-thumb'); img.alt=f.file.name; img.src=f.url; card.appendChild(img); const info=el('div','file-info'); info.appendChild(el('b',null,f.file.name)); info.appendChild(el('small',null,fmtSize(f.file.size))); card.appendChild(info); card.appendChild(btn('×','file-remove',()=>{ URL.revokeObjectURL(f.url); vision.files.splice(i,1); if(!vision.files.length&&vision.job&&vision.job.status!=='running')vision.job=null; refreshVisionUI(); })); g.appendChild(card); });
  }
  function addVisionFiles(list){ const incoming=Array.from(list||[]); for(const file of incoming){ if(vision.files.length>=20){ toast('每次最多 20 张截图，请分批上传','error'); break; } if(!['image/png','image/jpeg','image/webp'].includes(file.type)){ toast(file.name+'：仅支持 PNG/JPG/WebP','error'); continue; } if(file.size>15*1024*1024){ toast(file.name+'：超过 15MB','error'); continue; } vision.files.push({file,url:URL.createObjectURL(file)}); } if(vision.job&&vision.job.status!=='running'&&vision.job.status!=='queued')vision.job=null; refreshVisionUI(); }
  function openVision(docType, seasonId, roundId){ const s=ST.career.seasons.find(x=>x.id===seasonId); const round=roundId&&s?s.rounds.find(r=>r.id===roundId):null; vision.open=true; vision.docType=docType; vision.seasonId=seasonId; vision.roundId=roundId||null; vision.targetName=round?('R'+round.round+' '+round.name):s.label; if(!vision.job||vision.job.status!=='running'&&vision.job.status!=='queued'){ vision.files.forEach(f=>URL.revokeObjectURL(f.url)); vision.files=[]; vision.job=null; } $('visionPromptBadge').dataset.state='saved'; $('visionPromptBadge').textContent='已保存'; $('visionRoot').hidden=false; refreshVisionUI(); }
  function closeVision(){ vision.open=false; $('visionRoot').hidden=true; }
  async function submitVision(){
    if(busy)return; if(!vision.files.length){toast('请先添加至少一张截图','error');return;} if(!vision.seasonId)return;
    const s=ST.career.seasons.find(x=>x.id===vision.seasonId); const round=vision.roundId&&s?s.rounds.find(r=>r.id===vision.roundId):null; const existing=round?round.race_result:s[vision.docType];
    const start=async()=>{ const fd=new FormData(); fd.append('doc_type',vision.docType); fd.append('season_id',vision.seasonId); if(vision.roundId)fd.append('round_id',vision.roundId); fd.append('driver_id',ST.active_id); vision.files.forEach(f=>fd.append('files',f.file,f.file.name)); busy=true; refreshVisionUI(); try{ const r=await api('/api/vision/extract',{method:'POST',body:fd,allowFail:true}); if(!r.ok){ vision.job={status:'error',message:r.message||'提交失败'}; refreshVisionUI(); return; } vision.job=r.job; ST = Object.assign({}, ST, r.state); refreshVisionUI(); render(); pollVision(r.job.id); }catch(e){ vision.job={status:'error',message:e.message||String(e)}; refreshVisionUI(); } finally{busy=false;} };
    if(existing) openConfirm({title:'替换已有档案？',text:'本次识别成功后会以新内容整体替换当前「'+DOCMETA[vision.docType].title+'」。请确认上传的是最新、完整的截图；失败不会覆盖旧内容。',okText:'继续识别',onOk:start}); else start();
  }
  function pollVision(jobId){
    if(vision.poll) clearTimeout(vision.poll);
    const tick=async()=>{ try{ const r=await api('/api/vision/jobs/'+encodeURIComponent(jobId)); vision.job=r.job; ST = Object.assign({}, ST, r.state); if(vision.open) refreshVisionUI(); render(); if(r.job.status==='done'){ toast('识图完成，已写入 '+DOCMETA[r.job.doc_type].title+'；可继续快捷编辑核对'); return; } if(r.job.status==='error'){ toast(r.job.error||'识图失败，旧档案未被覆盖','error'); return; } }catch(e){ vision.job={status:'error',message:e.message||String(e)}; if(vision.open)refreshVisionUI(); return; } vision.poll=setTimeout(tick,1100); }; tick();
  }
  async function saveVisionPrompt(){ const key=promptKey(vision.docType); const val=$('visionPromptInput').value.trim(); if(!val){toast('提示词不能为空','error');return;} try{ const r=await post('/api/settings',{[key]:val}); ST.settings=Object.assign({},ST.settings,r.settings); $('visionPromptBadge').dataset.state='saved'; $('visionPromptBadge').textContent='已保存'; fillSettings(); toast('识图提示词已保存，下一次识图使用新内容'); }catch(e){toast(e.message,'error');} }
  $('visionFileInput').addEventListener('change',e=>{ addVisionFiles(e.target.files); e.target.value=''; });
  $('visionDropzone').addEventListener('click',()=>$('visionFileInput').click()); $('visionDropzone').addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();$('visionFileInput').click();}});
  ['dragenter','dragover'].forEach(n=>$('visionDropzone').addEventListener(n,e=>{e.preventDefault();$('visionDropzone').classList.add('is-dragover');})); ['dragleave','drop'].forEach(n=>$('visionDropzone').addEventListener(n,e=>{e.preventDefault();$('visionDropzone').classList.remove('is-dragover');})); $('visionDropzone').addEventListener('drop',e=>addVisionFiles(e.dataTransfer.files));
  $('visionClearFiles').addEventListener('click',()=>{vision.files.forEach(f=>URL.revokeObjectURL(f.url));vision.files=[];if(vision.job&&vision.job.status!=='running')vision.job=null;refreshVisionUI();}); $('visionSubmitBtn').addEventListener('click',submitVision); $('visionCloseBtn').addEventListener('click',closeVision); $('visionCancelBtn').addEventListener('click',closeVision); $('visionBackdrop').addEventListener('click',closeVision);
  $('visionPromptInput').addEventListener('input',e=>{$('visionPromptCount').textContent=String(e.target.value.length);$('visionPromptBadge').dataset.state='dirty';$('visionPromptBadge').textContent='未保存';}); $('visionPromptSaveBtn').addEventListener('click',saveVisionPrompt); $('visionPromptResetBtn').addEventListener('click',async()=>{ try{const r=await post('/api/settings/vision-prompts/reset',{}); ST.settings=Object.assign({},ST.settings,r.settings); fillSettings(); refreshVisionUI(); toast('三段识图提示词已恢复默认预置版');}catch(e){toast(e.message,'error');} });

  // ------------------------------------------------------------ drawer/settings
  function fillSettings(){
    if(!ST||!ST.settings)return; const s=ST.settings;
    if(document.activeElement!==$('visionModelInput')) $('visionModelInput').value=s.vision_model||'';
    if($('thinkingModeInput') && document.activeElement!==$('thinkingModeInput')) $('thinkingModeInput').value=s.thinking_mode||'auto';
    document.querySelectorAll('input[name="notify_mode"]').forEach(r=>{r.checked=r.value===(s.career_notify_mode||'race_only');});
    [['standings','prompt_standings'],['performance','prompt_performance'],['race_result','prompt_race_result']].forEach(([dt,k])=>{ const ta=$('promptInput-'+dt); if(ta && document.activeElement!==ta) ta.value=s[k]||''; const cnt=$('promptCount-'+dt); if(cnt)cnt.textContent=String((ta&&ta.value||'').length); });
    const c=ST.career; $('ioCareerHint').textContent=c?('导出「'+c.profile.display_name+'」的全部赛季、文档与截图证据（.gmcareer.zip）。'):'请先选择或创建车手档案。'; $('exportCareerBtn').disabled=!c; const ssn=currentSeason(); $('ioSeasonHint').textContent=ssn?('导出当前赛季「'+ssn.label+'」、分站与证据（.gmseason.zip）。'):'当前车手还没有赛季。'; $('exportSeasonBtn').disabled=!ssn; $('ioSeasonImportHint').textContent=c?('把 .gmseason.zip 复制到当前车手「'+c.profile.display_name+'」下作为新赛季。'):'导入前请先选择车手档案。'; $('importSeasonBtn').disabled=!c;
  }
  function openDrawer(tab){ $('drawerRoot').hidden=false; selectDrawerTab(tab||'vision'); fillSettings(); }
  function closeDrawer(){ $('drawerRoot').hidden=true; }
  function selectDrawerTab(tab){ document.querySelectorAll('.dtab').forEach(b=>{const on=b.dataset.dtab===tab;b.classList.toggle('is-active',on);b.setAttribute('aria-selected',on?'true':'false');b.tabIndex=on?0:-1;}); document.querySelectorAll('.dpanel').forEach(p=>{const on=p.dataset.dpanel===tab;p.classList.toggle('is-active',on); if(on)p.removeAttribute('hidden'); else p.setAttribute('hidden','');}); }
  $('openSettingsBtn').addEventListener('click',()=>openDrawer('vision')); $('openIoBtn').addEventListener('click',()=>openDrawer('io')); $('drawerCloseBtn')?.addEventListener('click',closeDrawer); $('drawerClose').addEventListener('click',closeDrawer); $('drawerCloseFoot').addEventListener('click',closeDrawer); $('drawerBackdrop').addEventListener('click',closeDrawer); document.querySelectorAll('.dtab').forEach(b=>b.addEventListener('click',()=>selectDrawerTab(b.dataset.dtab)));
  $('newDriverBtn').addEventListener('click',()=>openDriverForm(null));
  $('saveVisionBtn').addEventListener('click',async()=>{ try{const r=await post('/api/settings',{vision_model:$('visionModelInput').value.trim(),thinking_mode:$('thinkingModeInput').value}); ST.settings=Object.assign({},ST.settings,r.settings); $('visionSaveState').textContent='已保存 · 思考档位 '+($('thinkingModeInput').selectedOptions[0]?.textContent||$('thinkingModeInput').value); await refresh(); toast('视觉模型与思考档位设置已保存'); }catch(e){$('visionSaveState').textContent=e.message;toast(e.message,'error');} });
  $('saveNotifyBtn').addEventListener('click',async()=>{ const on=document.querySelector('input[name="notify_mode"]:checked'); if(!on)return; try{const r=await post('/api/settings',{career_notify_mode:on.value}); ST.settings=Object.assign({},ST.settings,r.settings); $('notifySaveState').textContent='已保存，下一场完赛起生效'; toast('赛后提醒时机已保存'); }catch(e){$('notifySaveState').textContent=e.message;toast(e.message,'error');} });
  ['standings','performance','race_result'].forEach(dt=>{ const k='promptInput-'+dt; $(k).addEventListener('input',()=>{ $('promptCount-'+dt).textContent=String($(k).value.length); $('promptBadge-'+dt).dataset.state='dirty'; $('promptBadge-'+dt).textContent='未保存'; }); const b=document.querySelector('[data-prompt-save="'+dt+'"]'); if(b)b.addEventListener('click',async()=>{ const key=promptKey(dt); const val=$(k).value.trim(); if(!val){toast('提示词不能为空','error');return;} try{const r=await post('/api/settings',{[key]:val}); ST.settings=Object.assign({},ST.settings,r.settings); $('promptBadge-'+dt).dataset.state='saved'; $('promptBadge-'+dt).textContent='已保存'; fillSettings(); toast(DOCMETA[dt].title+'识图提示词已保存');}catch(e){toast(e.message,'error');} }); });
  $('resetVisionPromptsBtn').addEventListener('click',()=>openConfirm({title:'恢复默认识图提示词？',text:'三段可编辑识图提示词会被替换为内置预置版；你的车手档案、生涯历史和比赛角色提示词不受影响。',okText:'恢复默认',onOk:async()=>{const r=await post('/api/settings/vision-prompts/reset',{}); ST.settings=Object.assign({},ST.settings,r.settings); fillSettings(); refreshVisionUI(); toast('已恢复默认识图提示词');}}));

  // ------------------------------------------------------------ IO
  function download(url, fallback){ const a=el('a'); a.href=url; a.download=''; a.style.display='none'; document.body.appendChild(a); a.click(); setTimeout(()=>a.remove(),1500); toast(fallback||'已开始下载'); }
  async function exportCareer(){ if(!ST.career){toast('请先选择车手','error');return;} download('/api/export/career?driver_id='+encodeURIComponent(ST.career.driver_id),'正在打包车手生涯（.gmcareer.zip）'); }
  async function exportSeason(sid){ if(!sid){toast('请先选择赛季','error');return;} download('/api/export/season?driver_id='+encodeURIComponent(ST.active_id)+'&season_id='+encodeURIComponent(sid),'正在打包单赛季（.gmseason.zip）'); }
  $('exportCareerBtn').addEventListener('click',exportCareer); $('exportSeasonBtn').addEventListener('click',()=>exportSeason(selectedSeason)); $('exportBackupBtn').addEventListener('click',()=>openConfirm({title:'导出完整备份？',text:'备份包含全部设置、API Key、车手生涯、截图证据和自定义素材，请妥善保管，切勿分享给他人。',okText:'导出完整备份',onOk:async()=>{download('/api/export/backup','正在打包完整备份（.gmbak.zip）');}}));
  async function importFile(scope,file){ if(!file)return; if(scope==='season'&&!ST.career){toast('请先选择目标车手','error');return;} try{ busy=true; const r=await api('/api/import/'+scope,{method:'POST',body:await file.arrayBuffer(),headers:{'Content-Type':'application/zip'},allowFail:true}); if(!r.ok){toast(r.message||'导入失败','error');return;} toast(r.message||'已导入'); if(scope==='backup'){setTimeout(()=>location.reload(),900);return;} await refresh(); }catch(e){toast(e.message||String(e),'error');} finally{busy=false;} }
  $('importCareerBtn').addEventListener('click',()=>{ if(!ST.career){openConfirm({title:'导入车手生涯？',text:'导入会新建一个车手档案并切换过去，不覆盖已有档案。',okText:'选择生涯包',onOk:()=>$('importCareerInput').click()});}else $('importCareerInput').click(); }); $('importCareerInput').addEventListener('change',e=>{const f=e.target.files[0];e.target.value='';if(f)openConfirm({title:'导入车手生涯包？',text:'将把 '+f.name+' 作为新的独立车手加入并切换过去；不覆盖现有车手和设置。',okText:'确认导入',onOk:()=>importFile('career',f)});});
  $('importSeasonBtn').addEventListener('click',()=>$('importSeasonInput').click()); $('importSeasonInput').addEventListener('change',e=>{const f=e.target.files[0];e.target.value='';if(f)openConfirm({title:'导入单赛季包？',text:'将把 '+f.name+' 作为新赛季复制到当前车手「'+(ST.career?ST.career.profile.display_name:'')+'」，不会覆盖已有赛季。',okText:'确认导入',onOk:()=>importFile('season',f)});});
  $('importBackupBtn').addEventListener('click',()=>$('importBackupInput').click()); $('importBackupInput').addEventListener('change',e=>{const f=e.target.files[0];e.target.value='';if(f)openConfirm({title:'恢复完整备份（高风险）',text:'即将用 '+f.name+' 替换本机全部设置、API Key、车手生涯、证据和素材。当前数据会被覆盖，建议先导出备份。确认继续？',okText:'替换并恢复',danger:true,onOk:()=>importFile('backup',f)});});
  document.addEventListener('keydown',e=>{ if(e.key!=='Escape')return; if(!$('confirmRoot').hidden)closeConfirm(); else if(!$('visionRoot').hidden&&!(vision.job&&(vision.job.status==='running'||vision.job.status==='queued')))closeVision(); else if(!$('formRoot').hidden)closeForm(); else if(!$('drawerRoot').hidden)closeDrawer(); });
  refresh();
})();
