/* ==========================================================================
   前端主逻辑

   一个贯穿全局的设计：**筛选条件在所有视图间共享**。
   你在搜索页筛出「深圳 + 本科 + 校招 + 会 Vue」之后，切到市场分析页，
   看到的就是这批岗位的薪资分布，而不是全库平均数。
   对求职者来说，「我要投的这类岗位是什么行情」远比「全国平均月薪」有用。
   ========================================================================== */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = Chart.esc;

const state = {
  view: 'radar',
  options: null,
  filter: {
    keyword: '', cities: [], industries: [], company_types: [], skills: [],
    education: [], education_min_rank: null, salary_min: null,
    experience_max: null, campus_only: false, intern_only: false,
    fresh_only: false, mt_only: false, exclude_expired: false,
    sort: 'relevance', page: 1, page_size: 20,
  },
  matchCities: new Set(),
  loaded: {},
  runTimer: null,
};

// ---------- API ----------
function qs(obj) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(obj)) {
    if (v === null || v === undefined || v === '' || v === false) continue;
    if (Array.isArray(v)) v.forEach(x => p.append(k, x));
    else p.append(k, v);
  }
  return p.toString();
}

async function api(path, params, opt = {}) {
  const url = path + (params && Object.keys(params).length ? '?' + qs(params) : '');
  const res = await fetch(url, { credentials: 'same-origin', ...opt });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (_) {}
    // 会话过期时把登录闸门放回来，而不是让每个面板各自弹一个 401 报错
    if (res.status === 401) Account.onUnauthorized();
    throw new Error(detail);
  }
  return res.json();
}

const post = (path, body) => api(path, null, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

// 分析类接口不需要分页参数，去掉以免干扰
function analyticsParams(extra = {}) {
  const { page, page_size, sort, ...rest } = state.filter;
  return { ...rest, ...extra };
}

function loading(el, msg = '加载中') {
  el.innerHTML = `<div class="loading"><span class="spin"></span>${esc(msg)}</div>`;
}
function errorBox(el, err) {
  el.innerHTML = `<div class="notice danger"><b>出错了</b><br>${esc(err.message || err)}</div>`;
}

// ==========================================================================
// 视图切换
// ==========================================================================
$('#tabs').addEventListener('click', e => {
  const btn = e.target.closest('.tab');
  if (!btn) return;
  switchView(btn.dataset.view);
});

function switchView(view) {
  state.view = view;
  $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.view === view));
  $$('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + view));
  window.scrollTo({ top: 0, behavior: 'smooth' });

  if (view === 'radar') renderRadar();
  if (view === 'market') renderMarket();
  if (view === 'skills') renderSkills();
  if (view === 'crawl') renderCrawl();
  if (view === 'account') AccountView.render();
}

// ==========================================================================
// 岗位雷达 —— 按 config/profile.yaml 的个人画像打分并分档
// ==========================================================================
const TIER_CLASS = {
  A_must_apply: 'ok', B_consider: 'brand',
  C_archive: '', X_excluded: 'danger',
};
const DIM_LABEL = {
  role_match: '职能', industry_match: '行业', graduate_window: '择业期',
  experience_fit: '经验', company_type: '公司', location: '地点',
};
const DIM_MAX = { role_match: 25, industry_match: 20, graduate_window: 20, experience_fit: 15, company_type: 10, location: 10 };

async function renderRadar(force) {
  if (state.loaded.radar && !force) return;
  state.loaded.radar = true;

  const box = $('#radar-list');
  loading(box, '正在按你的画像扫描岗位');

  try {
    const r = await api('/api/radar', {
      limit: 80,
      include_excluded: $('#radar-excluded')?.checked ?? true,
    });
    renderRadarProfile(r.profile);
    renderRadarCounts(r);
    renderRadarTimeline(r.timeline);
    renderRadarFlags(r.flag_stats, r.scanned);
    renderRadarList(r.items);
  } catch (e) {
    errorBox(box, e);
    $('#radar-profile').innerHTML = '';
  }
}

function renderRadarProfile(p) {
  if (!p) return;
  const warn = [];
  if (p.is_example) {
    warn.push(`当前用的是示例画像。复制 <code>config/profile.example.yaml</code> 为 <code>config/profile.yaml</code> 并改成你自己的情况，打分才有意义。`);
  }
  if (!p.credential_report_ready) {
    warn.push(`《国外学历学位认证书》未办妥 —— 国企/外企网申多为<b>必填项</b>，办理需数周，建议尽快启动。`);
  }

  const chips = [
    p.degree && `${esc(p.degree)}`,
    p.school && esc(p.school.split('(')[0].trim()),
    p.current_title && `现任 ${esc(p.current_title)}`,
    p.total_fulltime_years != null && `${p.total_fulltime_years} 年全职`,
    p.cities_allowed?.length && `目标 ${esc(p.cities_allowed.join('/'))}`,
    p.min_salary_monthly && `月薪下限 ${(p.min_salary_monthly / 1000).toFixed(0)}K`,
  ].filter(Boolean).map(t => `<span class="tag">${t}</span>`).join('');

  const gw = p.graduate_window_until
    ? `<span class="tag ok">择业期至 ${p.graduate_window_until} 年（${esc(String(p.diploma_year))}届落款）</span>` : '';
  const oversea = p.overseas_graduate ? `<span class="tag brand">境外毕业生</span>` : '';
  const cred = p.credential_report_ready
    ? `<span class="tag ok">✓ 中留服认证已办妥</span>`
    : `<span class="tag danger">✗ 中留服认证未办</span>`;
  const hl = (p.highlights || []).map(h => `<span class="tag brand">${esc(h)}</span>`).join('');

  $('#radar-profile').innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <h3>${esc(p.owner || '个人画像')}</h3>
        <span class="sub">打分规则来自 config/profile.yaml，改配置即可调整，无需改代码</span>
      </div>
      <div class="card-body">
        <div class="job-tags" style="margin:0 0 8px">${gw}${oversea}${cred}</div>
        <div class="job-tags" style="margin:0 0 8px">${chips}</div>
        ${hl ? `<div style="margin-top:9px"><span class="muted" style="font-size:12px">能力亮点：</span>${hl}</div>` : ''}
        ${warn.length ? warn.map(w => `<div class="notice warn" style="margin:12px 0 0">${w}</div>`).join('') : ''}
      </div>
    </div>`;
}

function renderRadarCounts(r) {
  const c = r.counts || {};
  $('#radar-counts').innerHTML = [
    ['A 档 · 立即投', c.A_must_apply, '匹配度 ≥70，优先投递', 'ok'],
    ['B 档 · 值得看', c.B_consider, '匹配度 50–69', 'accent'],
    ['C 档 · 仅归档', c.C_archive, '匹配度 <50，不必花时间', ''],
    ['已排除', c.X_excluded, '硬条件不符（如异地）', 'warn'],
    ['本次扫描', r.scanned, r.excluded_sources?.length
      ? `已跳过通用自检数据（那是统计样本，非求职候选）` : '折叠重复后的岗位数', ''],
  ].map(([k, v, d, cls]) =>
    `<div class="kpi ${cls}"><div class="k">${k}</div><div class="v">${v ?? 0}</div><div class="d">${esc(d)}</div></div>`
  ).join('');
}

function renderRadarTimeline(items) {
  const box = $('#radar-timeline');
  if (!items?.length) { box.innerHTML = Chart.empty('暂无节点'); return; }
  box.innerHTML = items.map(t => {
    let right, cls = '';
    if (t.days_left == null) {
      right = t.status === 'done' ? '<span class="tag ok">已完成</span>' : '<span class="tag danger">待办</span>';
      cls = t.status === 'done' ? '' : 'danger';
    } else {
      right = `<b>${t.days_left}</b> 天后`;
      cls = t.days_left <= 14 ? 'warn' : '';
    }
    return `<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:9px 0;border-bottom:1px solid var(--border)">
      <div style="flex:1;min-width:0">
        <div style="font-weight:600;font-size:13px">${esc(t.title)}</div>
        <div class="muted" style="font-size:12px;margin-top:2px">${esc(t.note)}</div>
      </div>
      <div class="nowrap" style="font-size:12px;color:${cls === 'warn' ? 'var(--warn)' : cls === 'danger' ? 'var(--danger)' : 'var(--text-3)'}">
        ${t.date ? `<div class="muted" style="font-size:11px">${t.date}</div>` : ''}${right}
      </div>
    </div>`;
  }).join('') + `<p class="hint">月日为历年规律，最终以当年官方公告为准。</p>`;
}

function renderRadarFlags(flags, scanned) {
  const box = $('#radar-flags');
  if (!flags?.length) {
    box.innerHTML = `<div class="empty" style="padding:28px"><div class="big">✅</div>没有触发任何风险标记</div>`;
    return;
  }
  const max = Math.max(...flags.map(f => f.count));
  box.innerHTML = flags.map(f => `
    <div style="display:flex;align-items:center;gap:10px;margin:8px 0;font-size:13px">
      <span style="width:150px;flex:none">${esc(f.label)}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${(f.count / max * 100).toFixed(0)}%;background:var(--danger)"></div></div>
      <span class="muted nowrap">${f.count} 个</span>
    </div>`).join('')
    + `<p class="hint">共扫描 ${scanned} 个岗位。这些岗位已被自动降权，不用逐条去读。</p>`;
}

function renderRadarList(items) {
  const box = $('#radar-list');
  if (!items?.length) {
    box.innerHTML = `<div class="empty"><div class="big">📡</div>没有扫描到岗位<br>
      <span class="muted">先到「采集控制台」采集数据，或放宽筛选条件</span></div>`;
    return;
  }

  const groups = {};
  items.forEach(j => { (groups[j.tier] = groups[j.tier] || []).push(j); });
  const order = ['A_must_apply', 'B_consider', 'C_archive', 'X_excluded'];

  box.innerHTML = order.filter(t => groups[t]?.length).map(tier => {
    const label = groups[tier][0].tier_label;
    return `<h4 class="tier-head">${esc(label)}　<span class="muted">${groups[tier].length} 个</span></h4>
      <div class="joblist">${groups[tier].map(radarCard).join('')}</div>`;
  }).join('');

  $$('#radar-list .job').forEach(el => { el.onclick = () => openJob(el.dataset.id); });
}

function radarCard(j) {
  // 一张卡分两层：**上层是做决定要的，下层是核对用的。**
  // 早先版本把六维拆解、四条理由、扣分明细、择业期原文全平铺，
  // 一张卡就有三四屏高，十几个岗位滚到底要几十屏——信息全在，但没法用。
  // 决策需要的其实只有三样：多少分、有没有红牌、一句话说明为什么。
  const b = j.breakdown || {};
  const dims = Object.keys(DIM_LABEL).map(k => {
    const v = b[k] ?? 0, max = DIM_MAX[k];
    return `<span class="bd ${v < max * 0.4 ? 'low' : ''}">${DIM_LABEL[k]} <b>${v.toFixed(0)}</b><span class="muted">/${max}</span></span>`;
  }).join('');

  const pens = (j.penalties || []).map(p =>
    `<div class="pen"><b>${p.points.toFixed(0)}</b> ${esc(p.reason)}${
      p.evidence?.length ? `<span class="muted">（${esc(p.evidence.join('、'))}）</span>` : ''}</div>`).join('');

  const reasons = (j.reasons || []).map(r => `<div class="reason">· ${esc(r)}</div>`).join('');

  const gw = j.graduate_window || {};
  const gwBox = gw.evidence ? `
    <div class="gw-box ${gw.level === 'not_covered' ? 'bad' : ''}">
      <b>择业期依据</b>（JD 原文）：<span class="muted">${esc(gw.evidence)}</span>
      ${gw.window_start ? `<br>限定区间：${gw.window_start} ~ ${gw.window_end}` : ''}
    </div>` : '';

  // 可信度与匹配分是两回事：95 分的岗位也可能要求先交服装费。
  // 它是**唯一默认展开**的次级信息——红牌的价值就在于不用点开也能看见。
  const ig = j.integrity || {};
  const hasIg = ig.risks?.length || ig.blockers?.length;
  const igBox = hasIg ? `
    <div class="integ ${ig.trust}">
      <div class="integ-head">
        ${ig.trust === 'suspect' ? '⛔ 高度可疑' : ig.trust === 'caution' ? '⚠️ 需留意' : '🔒 硬门槛'}
        ${ig.blockers?.length ? `<span class="muted">投递前先确认 ${ig.blockers.length} 个门槛</span>` : ''}
      </div>
      ${(ig.blockers || []).map(x => `
        <div class="integ-item"><b>${esc(x.label)}</b>
          <span class="muted">${esc((x.evidence || [])[0] || '')}</span></div>`).join('')}
      ${(ig.risks || []).map(x => `
        <div class="integ-item danger"><b>${esc(x.label)}</b>
          <span class="muted">${esc((x.evidence || [])[0] || '')}</span></div>`).join('')}
      ${(ig.notes || []).map(n => `<div class="integ-item muted">${esc(n)}</div>`).join('')}
    </div>` : '';

  const scoreColor = j.tier === 'A_must_apply' ? 'var(--ok)'
    : j.tier === 'B_consider' ? 'var(--brand)'
    : j.tier === 'X_excluded' ? 'var(--text-3)' : 'var(--text-2)';

  const lead = (j.reasons || [])[0] || '';
  const detailCount = (j.reasons || []).length + (j.penalties || []).length;

  return `<article class="job" data-id="${j.id}">
    <div class="job-top">
      <div class="job-main">
        <div class="job-title">${esc(j.title)}</div>
        <div class="job-meta">
          ${j.company ? `<span>🏢 ${esc(j.company)}</span>` : ''}
          ${j.city ? `<span>📍 ${esc(j.city)}</span>` : ''}
          ${j.salary_raw ? `<span>💰 ${esc(j.salary_raw)}</span>` : ''}
          ${j.education ? `<span>🎓 ${esc(j.education)}</span>` : ''}
          ${j.experience ? `<span>💼 ${esc(j.experience)}</span>` : ''}
        </div>
        ${lead ? `<div class="job-lead">${esc(lead)}</div>` : ''}
      </div>
      <div class="match-score" style="color:${scoreColor}">${j.score.toFixed(0)}<small>分</small></div>
    </div>

    ${j.excluded ? `<div class="job-tags"><span class="tag danger">${esc(j.exclude_reason || '硬条件不符')}</span></div>` : ''}
    ${j.source === 'selftest_target' || j.source === 'selftest'
      ? `<div class="job-tags"><span class="tag warn">样例数据·非真实岗位</span></div>` : ''}
    ${igBox}

    ${detailCount || gwBox ? `
    <details class="job-more">
      <summary>评分详情${detailCount ? `（${detailCount} 条）` : ''}</summary>
      <div class="breakdown">${dims}</div>
      ${reasons}
      ${pens}
      ${gwBox}
    </details>` : ''}
  </article>`;
}

$('#radar-rescan').onclick = () => renderRadar(true);
$('#radar-excluded').onchange = () => renderRadar(true);
$('#radar-reload').onclick = async () => {
  try {
    await post('/api/radar/reload', {});
    await renderRadar(true);
  } catch (e) { alert('重载失败：' + e.message); }
};

// ==========================================================================
// 顶栏统计
// ==========================================================================
async function refreshTopStat() {
  try {
    const ov = await api('/api/analytics/overview');
    $('#topstat').innerHTML = `
      <div><b>${Chart.fmtNum(ov.total)}</b>岗位</div>
      <div><b>${Chart.fmtNum(ov.campus)}</b>校招</div>
      <div><b>${Chart.fmtNum(ov.companies)}</b>企业</div>
      <div><b>${ov.salary.median ? Chart.fmtMoney(ov.salary.median) : '—'}</b>薪资中位数</div>`;
  } catch (e) { $('#topstat').innerHTML = ''; }
}

// ==========================================================================
// 筛选面板
// ==========================================================================
function chipGroup(label, items, selected, onToggle, opt = {}) {
  const { limit = 12, showCount = true } = opt;
  const wrap = document.createElement('div');
  wrap.className = 'fgroup';

  const head = document.createElement('div');
  head.className = 'flabel';
  head.innerHTML = `<span>${esc(label)}</span>`;
  if (items.length > limit) {
    const more = document.createElement('button');
    more.textContent = `展开全部 ${items.length}`;
    let expanded = false;
    more.onclick = () => {
      expanded = !expanded;
      more.textContent = expanded ? '收起' : `展开全部 ${items.length}`;
      render(expanded ? items.length : limit);
    };
    head.appendChild(more);
  }
  wrap.appendChild(head);

  const chips = document.createElement('div');
  chips.className = 'chips';
  wrap.appendChild(chips);

  function render(n) {
    chips.innerHTML = '';
    items.slice(0, n).forEach(it => {
      const b = document.createElement('button');
      b.className = 'chip' + (selected.includes(it.value) ? ' on' : '');
      b.innerHTML = esc(it.value) + (showCount ? `<span class="n">${it.count}</span>` : '');
      b.onclick = () => { onToggle(it.value); renderFilterPanel(); doSearch(1); };
      chips.appendChild(b);
    });
  }
  render(limit);
  return wrap;
}

function toggle(arr, v) {
  const i = arr.indexOf(v);
  if (i >= 0) arr.splice(i, 1); else arr.push(v);
}

function renderFilterPanel() {
  const o = state.options;
  const panel = $('#filter-panel');
  if (!o) return;
  panel.innerHTML = '';
  const f = state.filter;

  // --- 校招专项开关：放最上面，这是大学生最先要筛的 ---
  const tags = document.createElement('div');
  tags.className = 'fgroup';
  tags.innerHTML = '<div class="flabel">校招专项</div>';
  [
    ['campus_only', '只看校招/实习岗'],
    ['fresh_only', '只看应届生岗位'],
    ['intern_only', '只看实习岗'],
    ['mt_only', '只看管培生'],
    ['exclude_expired', '排除已过投递截止日'],
  ].forEach(([key, label]) => {
    const l = document.createElement('label');
    l.className = 'switch';
    l.innerHTML = `<input type="checkbox" ${f[key] ? 'checked' : ''}><span>${esc(label)}</span>`;
    l.querySelector('input').onchange = e => { f[key] = e.target.checked; doSearch(1); };
    tags.appendChild(l);
  });
  const expLabel = document.createElement('label');
  expLabel.className = 'switch';
  expLabel.innerHTML = `<input type="checkbox" ${f.experience_max === 0 ? 'checked' : ''}><span>不要求工作经验</span>`;
  expLabel.querySelector('input').onchange = e => { f.experience_max = e.target.checked ? 0 : null; doSearch(1); };
  tags.appendChild(expLabel);
  panel.appendChild(tags);

  // --- 年薪下限 ---
  const sal = document.createElement('div');
  sal.className = 'fgroup';
  sal.innerHTML = `<div class="flabel">年薪下限</div>`;
  const salSel = document.createElement('select');
  salSel.className = 'input';
  [['', '不限'], ['80000', '8万以上'], ['120000', '12万以上'], ['180000', '18万以上'],
   ['250000', '25万以上'], ['350000', '35万以上'], ['500000', '50万以上']]
    .forEach(([v, t]) => {
      const op = document.createElement('option');
      op.value = v; op.textContent = t;
      if (String(f.salary_min ?? '') === v) op.selected = true;
      salSel.appendChild(op);
    });
  salSel.onchange = e => { f.salary_min = e.target.value ? +e.target.value : null; doSearch(1); };
  sal.appendChild(salSel);
  panel.appendChild(sal);

  // --- 学历下限 ---
  const edu = document.createElement('div');
  edu.className = 'fgroup';
  edu.innerHTML = `<div class="flabel">学历要求</div>`;
  const eduSel = document.createElement('select');
  eduSel.className = 'input';
  [['', '不限'], ['1', '大专及以上'], ['2', '本科及以上'], ['3', '硕士及以上'], ['4', '博士']]
    .forEach(([v, t]) => {
      const op = document.createElement('option');
      op.value = v; op.textContent = t;
      if (String(f.education_min_rank ?? '') === v) op.selected = true;
      eduSel.appendChild(op);
    });
  eduSel.onchange = e => { f.education_min_rank = e.target.value ? +e.target.value : null; doSearch(1); };
  edu.appendChild(eduSel);
  panel.appendChild(edu);

  if (o.cities?.length)
    panel.appendChild(chipGroup('城市', o.cities, f.cities, v => toggle(f.cities, v)));
  if (o.industries?.length)
    panel.appendChild(chipGroup('行业', o.industries, f.industries, v => toggle(f.industries, v), { limit: 8 }));
  if (o.company_types?.length)
    panel.appendChild(chipGroup('公司性质', o.company_types, f.company_types, v => toggle(f.company_types, v), { limit: 8 }));
  if (o.sources?.length > 1)
    panel.appendChild(chipGroup('数据来源', o.sources, f.sources || [], v => {
      f.sources = f.sources || []; toggle(f.sources, v);
    }, { limit: 8 }));

  // --- 技能筛选 ---
  const sk = document.createElement('div');
  sk.className = 'fgroup';
  sk.innerHTML = `<div class="flabel"><span>技能要求</span>${f.skills.length ? '<button>清空</button>' : ''}</div>`;
  if (f.skills.length) sk.querySelector('button').onclick = () => { f.skills = []; renderFilterPanel(); doSearch(1); };
  const skIn = document.createElement('input');
  skIn.className = 'input';
  skIn.placeholder = '输入技能名后回车，如 Java';
  skIn.onkeydown = e => {
    if (e.key === 'Enter' && e.target.value.trim()) {
      const v = e.target.value.trim();
      if (!f.skills.includes(v)) f.skills.push(v);
      e.target.value = '';
      renderFilterPanel(); doSearch(1);
    }
  };
  sk.appendChild(skIn);
  if (f.skills.length) {
    const chips = document.createElement('div');
    chips.className = 'chips';
    chips.style.marginTop = '7px';
    f.skills.forEach(s => {
      const b = document.createElement('button');
      b.className = 'chip on';
      b.textContent = s + ' ×';
      b.onclick = () => { toggle(f.skills, s); renderFilterPanel(); doSearch(1); };
      chips.appendChild(b);
    });
    sk.appendChild(chips);
  }
  panel.appendChild(sk);
}

$('#btn-reset').onclick = () => {
  Object.assign(state.filter, {
    keyword: '', cities: [], industries: [], company_types: [], skills: [], sources: [],
    education: [], education_min_rank: null, salary_min: null, experience_max: null,
    campus_only: false, intern_only: false, fresh_only: false, mt_only: false,
    exclude_expired: false, page: 1,
  });
  $('#q').value = '';
  renderFilterPanel();
  doSearch(1);
};

// ==========================================================================
// 岗位搜索
// ==========================================================================
function jobCard(j) {
  const tags = [];
  if (j.is_intern) tags.push('<span class="tag ok">实习</span>');
  if (j.is_fresh_graduate) tags.push('<span class="tag brand">应届/校招</span>');
  if (j.is_management_trainee) tags.push('<span class="tag warn">管培生</span>');
  if (j.grad_year) tags.push(`<span class="tag">${esc(j.grad_year)}</span>`);
  if (j.deadline) {
    const left = Math.ceil((new Date(j.deadline) - new Date()) / 86400000);
    const cls = left < 0 ? 'danger' : (left <= 7 ? 'warn' : '');
    const txt = left < 0 ? `已截止 ${j.deadline}` : `截止 ${j.deadline}${left <= 14 ? `（剩${left}天）` : ''}`;
    tags.push(`<span class="tag ${cls}">${esc(txt)}</span>`);
  }
  if (j.source === 'selftest') tags.push('<span class="tag warn">自检数据·非真实岗位</span>');

  const skills = (j.skills || []).slice(0, 8)
    .map(s => `<span class="tag">${esc(s)}</span>`).join('');

  const salary = j.salary_raw
    ? `<div class="job-salary">${esc(j.salary_raw)}${j.salary_annual ? `<small>年薪≈${Chart.fmtMoney(j.salary_annual)}</small>` : ''}</div>`
    : `<div class="job-salary muted" style="font-size:13px">薪资未标</div>`;

  return `<article class="job" data-id="${j.id}">
    <div class="job-top">
      <div style="flex:1;min-width:0">
        <div class="job-title">${esc(j.title)}</div>
        <div class="job-meta">
          ${j.company ? `<span>🏢 ${esc(j.company)}</span>` : ''}
          ${j.city ? `<span>📍 ${esc(j.city)}${j.district ? ' · ' + esc(j.district) : ''}</span>` : ''}
          ${j.education ? `<span>🎓 ${esc(j.education)}</span>` : ''}
          ${j.experience ? `<span>💼 ${esc(j.experience)}</span>` : ''}
          ${j.industry ? `<span>🏷 ${esc(j.industry)}</span>` : ''}
        </div>
      </div>
      ${salary}
    </div>
    <div class="job-tags">${tags.join('')}${skills}</div>
  </article>`;
}

async function doSearch(page) {
  if (page) state.filter.page = page;
  state.filter.keyword = $('#q').value.trim();
  state.filter.sort = $('#sort').value || 'relevance';

  const list = $('#joblist');
  loading(list);
  $('#pager').innerHTML = '';

  try {
    const r = await api('/api/jobs', state.filter);
    $('#resbar').innerHTML = `找到 <b>${Chart.fmtNum(r.total)}</b> 个岗位` +
      (r.total > 0 ? `　第 ${r.page} / ${r.pages} 页` : '') +
      `<span class="muted">跨平台重复岗位已折叠</span>`;

    if (!r.items.length) {
      list.innerHTML = `<div class="empty"><div class="big">🔍</div>没有符合条件的岗位<br>
        <span class="muted">试试放宽筛选条件，或到「采集控制台」补充数据</span></div>`;
      return;
    }
    list.innerHTML = r.items.map(jobCard).join('');
    renderPager(r);
    // 分析页的数据依赖当前筛选，标记为需要重算
    state.loaded.market = state.loaded.skills = false;
  } catch (e) { errorBox(list, e); }
}

function renderPager(r) {
  if (r.pages <= 1) return;
  const cur = r.page, max = r.pages;
  const nums = new Set([1, max, cur, cur - 1, cur + 1, cur - 2, cur + 2]);
  const list = [...nums].filter(n => n >= 1 && n <= max).sort((a, b) => a - b);

  let html = `<button ${cur === 1 ? 'disabled' : ''} data-p="${cur - 1}">上一页</button>`;
  let prev = 0;
  list.forEach(n => {
    if (n - prev > 1) html += `<span class="muted" style="padding:0 4px">…</span>`;
    html += `<button class="${n === cur ? 'on' : ''}" data-p="${n}">${n}</button>`;
    prev = n;
  });
  html += `<button ${cur === max ? 'disabled' : ''} data-p="${cur + 1}">下一页</button>`;
  $('#pager').innerHTML = html;
  $$('#pager button[data-p]').forEach(b => {
    b.onclick = () => { doSearch(+b.dataset.p); window.scrollTo({ top: 0, behavior: 'smooth' }); };
  });
}

$('#btn-search').onclick = () => doSearch(1);
$('#q').addEventListener('keydown', e => { if (e.key === 'Enter') doSearch(1); });
$('#sort').addEventListener('change', () => doSearch(1));

// ---------- 岗位详情 ----------
$('#joblist').addEventListener('click', e => {
  const card = e.target.closest('.job');
  if (card) openJob(card.dataset.id);
});

async function openJob(id) {
  const modal = $('#modal');
  modal.classList.add('on');
  $('#modal-title').innerHTML = '<div class="loading"><span class="spin"></span>加载中</div>';
  $('#modal-body').innerHTML = '';
  try {
    // 可信度单独取：它需要登录与画像，失败不该拖垮整个详情
    const [j, radar] = await Promise.all([
      api(`/api/jobs/${id}`),
      api(`/api/radar/job/${id}`).catch(() => null),
    ]);
    $('#modal-title').innerHTML = `
      <div style="font-size:17px;font-weight:700">${esc(j.title)}</div>
      <div class="muted" style="font-size:13px;margin-top:3px">
        ${esc(j.company || '')} ${j.city ? '· ' + esc(j.city) : ''} ${j.industry ? '· ' + esc(j.industry) : ''}
      </div>`;

    const rows = [
      ['薪资', j.salary_raw ? `${esc(j.salary_raw)}${j.salary_annual ? `（年薪≈${Chart.fmtMoney(j.salary_annual)}${j.salary_months != 12 ? `，${j.salary_months}薪` : ''}）` : ''}` : '未标'],
      ['学历', j.education], ['经验', j.experience], ['性质', j.job_nature],
      ['公司规模', j.company_size], ['公司性质', j.company_type],
      ['发布', j.publish_date], ['投递截止', j.deadline],
      ['数据来源', j.source === 'selftest' ? '自检数据集（本地生成，非真实岗位）' : j.source],
    ].filter(([, v]) => v);

    // 决定投不投就在这一屏，所以门槛与风险排在岗位信息之前
    const ig = radar?.integrity;
    const igBox = (ig && (ig.risks?.length || ig.blockers?.length)) ? `
      <div class="integ ${ig.trust}" style="margin-bottom:14px">
        <div class="integ-head">
          ${ig.trust === 'suspect' ? '⛔ 高度可疑' : ig.trust === 'caution' ? '⚠️ 需留意' : '🔒 硬门槛'}
          <span class="muted">下面的引文来自 JD 原文，请自行复核</span>
        </div>
        ${(ig.blockers || []).map(b => `
          <div class="integ-item"><b>${esc(b.label)}</b>
            <span class="muted">${esc((b.evidence || [])[0] || '')}</span></div>`).join('')}
        ${(ig.risks || []).map(x => `
          <div class="integ-item danger"><b>${esc(x.label)}</b>
            <span class="muted">${esc((x.evidence || [])[0] || '')}</span></div>`).join('')}
        ${(ig.notes || []).map(n => `<div class="integ-item muted">${esc(n)}</div>`).join('')}
      </div>` : '';

    $('#modal-body').innerHTML = `
      ${igBox}
      <h4>岗位信息</h4>
      <div class="tablewrap"><table><tbody>
        ${rows.map(([k, v]) => `<tr><td class="muted" style="width:92px">${esc(k)}</td><td style="white-space:normal">${v}</td></tr>`).join('')}
      </tbody></table></div>
      ${(j.skills || []).length ? `<h4>识别到的技能要求</h4><div class="job-tags">${j.skills.map(s => `<span class="tag brand">${esc(s)}</span>`).join('')}</div>` : ''}
      ${j.benefits ? `<h4>福利</h4><div class="jd">${esc(j.benefits)}</div>` : ''}
      ${j.description ? `<h4>岗位描述</h4><div class="jd">${esc(j.description)}</div>` : ''}
      ${j.also_on?.length ? `<h4>同一岗位在其他平台</h4><div class="jd">${j.also_on.map(o => `${esc(o.source)}：${esc(o.salary_raw || '—')}`).join('\n')}</div>` : ''}
      ${j.url ? `<h4>原始链接</h4><a href="${esc(j.url)}" target="_blank" rel="noopener noreferrer">${esc(j.url)}</a>` : ''}`;
  } catch (e) { errorBox($('#modal-body'), e); }
}

$('#modal-close').onclick = () => $('#modal').classList.remove('on');
$('#modal').onclick = e => { if (e.target.id === 'modal') $('#modal').classList.remove('on'); };
document.addEventListener('keydown', e => { if (e.key === 'Escape') $('#modal').classList.remove('on'); });

// ==========================================================================
// 市场分析
// ==========================================================================
function scopeText() {
  const f = state.filter, parts = [];
  if (f.keyword) parts.push(`关键词「${f.keyword}」`);
  if (f.cities.length) parts.push(f.cities.join('/'));
  if (f.industries.length) parts.push(f.industries.join('/'));
  if (f.company_types.length) parts.push(f.company_types.join('/'));
  if (f.skills.length) parts.push('会' + f.skills.join('+'));
  if (f.education_min_rank) parts.push(['', '大专', '本科', '硕士', '博士'][f.education_min_rank] + '及以上');
  if (f.salary_min) parts.push(`年薪${Chart.fmtMoney(f.salary_min)}以上`);
  if (f.campus_only) parts.push('校招/实习');
  if (f.fresh_only) parts.push('应届');
  if (f.intern_only) parts.push('实习');
  if (f.mt_only) parts.push('管培生');
  if (f.experience_max === 0) parts.push('零经验要求');
  return parts.length
    ? `当前统计范围：<b>${esc(parts.join(' + '))}</b>　—— 在「岗位搜索」页调整筛选条件，这里的所有图表会跟着变。`
    : `当前统计范围：<b>全部岗位</b>　—— 到「岗位搜索」页设置筛选条件（城市、学历、校招等），这里的所有图表会跟着变。`;
}

async function renderMarket() {
  if (state.loaded.market) return;
  state.loaded.market = true;
  $('#market-scope').innerHTML = scopeText();

  const p = analyticsParams();
  try {
    const [ov, hist, edu, city, trend, campus] = await Promise.all([
      api('/api/analytics/overview', p),
      api('/api/analytics/salary/histogram', p),
      api('/api/analytics/education', p),
      api('/api/analytics/cities', { ...p, limit: 16 }),
      api('/api/analytics/trend', p),
      api('/api/analytics/campus', p),
    ]);

    const salaryScope = ov.salary_excludes_intern ? '已排除实习' : '实习岗·按日薪折算';
    $('#market-kpis').innerHTML = [
      ['岗位总数', Chart.fmtNum(ov.total), `折叠重复后 ${Chart.fmtNum(ov.unique_jobs)} 个`, 'accent'],
      ['薪资中位数', ov.salary.median ? Chart.fmtMoney(ov.salary.median) : '—', `平均 ${ov.salary.mean ? Chart.fmtMoney(ov.salary.mean) : '—'}（${salaryScope}）`, 'warn'],
      ['薪资区间', ov.salary.count ? `${Chart.fmtMoney(ov.salary.p25)}~${Chart.fmtMoney(ov.salary.p75)}` : '—', `中间 50% 岗位落在这个区间`, ''],
      ['校招岗位', Chart.fmtNum(ov.campus), `占比 ${ov.total ? ((ov.campus / ov.total) * 100).toFixed(0) : 0}%`, 'ok'],
      ['实习岗位', Chart.fmtNum(ov.intern), `应届岗 ${Chart.fmtNum(ov.fresh)} 个`, ''],
      ['招聘企业', Chart.fmtNum(ov.companies), `覆盖 ${ov.cities} 个城市`, ''],
      ['带截止日', Chart.fmtNum(ov.with_deadline), '可在搜索页按截止日排序', ''],
    ].map(([k, v, d, cls]) =>
      `<div class="kpi ${cls}"><div class="k">${k}</div><div class="v">${v}</div><div class="d">${esc(d)}</div></div>`
    ).join('');

    const histSub = $('#c-hist').closest('.card').querySelector('.sub');
    if (histSub) histSub.textContent = ov.salary_excludes_intern
      ? '已排除实习岗（日薪折算后不可比）'
      : '当前筛选为实习岗，薪资由日薪折算而来';

    $('#c-hist').innerHTML = hist.bins?.length
      ? Chart.histogram(hist.bins) +
        (hist.overflow ? `<p class="hint">另有 ${hist.overflow} 个岗位年薪高于 ${Chart.fmtMoney(hist.overflow_from)}，为避免图表被拉伸未计入（统计上界取 P95）。</p>` : '')
      : Chart.empty();

    $('#c-edu').innerHTML = edu.items?.length ? Chart.ladder(edu.items) : Chart.empty();
    $('#c-city').innerHTML = city.items?.length ? Chart.scatter(city.items) : Chart.empty();
    $('#c-trend').innerHTML = trend.items?.length
      ? Chart.line(trend.items, { xKey: 'week', series: [{ key: 'count', label: '全部岗位' }, { key: 'campus', label: '校招岗位' }] })
      : Chart.empty('没有可用的发布日期');

    const comp = [
      { label: '实习岗', value: campus.composition.intern },
      { label: '应届/校招岗', value: campus.composition.fresh },
      { label: '管培生', value: campus.composition.management_trainee },
      { label: '社招岗', value: campus.composition.social },
    ].filter(d => d.value > 0);
    $('#c-campus').innerHTML = comp.length ? Chart.donut(comp, { size: 180 }) : Chart.empty();
    $('#campus-legend').innerHTML = comp.length
      ? Chart.legend(comp) +
        `<p class="hint">实习岗薪资中位数 ${campus.intern_salary.median ? Chart.fmtMoney(campus.intern_salary.median) : '—'}（按日薪折算），
         应届全职岗 ${campus.fresh_salary.median ? Chart.fmtMoney(campus.fresh_salary.median) : '—'}。两者口径不同，不宜直接比较。</p>`
      : '';

    $('#t-companies').innerHTML = campus.top_companies?.length
      ? `<table><thead><tr><th>企业</th><th>性质</th><th>行业</th><th class="num">校招岗位</th></tr></thead><tbody>
          ${campus.top_companies.slice(0, 12).map(c => `<tr>
            <td>${esc(c.company)}</td><td class="muted">${esc(c.company_type || '—')}</td>
            <td class="muted">${esc(c.industry || '—')}</td><td class="num"><b>${c.count}</b></td>
          </tr>`).join('')}</tbody></table>`
      : Chart.empty();

    await renderSalaryGroup();
  } catch (e) {
    errorBox($('#market-kpis'), e);
  }
}

async function renderSalaryGroup() {
  const el = $('#c-salary');
  loading(el);
  try {
    const gb = $('#salary-group').value;
    const r = await api('/api/analytics/salary', analyticsParams({ group_by: gb, limit: 14 }));
    el.innerHTML = r.items?.length ? Chart.boxPlot(r.items) : Chart.empty('样本量不足');
    $('#salary-note').innerHTML = r.items?.length
      ? `箱体为 P25~P75，中间竖线为中位数，两端为最低/最高。样本少于 ${r.min_count} 个的分组已剔除` +
        (r.dropped_groups ? `（共剔除 ${r.dropped_groups} 组）` : '') + '——样本太少算出来的中位数没有意义。'
      : '';
  } catch (e) { errorBox(el, e); }
}
$('#salary-group').onchange = renderSalaryGroup;

// ==========================================================================
// 技能图谱
// ==========================================================================
async function renderSkills() {
  if (state.loaded.skills) return;
  state.loaded.skills = true;
  $('#skills-scope').innerHTML = scopeText();

  const p = analyticsParams();
  const tbl = $('#t-skills');
  loading(tbl);

  try {
    const [rank, co, tracks] = await Promise.all([
      api('/api/analytics/skills', { ...p, limit: 28 }),
      api('/api/analytics/skills/cooccurrence', { ...p, top_n: 18 }),
      api('/api/analytics/skills/tracks', p),
    ]);

    const maxCount = Math.max(...(rank.items || []).map(s => s.count), 1);
    tbl.innerHTML = rank.items?.length
      ? `<table>
          <thead><tr>
            <th>技能</th><th>类别</th><th>需求热度</th>
            <th class="num">岗位数</th><th class="num">占比</th>
            <th class="num">区分度</th><th class="num">薪资中位数</th>
          </tr></thead>
          <tbody>${rank.items.map(s => `<tr>
            <td><b>${esc(s.skill)}</b></td>
            <td class="muted">${esc(s.category_label)}</td>
            <td><div class="bar-cell"><div class="bar-track"><div class="bar-fill" style="width:${(s.count / maxCount * 100).toFixed(1)}%"></div></div></div></td>
            <td class="num">${s.count}</td>
            <td class="num">${(s.ratio * 100).toFixed(1)}%</td>
            <td class="num" title="越高说明掌握它越能与其他候选人拉开差距">${s.distinctiveness.toFixed(2)}</td>
            <td class="num"><b>${s.median_salary ? Chart.fmtMoney(s.median_salary) : '—'}</b></td>
          </tr>`).join('')}</tbody>
        </table>`
      : Chart.empty();

    // 被移出主榜的两类技能：信息不丢，但不占版面
    let side = '';
    if (rank.ubiquitous_skills?.length) {
      side += `<p class="hint"><b>通用要求（出现在 ${(rank.ubiquitous_ratio * 100).toFixed(0)}% 以上岗位中）：</b>
        ${rank.ubiquitous_skills.map(s => esc(s.skill)).join('、')}
        <br>这些是入场券不是竞争力——人人都要求，掌握它不会让你更突出，但缺了会直接出局。</p>`;
    }
    if (rank.soft_skills?.length) {
      side += `<p class="hint"><b>软技能（单独归类）：</b>
        ${rank.soft_skills.map(s => `${esc(s.skill)} ${(s.ratio * 100).toFixed(0)}%`).join('、')}
        <br>几乎每份 JD 都会写，按频率排会霸榜，但无法转化成具体的学习动作，因此不占主榜。</p>`;
    }
    $('#skills-side').innerHTML = side;

    $('#c-network').innerHTML = co.nodes?.length > 1 ? Chart.network(co.nodes, co.links) : Chart.empty('技能样本不足');
    const cats = [...new Set((co.nodes || []).map(n => n.category_label))];
    $('#network-legend').innerHTML = cats.map((c, i) =>
      `<span><i style="background:${Chart.color(i)}"></i>${esc(c)}</span>`).join('');

    $('#track-grid').innerHTML = tracks.items?.length
      ? `<div class="grid grid-3">${tracks.items.map(t => `
          <div>
            <div style="font-weight:650;margin-bottom:8px">${esc(t.track)}
              <span class="muted" style="font-weight:400;font-size:12px">${t.job_count} 个岗位</span></div>
            ${t.skills.slice(0, 8).map(s => `
              <div style="display:flex;align-items:center;gap:8px;margin:5px 0;font-size:12.5px">
                <span style="width:88px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.skill)}</span>
                <div class="bar-track"><div class="bar-fill" style="width:${(s.ratio * 100).toFixed(0)}%"></div></div>
                <span class="muted nowrap">${(s.ratio * 100).toFixed(0)}%</span>
              </div>`).join('')}
          </div>`).join('')}</div>`
      : Chart.empty('没有匹配到方向数据');
  } catch (e) { errorBox(tbl, e); }
}

// ==========================================================================
// 简历匹配
// ==========================================================================
const DEMO_RESUME = `李某某    2026届本科毕业生    计算机科学与技术
求职意向：后端开发工程师 / Java开发

专业技能
- 熟练使用 Java，熟悉 Spring Boot、MyBatis 框架
- 熟悉 MySQL，了解索引优化与慢查询排查
- 会用 Redis 做缓存，了解消息队列 Kafka 的基本使用
- 掌握 Linux 常用命令，熟练使用 Git 进行版本管理
- 了解 Docker 容器化部署

项目经历
校园二手交易平台（2025.03 - 2025.09）
使用 Spring Boot + MySQL 开发后端接口，用 Redis 缓存热点商品数据，
按 RESTful API 规范设计接口，项目部署在云服务器上。

校园经历
ACM 程序设计竞赛校赛二等奖；英语六级；
担任班级学习委员，具备良好的沟通能力与团队协作意识。`;

$('#btn-demo').onclick = () => { $('#resume').value = DEMO_RESUME; };

$('#btn-match').onclick = async () => {
  const text = $('#resume').value.trim();
  const box = $('#match-result');
  if (!text) {
    box.innerHTML = `<div class="notice warn">请先在左侧粘贴简历内容。</div>`;
    return;
  }
  loading(box, '正在解析简历并匹配岗位');
  try {
    const r = await post('/api/match', {
      resume_text: text,
      preferred_cities: [...state.matchCities],
      campus_only: $('#m-campus').checked,
      intern_only: $('#m-intern').checked,
      limit: 20,
    });
    renderMatch(r);
  } catch (e) { errorBox(box, e); }
};

function renderMatch(r) {
  const p = r.profile;
  let html = '';

  html += `<div class="card" style="margin-bottom:16px">
    <div class="card-head"><h3>简历画像</h3>
      <span class="sub">扫描了 ${Chart.fmtNum(r.candidates_scanned)} 个候选岗位</span></div>
    <div class="card-body">
      <div class="kpis" style="margin-bottom:14px">
        <div class="kpi accent"><div class="k">识别技能</div><div class="v">${p.skill_count}</div><div class="d">个关键词</div></div>
        <div class="kpi"><div class="k">学历</div><div class="v" style="font-size:20px">${esc(p.education)}</div><div class="d">${p.is_fresh_graduate ? '应届生' : `${p.experience_years} 年经验`}</div></div>
        <div class="kpi ok"><div class="k">最高匹配</div><div class="v">${r.items.length ? r.items[0].score.toFixed(0) : '—'}</div><div class="d">满分 100</div></div>
        <div class="kpi warn"><div class="k">推荐岗位</div><div class="v">${r.items.length}</div><div class="d">已按匹配度排序</div></div>
      </div>
      ${r.advice.length ? `<div class="advice"><ul>${r.advice.map(a => `<li>${esc(a)}</li>`).join('')}</ul></div>` : ''}
      ${p.by_category.map(c => `
        <div style="margin-top:9px">
          <span class="muted" style="font-size:12px">${esc(c.label)}：</span>
          ${c.skills.map(s => `<span class="tag brand">${esc(s)}</span>`).join(' ')}
        </div>`).join('')}
    </div>
  </div>`;

  if (r.skill_gaps.length) {
    const maxGap = Math.max(...r.skill_gaps.map(g => g.missing_in));
    html += `<div class="card" style="margin-bottom:16px">
      <div class="card-head"><h3>技能缺口与补齐优先级</h3>
        <span class="sub">按「出现频次 × 技能权重」排序</span></div>
      <div class="card-body">
        <div class="tablewrap"><table>
          <thead><tr><th>该补的技能</th><th>类别</th><th>缺口强度</th><th class="num">缺失岗位数</th></tr></thead>
          <tbody>${r.skill_gaps.slice(0, 10).map(g => `<tr>
            <td><b>${esc(g.skill)}</b></td>
            <td class="muted">${esc(g.category_label)}</td>
            <td><div class="bar-cell"><div class="bar-track"><div class="bar-fill" style="width:${(g.missing_in / maxGap * 100).toFixed(0)}%"></div></div></div></td>
            <td class="num">${g.missing_in}</td>
          </tr>`).join('')}</tbody>
        </table></div>
        <p class="hint">已排除软技能与「人人都要求」的通用项——建议你补齐「抗压能力」既无法执行也无法验证，只给能落到具体学习动作上的技能。</p>
      </div>
    </div>`;
  }

  html += `<div class="card"><div class="card-head"><h3>推荐岗位</h3>
    <span class="sub">评分 = 技能55% + 学历15% + 经验15% + 城市10% + 校招5%</span></div>
    <div class="card-body"><div class="joblist">`;

  html += r.items.map(j => {
    const b = j.breakdown;
    const bd = [['技能', b.skill], ['学历', b.education], ['经验', b.experience], ['城市', b.city], ['校招', b.campus]]
      .map(([k, v]) => `<span class="bd ${v < 50 ? 'low' : ''}">${k} <b>${v.toFixed(0)}</b></span>`).join('');
    return `<article class="job" data-id="${j.id}">
      <div class="job-top">
        <div style="flex:1;min-width:0">
          <div class="job-title">${esc(j.title)}</div>
          <div class="job-meta">
            ${j.company ? `<span>🏢 ${esc(j.company)}</span>` : ''}
            ${j.city ? `<span>📍 ${esc(j.city)}</span>` : ''}
            ${j.salary_raw ? `<span>💰 ${esc(j.salary_raw)}</span>` : ''}
            ${j.education ? `<span>🎓 ${esc(j.education)}</span>` : ''}
          </div>
          <div class="breakdown">${bd}</div>
        </div>
        <div class="match-score">${j.score.toFixed(0)}<small>分</small></div>
      </div>
      <div class="job-tags" style="margin-top:9px">
        ${j.matched_skills.slice(0, 8).map(s => `<span class="tag ok">✓ ${esc(s)}</span>`).join('')}
        ${j.missing_skills.slice(0, 5).map(s => `<span class="tag danger">缺 ${esc(s)}</span>`).join('')}
      </div>
    </article>`;
  }).join('') || Chart.empty('没有匹配到岗位，试试取消「仅校招」限制');

  html += `</div></div></div>`;
  $('#match-result').innerHTML = html;
  $$('#match-result .job').forEach(el => { el.onclick = () => openJob(el.dataset.id); });
}

// ==========================================================================
// 采集控制台
// ==========================================================================
async function renderCrawl() {
  const box = $('#source-list');
  loading(box);
  try {
    const { items } = await api('/api/sources');
    box.innerHTML = items.map(s => {
      const ready = s.enabled && (!s.requires_cookie || s.has_cookie);
      let status, hint;
      if (!s.enabled) {
        status = '<span class="dot off"></span>未启用';
        hint = `在 <code>config/sources.yaml</code> 中把 <code>${esc(s.name)}</code> 的 <code>enabled</code> 改为 <code>true</code> 即可启用。`;
      } else if (s.requires_cookie && !s.has_cookie) {
        status = '<span class="dot off"></span>缺少 Cookie';
        hint = `需要登录态。浏览器登录后从 DevTools → Network 复制 Cookie 整行，保存到 <code>config/cookies/${esc(s.name)}.txt</code>。`;
      } else {
        status = '<span class="dot on"></span>就绪';
        hint = `限速 ${s.min_interval} 秒/请求，robots 检查模式：${esc(s.robots_mode)}。`;
      }

      return `<div class="source ${ready ? '' : 'off'}">
        <div class="source-top">
          <div>
            <h4>${esc(s.display_name)}</h4>
            <div class="muted" style="font-size:12px;margin-top:2px">${status} · ${esc(s.type)} · <span class="mono">${esc(s.name)}</span></div>
          </div>
        </div>
        ${s.notes ? `<div class="notes">${esc(s.notes)}</div>` : ''}
        <p class="hint">${hint}</p>
        <div class="btn-row" style="margin-top:11px">
          <input class="input" style="flex:1;min-width:110px" placeholder="关键词，如 Java" data-kw="${esc(s.name)}">
          ${s.cities?.length ? `<select class="input" style="width:auto" data-city="${esc(s.name)}">
            <option value="">全国</option>${s.cities.map(c => `<option>${esc(c)}</option>`).join('')}
          </select>` : ''}
          <input class="input" type="number" style="width:74px" value="3" min="1" max="50" data-pages="${esc(s.name)}" title="采集页数">
          <button class="btn sm" data-run="${esc(s.name)}" ${ready ? '' : 'disabled'}>开始采集</button>
          <button class="btn ghost sm" data-clear="${esc(s.name)}">清除该源数据</button>
        </div>
      </div>`;
    }).join('');

    $$('#source-list [data-run]').forEach(b => { b.onclick = () => startCrawl(b.dataset.run); });
    $$('#source-list [data-clear]').forEach(b => { b.onclick = () => clearSource(b.dataset.clear); });
    await refreshRuns();
  } catch (e) { errorBox(box, e); }
}

async function startCrawl(name) {
  const kw = $(`[data-kw="${name}"]`)?.value.trim() || '';
  const city = $(`[data-city="${name}"]`)?.value || '';
  const pages = +($(`[data-pages="${name}"]`)?.value || 3);
  const btn = $(`[data-run="${name}"]`);
  btn.disabled = true;
  btn.textContent = '采集中…';
  try {
    await post('/api/crawl', { source: name, keyword: kw, city, pages });
    startRunPolling();
  } catch (e) {
    alert('启动失败：\n\n' + e.message);
  } finally {
    setTimeout(() => { btn.disabled = false; btn.textContent = '开始采集'; }, 1200);
  }
}

async function clearSource(name) {
  if (!confirm(`确定清除数据源「${name}」的全部岗位数据？此操作不可撤销。`)) return;
  try {
    const r = await api('/api/jobs?source=' + encodeURIComponent(name), null, { method: 'DELETE' });
    alert(`已清除 ${r.deleted} 条数据。`);
    await Promise.all([refreshTopStat(), loadOptions()]);
    state.loaded = {};
    doSearch(1);
  } catch (e) { alert('清除失败：' + e.message); }
}

async function refreshRuns() {
  try {
    const { items } = await api('/api/crawl/runs', { limit: 15 });
    $('#runs').innerHTML = items.length
      ? `<div class="tablewrap"><table>
          <thead><tr><th>时间</th><th>数据源</th><th>关键词</th><th>状态</th>
            <th class="num">抓取</th><th class="num">新增</th><th class="num">更新</th></tr></thead>
          <tbody>${items.map(r => `
            <tr><td class="muted nowrap">${esc((r.started_at || '').replace('T', ' ').slice(5, 16))}</td>
              <td>${esc(r.source)}</td>
              <td class="muted">${esc(r.keyword || '—')}${r.city ? ' / ' + esc(r.city) : ''}</td>
              <td><span class="run-status ${esc(r.status)}">${statusLabel(r.status)}</span></td>
              <td class="num">${r.fetched}</td><td class="num">${r.inserted}</td><td class="num">${r.updated}</td>
            </tr>
            ${r.message ? `<tr><td colspan="7" style="padding-top:0"><div class="run-msg">${esc(r.message)}</div></td></tr>` : ''}
          `).join('')}</tbody></table></div>`
      : `<div class="empty">还没有采集记录</div>`;

    if (!items.some(r => r.status === 'running')) stopRunPolling();
  } catch (e) { errorBox($('#runs'), e); }
}

function statusLabel(s) {
  return { success: '成功', running: '进行中', failed: '失败', partial: '部分成功', blocked: '被风控拦截' }[s] || s;
}

function startRunPolling() {
  stopRunPolling();
  refreshRuns();
  state.runTimer = setInterval(async () => {
    await refreshRuns();
    await refreshTopStat();
  }, 2500);
}
function stopRunPolling() {
  if (state.runTimer) { clearInterval(state.runTimer); state.runTimer = null; }
  loadOptions().then(() => { state.loaded = {}; });
}

$('#btn-refresh-runs').onclick = refreshRuns;

// ==========================================================================
// 初始化
// ==========================================================================
async function loadOptions() {
  try {
    state.options = await api('/api/meta/filters');
    const sortSel = $('#sort');
    if (!sortSel.options.length) {
      sortSel.innerHTML = state.options.sorts
        .map(s => `<option value="${s.value}">${esc(s.label)}</option>`).join('');
    }
    renderFilterPanel();
    renderMatchCities();
  } catch (e) { errorBox($('#filter-panel'), e); }
}

function renderMatchCities() {
  const box = $('#match-cities');
  if (!box || !state.options?.cities) return;
  box.innerHTML = '';
  state.options.cities.slice(0, 12).forEach(c => {
    const b = document.createElement('button');
    b.className = 'chip' + (state.matchCities.has(c.value) ? ' on' : '');
    b.textContent = c.value;
    b.onclick = () => {
      state.matchCities.has(c.value) ? state.matchCities.delete(c.value) : state.matchCities.add(c.value);
      renderMatchCities();
    };
    box.appendChild(b);
  });
}

(async function init() {
  // 先过登录闸门：没有身份就没有画像，也就没有可展示的雷达
  await Account.boot();
  await Promise.all([loadOptions(), refreshTopStat()]);
  await renderRadar();      // 首屏就是雷达：直接告诉你「该投哪几个」
  doSearch(1);              // 搜索页在后台预载，切过去无需等待
})();
