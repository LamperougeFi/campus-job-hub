/* ==========================================================================
   生成工作台 + 项目库

   独立文件，不往 app.js 里继续堆（那边已近 1200 行）。
   共享 app.js 暴露的 $ / $$ / api / post / esc / loading / errorBox。
   ========================================================================== */

(function () {
  const LIB = { items: [], current: null, dirty: false };
  const WB = { jobs: [], last: null };

  /** 复制到剪贴板并在按钮上给出反馈。剪贴板 API 在非安全上下文会失败，所以要兜底。 */
  function copyText(btn, text) {
    const done = () => {
      const old = btn.textContent;
      btn.textContent = '已复制';
      setTimeout(() => { btn.textContent = old; }, 1500);
    };
    if (navigator.clipboard) {
      navigator.clipboard.writeText(text).then(done, () => fallback(text, done));
    } else {
      fallback(text, done);
    }
  }

  function fallback(text, done) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); done(); }
    catch (_) { alert('复制失败，请手动选中文本'); }
    ta.remove();
  }

  // 项目表单字段定义。抽成数据是为了让「加一个字段」= 加一行，
  // 而不是同时改渲染、读取、校验三处。
  const FIELDS = [
    { key: 'name', label: '项目名称', type: 'text', required: true,
      hint: '写清楚做了什么，别只写「XX系统」' },
    { key: 'role', label: '我的角色', type: 'text', hint: '如：产品负责人 / 后端开发' },
    { key: 'org', label: '归属', type: 'text', hint: '公司、学校课程，或个人项目' },
    { key: 'period', label: '时间', type: 'text', hint: '如：2025-02 ~ 2025-07' },
    { key: 'domain', label: '所属领域', type: 'text', hint: '用于与 JD 做粗筛匹配' },
    { key: 'skills', label: '技能标签', type: 'tags',
      hint: '与技能词典对齐的词，粗筛靠它。回车添加' },
    { key: 'keywords', label: '关键词', type: 'tags', hint: '其他可用于匹配的词' },
    { key: 'tech_stack', label: '技术栈', type: 'tags' },
    { key: 'problem', label: '解决的问题', type: 'textarea',
      hint: '这个项目要解决什么？没有问题就没有价值' },
    { key: 'approach', label: '我的做法', type: 'textarea',
      hint: '你具体做了什么、关键决策是什么。面试官会挖这里' },
    { key: 'outcome', label: '结果', type: 'textarea',
      hint: '最好能量化。数字请同时填进下面的 metrics' },
    { key: 'metrics', label: '量化数据', type: 'kv',
      hint: '★ 生成简历时只能引用这里的数字。填了才能用，不填 AI 也不会编' },
    { key: 'desc_short', label: '一句话描述', type: 'text', hint: '简历项目列表用' },
    { key: 'desc_medium', label: '中等描述', type: 'textarea', hint: '简历详述用，3-4 行' },
    { key: 'desc_long', label: '完整描述', type: 'textarea', hint: '面试讲述与求职信用' },
    { key: 'weight', label: '重要度', type: 'number', hint: '同分时优先选，默认 1.0' },
    { key: 'confidential', label: '涉密（生成时排除）', type: 'checkbox' },
  ];

  // ======================================================================
  // 项目库
  // ======================================================================
  async function renderLibrary(force) {
    if (LIB.items.length && !force) return;
    try {
      const [me, list] = await Promise.all([
        api('/api/me'), api('/api/db/projects'),
      ]);
      LIB.items = list.items || [];
      renderProfileBar(me);
      renderList();
      if (!LIB.current && LIB.items.length) selectProject(LIB.items[0].id);
      else if (!LIB.items.length) newProject();
    } catch (e) { errorBox($('#lib-list'), e); }
  }

  function renderProfileBar(me) {
    const p = me.me || {};
    const warn = [];
    const skeletons = LIB.items.filter(x => (x.name || '').includes('待补全')).length;
    if (skeletons) {
      warn.push(`有 <b>${skeletons}</b> 个项目还是骨架（名称含「待补全」）。
        这些骨架是按你 profile.yaml 里的真实经历生成的，但<b>具体做了什么、结果如何、
        有哪些数字，只有你知道</b>——系统不会替你编。填完之后生成的简历才有内容。`);
    }
    const noMetrics = LIB.items.filter(x => !Object.keys(x.metrics || {}).length).length;
    if (noMetrics) {
      warn.push(`有 <b>${noMetrics}</b> 个项目没填「量化数据」。生成简历时
        <b>只能引用 metrics 里的数字</b>——不填的话 AI 只会写定性描述，不会编一个百分比出来。`);
    }

    $('#lib-profile').innerHTML = `
      <div class="card" style="margin-bottom:16px">
        <div class="card-head">
          <h3>${esc(p.name_zh || '个人档案')}</h3>
          <div class="btn-row">
            <button class="btn ghost sm" id="lib-import">从 profile.yaml 导入</button>
          </div>
        </div>
        <div class="card-body">
          <div class="job-tags">
            ${p.graduation_date ? `<span class="tag">毕业 ${esc(p.graduation_date)}</span>` : ''}
            ${p.overseas_graduate ? '<span class="tag brand">境外毕业生</span>' : ''}
            ${p.credential_ready ? '<span class="tag ok">✓ 中留服认证已办妥</span>'
                                 : '<span class="tag danger">✗ 中留服认证未办</span>'}
            <span class="tag">${me.education?.length || 0} 段教育</span>
            <span class="tag">${me.experience?.length || 0} 段经历</span>
            <span class="tag brand">${LIB.items.length} 个项目</span>
          </div>
          ${warn.map(w => `<div class="notice warn" style="margin-top:12px">${w}</div>`).join('')}
        </div>
      </div>`;
    const btn = $('#lib-import');
    if (btn) btn.onclick = async () => {
      try {
        const r = await post('/api/me/import', {});
        alert(`导入完成：教育 ${r.education} 条、经历 ${r.experience} 条、项目骨架 ${r.project_skeletons} 个`);
        renderLibrary(true);
      } catch (e) { alert('导入失败：' + e.message); }
    };
  }

  function renderList() {
    const box = $('#lib-list');
    if (!LIB.items.length) {
      box.innerHTML = `<div class="empty" style="padding:28px">还没有项目<br>
        <span class="muted">点右上角新建，或从 profile.yaml 导入</span></div>`;
      return;
    }
    box.innerHTML = LIB.items.map(p => {
      const skeleton = (p.name || '').includes('待补全');
      const hasMetrics = Object.keys(p.metrics || {}).length > 0;
      return `<div class="job" data-pid="${p.id}" style="margin-bottom:8px;padding:11px 13px;
              ${LIB.current === p.id ? 'border-color:var(--brand)' : ''}">
        <div style="font-weight:600;font-size:13.5px">${esc((p.name || '未命名').slice(0, 28))}</div>
        <div class="muted" style="font-size:12px;margin-top:3px">
          ${esc(p.org || '—')} ${p.period ? '· ' + esc(p.period) : ''}
        </div>
        <div class="job-tags" style="margin-top:6px">
          ${skeleton ? '<span class="tag warn">骨架待补全</span>' : ''}
          ${hasMetrics ? '<span class="tag ok">有量化数据</span>' : '<span class="tag">无量化数据</span>'}
          ${p.confidential ? '<span class="tag danger">涉密</span>' : ''}
          ${(p.skills || []).slice(0, 3).map(s => `<span class="tag">${esc(s)}</span>`).join('')}
        </div>
      </div>`;
    }).join('');
    $$('#lib-list .job').forEach(el => {
      el.onclick = () => selectProject(+el.dataset.pid);
    });
  }

  function selectProject(id) {
    if (LIB.dirty && !confirm('当前项目有未保存的修改，确定切换吗？')) return;
    LIB.current = id;
    LIB.dirty = false;
    renderList();
    const p = LIB.items.find(x => x.id === id) || {};
    renderForm(p);
  }

  function newProject() {
    LIB.current = null;
    LIB.dirty = false;
    renderList();
    renderForm({ weight: 1.0, skills: [], keywords: [], tech_stack: [], metrics: {} });
  }

  function renderForm(p) {
    $('#lib-form-title').textContent = LIB.current ? `编辑项目 #${LIB.current}` : '新建项目';
    $('#lib-delete').style.display = LIB.current ? '' : 'none';

    $('#lib-form').innerHTML = FIELDS.map(f => {
      const v = p[f.key];
      let input = '';
      if (f.type === 'textarea') {
        input = `<textarea class="input" data-f="${f.key}" rows="3">${esc(v || '')}</textarea>`;
      } else if (f.type === 'checkbox') {
        input = `<label class="switch"><input type="checkbox" data-f="${f.key}" ${v ? 'checked' : ''}>
                 <span>勾选后该项目不会进入任何生成内容</span></label>`;
      } else if (f.type === 'number') {
        input = `<input class="input" type="number" step="0.1" data-f="${f.key}" value="${v ?? 1.0}">`;
      } else if (f.type === 'tags') {
        input = `<div data-tags="${f.key}">
          <input class="input" placeholder="输入后回车添加">
          <div class="chips" style="margin-top:7px">${(v || []).map(t =>
            `<button class="chip on" data-t="${esc(t)}">${esc(t)} ×</button>`).join('')}</div>
        </div>`;
      } else if (f.type === 'kv') {
        input = `<div data-kv="${f.key}">
          <div class="btn-row" style="margin-bottom:6px">
            <input class="input" placeholder="指标名，如「覆盖机房」" style="flex:1">
            <input class="input" placeholder="数值，如「12个」" style="flex:1">
            <button class="btn ghost sm" type="button">添加</button>
          </div>
          <div class="kv-list">${Object.entries(v || {}).map(([k, val]) =>
            `<div class="tag" data-k="${esc(k)}" style="margin:2px 4px 2px 0;display:inline-block">
               ${esc(k)}：<b>${esc(val)}</b> <span style="cursor:pointer;color:var(--danger)">×</span>
             </div>`).join('')}</div>
        </div>`;
      } else {
        input = `<input class="input" data-f="${f.key}" value="${esc(v ?? '')}">`;
      }
      return `<div class="fgroup">
        <div class="flabel"><span>${esc(f.label)}${f.required ? ' *' : ''}</span></div>
        ${input}
        ${f.hint ? `<p class="hint">${f.hint}</p>` : ''}
      </div>`;
    }).join('');

    bindFormWidgets();
  }

  function bindFormWidgets() {
    $$('#lib-form [data-f]').forEach(el => {
      el.addEventListener('input', () => { LIB.dirty = true; });
      el.addEventListener('change', () => { LIB.dirty = true; });
    });

    $$('#lib-form [data-tags]').forEach(wrap => {
      const input = wrap.querySelector('input');
      const chips = wrap.querySelector('.chips');
      input.onkeydown = e => {
        if (e.key !== 'Enter' || !input.value.trim()) return;
        e.preventDefault();
        const val = input.value.trim();
        if (![...chips.querySelectorAll('[data-t]')].some(c => c.dataset.t === val)) {
          const b = document.createElement('button');
          b.className = 'chip on'; b.dataset.t = val; b.textContent = val + ' ×';
          b.onclick = () => { b.remove(); LIB.dirty = true; };
          chips.appendChild(b);
          LIB.dirty = true;
        }
        input.value = '';
      };
      chips.querySelectorAll('[data-t]').forEach(b => {
        b.onclick = () => { b.remove(); LIB.dirty = true; };
      });
    });

    $$('#lib-form [data-kv]').forEach(wrap => {
      const [kIn, vIn] = wrap.querySelectorAll('input');
      const btn = wrap.querySelector('button');
      const list = wrap.querySelector('.kv-list');
      const add = () => {
        const k = kIn.value.trim(), v = vIn.value.trim();
        if (!k || !v) return;
        const d = document.createElement('div');
        d.className = 'tag'; d.dataset.k = k;
        d.style.cssText = 'margin:2px 4px 2px 0;display:inline-block';
        d.innerHTML = `${esc(k)}：<b>${esc(v)}</b> <span style="cursor:pointer;color:var(--danger)">×</span>`;
        d.querySelector('span').onclick = () => { d.remove(); LIB.dirty = true; };
        list.appendChild(d);
        kIn.value = vIn.value = '';
        LIB.dirty = true;
      };
      btn.onclick = add;
      vIn.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); add(); } };
      list.querySelectorAll('[data-k] span').forEach(s => {
        s.onclick = () => { s.parentElement.remove(); LIB.dirty = true; };
      });
    });
  }

  function collectForm() {
    const data = {};
    $$('#lib-form [data-f]').forEach(el => {
      const k = el.dataset.f;
      if (el.type === 'checkbox') data[k] = el.checked ? 1 : 0;
      else if (el.type === 'number') data[k] = parseFloat(el.value) || 1.0;
      else data[k] = el.value.trim() || null;
    });
    $$('#lib-form [data-tags]').forEach(w => {
      data[w.dataset.tags] = [...w.querySelectorAll('[data-t]')].map(b => b.dataset.t);
    });
    $$('#lib-form [data-kv]').forEach(w => {
      const obj = {};
      w.querySelectorAll('[data-k]').forEach(d => {
        obj[d.dataset.k] = d.querySelector('b').textContent;
      });
      data[w.dataset.kv] = obj;
    });
    return data;
  }

  // ======================================================================
  // 生成工作台
  // ======================================================================
  async function renderWorkbench(force) {
    if (WB.jobs.length && !force) return;
    try {
      const [st, radar] = await Promise.all([
        api('/api/generate/status'),
        api('/api/radar', { limit: 40 }),
      ]);
      renderGenStatus(st);

      WB.jobs = (radar.items || []).filter(j => j.tier !== 'X_excluded');
      $('#wb-job').innerHTML = WB.jobs.length
        ? WB.jobs.map(j => `<option value="${j.id}">[${j.score.toFixed(0)}分] ${esc(j.title)} — ${esc(j.company || '')}</option>`).join('')
        : '<option value="">（没有可用岗位，先去雷达页采集或放宽条件）</option>';

      $('#wb-hint').innerHTML = st.client.available
        ? `已连接 Anthropic API。今日已用 <b>$${st.usage.spend_today}</b> / 上限 $${st.client.daily_budget_usd}。
           缓存命中率 ${(st.usage.cache_hit_rate * 100).toFixed(0)}%。`
        : `当前为<b>离线模式</b>：内容由规则拼装，可用但不会针对 JD 做语言定制。`;
    } catch (e) { errorBox($('#wb-result'), e); }
  }

  function renderGenStatus(st) {
    const c = st.client;
    if (c.available) {
      $('#wb-status').innerHTML = `
        <div class="notice info" style="margin-bottom:16px">
          <b>AI 生成已启用</b>（${esc(c.models.resume)}）。
          今日花费 $${st.usage.spend_today} / 预算 $${c.daily_budget_usd}，
          累计 ${st.usage.calls} 次调用、$${st.usage.cost_usd}。
        </div>`;
      return;
    }
    $('#wb-status').innerHTML = `
      <div class="notice warn" style="margin-bottom:16px">
        <b>当前为离线模式 — 内容由规则生成，未调用 AI。</b><br>
        ${esc(c.hint || '')}<br>
        <span class="muted">离线结果的事实是准确的（都来自你的项目库），只是不会针对
        JD 重新组织语言。配置 Key 后点下面的「重新加载」即可切换，无需重启服务。</span>
        <div class="btn-row" style="margin-top:10px">
          <button class="btn ghost sm" id="wb-reload">重新加载 .env</button>
        </div>
      </div>`;
    const b = $('#wb-reload');
    if (b) b.onclick = async () => {
      try {
        const r = await post('/api/generate/reload', {});
        if (r.client.available) { alert('已检测到 API Key，切换为 AI 模式'); renderWorkbench(true); }
        else alert('仍未检测到 Key。请确认项目根目录下有 .env 文件，内容形如：\nANTHROPIC_API_KEY=sk-ant-...');
      } catch (e) { alert('重载失败：' + e.message); }
    };
  }

  async function runGenerate(useCache) {
    const jobId = +$('#wb-job').value;
    if (!jobId) { alert('请先选择一个岗位'); return; }
    const kind = $('#wb-kind').value;
    const box = $('#wb-result');
    loading(box, 'AI 正在生成，通常需要十几秒');

    try {
      const r = await post('/api/generate', { job_id: jobId, kind, use_cache: useCache, save: kind === 'resume' });
      WB.last = r;
      const job = WB.jobs.find(j => j.id === jobId) || {};
      renderResult(kind, r, job);
      renderWorkbench(true);
    } catch (e) { errorBox(box, e); }
  }

  function genMetaBar(g) {
    if (!g) return '';
    const tags = [];
    if (g.offline) tags.push('<span class="tag warn">规则生成·未调用 AI</span>');
    else tags.push(`<span class="tag ok">${esc(g.model)}</span>`);
    if (g.cached) tags.push('<span class="tag">命中缓存·未重复计费</span>');
    if (!g.offline && !g.cached) {
      tags.push(`<span class="tag">$${g.cost}</span>`);
      tags.push(`<span class="tag">${g.tokens_in}↓ ${g.tokens_out}↑ tokens</span>`);
      if (g.cache_read) tags.push(`<span class="tag ok">缓存命中 ${g.cache_read} tokens</span>`);
    }
    tags.push(`<span class="tag">${g.latency_ms}ms</span>`);
    return `<div class="job-tags" style="margin-bottom:10px">${tags.join('')}</div>`
      + (g.note ? `<div class="notice warn">${esc(g.note)}</div>` : '');
  }

  function factPanel(fc) {
    if (!fc) return '';
    if (fc.ok) {
      return `<div class="notice info"><b>✓ 事实校验通过</b><br>${esc(fc.message)}</div>`;
    }
    return `<div class="notice danger">
      <b>⚠ 事实校验未通过</b><br>${esc(fc.message)}
      <div style="margin-top:10px">
        ${(fc.unverified || []).map(u => `
          <div style="margin:7px 0;padding:8px 10px;background:rgba(220,38,38,.08);border-radius:6px">
            <b>${esc(u.value)}</b>${u.section ? ` <span class="muted">（${esc(u.section)}）</span>` : ''}
            <div class="muted" style="font-size:12px;margin-top:3px">${esc(u.context)}</div>
          </div>`).join('')}
      </div>
      <p class="hint">这些数字在项目库里找不到来源。若属实，请补进对应项目的「量化数据」；
      若是推算出来的，务必从简历中删除——面试被追问时说不清来源，代价远大于好看。</p>
    </div>`;
  }

  function renderResult(kind, r, job) {
    const jdPanel = `
      <div class="card">
        <div class="card-head"><h3>目标 JD</h3>
          <span class="sub">${job.score ? job.score.toFixed(0) + ' 分' : ''}</span></div>
        <div class="card-body">
          <div style="font-weight:650">${esc(job.title || '')}</div>
          <div class="muted" style="font-size:12.5px;margin:4px 0 10px">
            ${esc(job.company || '')} ${job.city ? '· ' + esc(job.city) : ''}
            ${job.salary_raw ? '· ' + esc(job.salary_raw) : ''}
          </div>
          <div class="jd" style="max-height:60vh;overflow:auto">${esc(job.description || '（无 JD 正文）')}</div>
        </div>
      </div>`;

    let main = '', side = '';

    if (kind === 'resume') {
      main = `<div class="card">
        <div class="card-head"><h3>定制简历</h3>
          <div class="btn-row">
            <button class="btn ghost sm" id="wb-copy">复制 Markdown</button>
            <button class="btn ghost sm" id="wb-download">下载 .md</button>
            <button class="btn sm" id="wb-docx">导出 Word</button>
          </div>
        </div>
        <div class="card-body">
          ${genMetaBar(r.generation)}
          <div class="jd" style="max-height:60vh;overflow:auto">${esc(r.markdown || '')}</div>
        </div>
      </div>`;
      side = `
        ${factPanel(r.fact_check)}
        <div class="card" style="margin-top:14px">
          <div class="card-head"><h3>选用的项目</h3>
            <span class="sub">${r.selection?.strategy ? esc(r.selection.strategy.slice(0, 24)) : ''}</span></div>
          <div class="card-body">
            ${(r.used_projects || []).map(p => `
              <div style="margin-bottom:10px">
                <div style="font-weight:600;font-size:13px">${esc(p.name || '')}</div>
                ${p.reason ? `<div class="muted" style="font-size:12px">${esc(p.reason)}</div>` : ''}
                ${p.emphasize ? `<div style="font-size:12px;color:var(--brand)">突出：${esc(p.emphasize)}</div>` : ''}
              </div>`).join('') || '<span class="muted">未选中任何项目</span>'}
          </div>
        </div>
        ${(r.resume?.tailoring_notes || []).length ? `
        <div class="card" style="margin-top:14px">
          <div class="card-head"><h3>针对性调整</h3></div>
          <div class="card-body"><ul style="padding-left:18px;margin:0">
            ${r.resume.tailoring_notes.map(n => `<li style="font-size:12.5px;margin:4px 0">${esc(n)}</li>`).join('')}
          </ul></div>
        </div>` : ''}`;

    } else if (kind === 'cover_letter') {
      main = `<div class="card">
        <div class="card-head"><h3>求职信</h3>
          <div class="btn-row">
            <button class="btn ghost sm" id="wb-copy">复制</button>
            <button class="btn sm" id="wb-docx">导出 Word</button>
          </div></div>
        <div class="card-body">${genMetaBar(r.generation)}
          <div class="jd">${esc(r.markdown || '')}</div></div>
      </div>`;
      side = factPanel(r.fact_check);

    } else if (kind === 'greeting') {
      const g = r.greeting || {};
      main = `<div class="card">
        <div class="card-head"><h3>开场语</h3>
          <span class="sub">${(g.message || '').length} 字 · 直接粘进聊天框</span>
          <button class="btn sm" id="wb-copy-msg">复制</button>
        </div>
        <div class="card-body">${genMetaBar(r.generation)}
          <div class="greet-main">${esc(g.message || '')}</div>
          ${g.hook ? `<p class="muted" style="margin-top:10px">抓手：${esc(g.hook)}</p>` : ''}
          ${(g.variants || []).length ? `<h4 class="acct-h4" style="margin-top:16px">换个角度</h4>
            ${g.variants.map(v => `<div class="greet-alt">${esc(v)}</div>`).join('')}` : ''}
        </div></div>`;
      side = `
        ${factPanel(r.fact_check)}
        <div class="card" style="margin-top:14px">
          <div class="card-head"><h3>为什么这样写</h3></div>
          <div class="card-body"><ul style="padding-left:18px;margin:0">
            ${(g.why_it_works || []).map(w => `<li style="font-size:12.5px;margin:5px 0">${esc(w)}</li>`).join('')}
          </ul></div></div>
        ${(g.avoid || []).length ? `<div class="card" style="margin-top:14px">
          <div class="card-head"><h3>别提这些</h3></div>
          <div class="card-body"><ul style="padding-left:18px;margin:0">
            ${g.avoid.map(a => `<li style="font-size:12.5px;margin:5px 0;color:var(--danger)">${esc(a)}</li>`).join('')}
          </ul></div></div>` : ''}`;

    } else if (kind === 'proposals') {
      // 提案的重点是 agent_prompt——它是「拿 AI 跑出来」那一步的入口，
      // 所以每个提案都给一个显眼的复制按钮。
      const props = r.proposals || [];
      main = `<div class="card">
        <div class="card-head"><h3>补齐项目提案</h3>
          <span class="sub">${props.length} 个 · 按工作量从轻到重</span></div>
        <div class="card-body">${genMetaBar(r.generation)}
          ${r.strategy ? `<p class="muted" style="margin-bottom:14px">${esc(r.strategy)}</p>` : ''}
          ${props.map((p, i) => `
            <div class="prop" data-idx="${i}">
              <div class="prop-head">
                <div>
                  <div class="prop-name">${esc(p.name || '')}</div>
                  <div class="muted" style="font-size:12.5px">${esc(p.pitch || '')}</div>
                </div>
                <span class="tag brand">${esc(p.effort || '')}</span>
              </div>
              <div class="job-tags" style="margin:8px 0">
                ${(p.gap_skills || []).map(s => `<span class="tag ok">补 ${esc(s)}</span>`).join('')}
                ${(p.tech_stack || []).map(s => `<span class="tag">${esc(s)}</span>`).join('')}
              </div>
              ${p.why_this_jd ? `<p style="font-size:12.5px;margin:6px 0">
                <b>为什么对这个岗位有说服力：</b>${esc(p.why_this_jd)}</p>` : ''}
              <div class="grid grid-2" style="gap:12px;margin-top:8px">
                <div><h4 class="acct-h4">里程碑</h4>
                  <ol class="prop-list">${(p.milestones || []).map(m => `<li>${esc(m)}</li>`).join('')}</ol></div>
                <div><h4 class="acct-h4">验收标准</h4>
                  <ul class="prop-list">${(p.acceptance || []).map(a => `<li>${esc(a)}</li>`).join('')}</ul></div>
              </div>
              ${p.resume_bullet ? `<p class="muted" style="font-size:12px;margin-top:8px">
                做完后简历上写：${esc(p.resume_bullet)}</p>` : ''}
              ${(p.risks || []).length ? `<p style="font-size:12px;color:var(--warn);margin-top:4px">
                可能卡住：${esc(p.risks.join('；'))}</p>` : ''}
              <div class="prop-prompt">
                <div class="prop-prompt-head">
                  <b>丢给编码 Agent 的启动指令</b>
                  <button class="btn sm" data-copy-prompt="${i}">复制指令</button>
                </div>
                <pre>${esc(p.agent_prompt || '')}</pre>
              </div>
            </div>`).join('') || '<span class="muted">没有生成提案</span>'}
        </div></div>`;
      side = `
        <div class="card">
          <div class="card-head"><h3>识别到的技能缺口</h3>
            <span class="sub">JD 要求 − 我已有</span></div>
          <div class="card-body">
            ${(r.gaps || []).map(g => `
              <div class="gap-row">
                <span>${esc(g.skill)}</span>
                <span class="muted">${g.jobs} 个岗位要求 · 稀缺度 ${g.weight}</span>
              </div>`).join('') || '<span class="muted">未识别出明确缺口</span>'}
          </div></div>
        <div class="notice info" style="margin-top:14px">
          <b>提案不是既有事实。</b>它单独存放，不会进项目库、不会进简历。
          真的做完之后，到「个人中心 → 补齐项目」点「转入项目库」，
          并把真实的量化结果填进 metrics。
        </div>
        <div class="btn-row" style="margin-top:12px">
          <button class="btn" id="wb-save-props">存下这批提案</button>
        </div>`;

    } else if (kind === 'interview') {
      const p = r.prep || {};
      const catLabel = { jd: 'JD 相关', resume: '简历追问', company: '公司相关' };
      main = `<div class="card">
        <div class="card-head"><h3>面试准备</h3>
          <span class="sub">${(p.questions || []).length} 道题</span></div>
        <div class="card-body">${genMetaBar(r.generation)}
          ${(p.questions || []).map((q, i) => `
            <div style="margin-bottom:16px;padding-bottom:14px;border-bottom:1px solid var(--border)">
              <div style="font-weight:650;font-size:13.5px">
                ${i + 1}. ${esc(q.question)}
                <span class="tag" style="margin-left:6px">${esc(catLabel[q.category] || q.category)}</span>
              </div>
              <div class="muted" style="font-size:12px;margin:5px 0">考察：${esc(q.why_asked || '')}</div>
              <ul style="padding-left:18px;margin:6px 0 0">
                ${(q.answer_outline || []).map(a => `<li style="font-size:12.5px;margin:3px 0">${esc(a)}</li>`).join('')}
              </ul>
            </div>`).join('')}
        </div></div>`;
      side = `
        <div class="card"><div class="card-head"><h3>反问面试官</h3></div>
          <div class="card-body"><ul style="padding-left:18px;margin:0">
            ${(p.questions_to_ask || []).map(q => `<li style="font-size:12.5px;margin:5px 0">${esc(q)}</li>`).join('')}
          </ul></div></div>
        <div class="card" style="margin-top:14px">
          <div class="card-head"><h3>可能被追问的薄弱处</h3></div>
          <div class="card-body"><ul style="padding-left:18px;margin:0">
            ${(p.weak_spots || []).map(w => `<li style="font-size:12.5px;margin:5px 0">${esc(w)}</li>`).join('')}
          </ul></div></div>`;

    } else {
      const a = r.analysis || {};
      main = `<div class="card">
        <div class="card-head"><h3>JD 分析</h3>
          <span class="tag ${a.worth_applying ? 'ok' : 'warn'}">
            ${a.worth_applying ? '值得投' : '优先级低'}</span></div>
        <div class="card-body">${genMetaBar(r.generation)}
          <div class="notice ${a.worth_applying ? 'info' : 'warn'}">${esc(a.verdict || '')}</div>
          <h4 style="margin:14px 0 6px;font-size:13px;color:var(--text-3)">JD 背后真正在找什么</h4>
          <ul style="padding-left:18px">${(a.real_requirements || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
          <h4 style="margin:14px 0 6px;font-size:13px;color:var(--text-3)">我的优势</h4>
          <ul style="padding-left:18px">${(a.my_strengths || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
          <h4 style="margin:14px 0 6px;font-size:13px;color:var(--text-3)">明显差距</h4>
          <ul style="padding-left:18px">${(a.my_gaps || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
        </div></div>`;
    }

    $('#wb-result').innerHTML = side
      ? `<div class="grid" style="grid-template-columns:minmax(0,1fr) minmax(0,1.2fr) minmax(0,0.9fr)">
           ${jdPanel}${main}<div>${side}</div></div>`
      : `<div class="grid grid-2">${jdPanel}${main}</div>`;

    // 开场语：复制的是能直接发出去的那句话，不是整页 Markdown
    const copyMsg = $('#wb-copy-msg');
    if (copyMsg) copyMsg.onclick = () => copyText(copyMsg, r.greeting?.message || '');

    // 提案：复制 agent_prompt —— 这是「拿 AI 跑出来」那一步的入口
    $$('[data-copy-prompt]').forEach(btn => {
      btn.onclick = () => copyText(btn,
        (r.proposals || [])[+btn.dataset.copyPrompt]?.agent_prompt || '');
    });

    const saveProps = $('#wb-save-props');
    if (saveProps) saveProps.onclick = async () => {
      saveProps.disabled = true;
      try {
        const out = await post('/api/generate', {
          job_id: job.id, kind: 'proposals', use_cache: true, save: true,
        });
        saveProps.textContent = `已存 ${(out.proposal_ids || []).length} 个`;
      } catch (e) {
        alert('保存失败：' + e.message);
        saveProps.disabled = false;
      }
    };

    const copyBtn = $('#wb-copy');
    if (copyBtn) copyBtn.onclick = () => {
      navigator.clipboard.writeText(r.markdown || '').then(
        () => { copyBtn.textContent = '已复制'; setTimeout(() => copyBtn.textContent = '复制 Markdown', 1500); },
        () => alert('复制失败，请手动选中文本'));
    };
    const dl = $('#wb-download');
    if (dl) dl.onclick = () => {
      const blob = new Blob([r.markdown || ''], { type: 'text/markdown;charset=utf-8' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `简历_${(job.company || '').slice(0, 10)}_${(job.title || '').slice(0, 14)}.md`;
      a.click();
      URL.revokeObjectURL(a.href);
    };

    // Word 排版要靠结构化数据（哪段是公司、哪段是时间），所以走后端导出，
    // 而不是把这里的 Markdown 文本塞进一个 .docx 段落里
    const docx = $('#wb-docx');
    if (docx) docx.onclick = () => exportDocx(docx, {
      kind, format: 'docx', job_id: job.id,
      resume: r.resume, letter: r.letter, markdown: r.markdown || '',
    });
  }

  /** 调后端导出接口并触发下载。文件名以服务端返回的为准。 */
  async function exportDocx(btn, payload) {
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '导出中…';
    try {
      const res = await fetch('/api/export', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        credentials: 'same-origin',
      });
      if (!res.ok) {
        let detail = res.statusText;
        try { detail = (await res.json()).detail || detail; } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = filenameFrom(res.headers.get('content-disposition'))
        || `导出_${Date.now()}.docx`;
      a.click();
      URL.revokeObjectURL(a.href);
      btn.textContent = '已导出';
    } catch (e) {
      alert('导出失败：' + e.message);
      btn.textContent = old;
    } finally {
      btn.disabled = false;
      setTimeout(() => { btn.textContent = old; }, 2000);
    }
  }

  /** 从 Content-Disposition 里取文件名，优先 RFC 5987 的 filename*（中文靠它）。 */
  function filenameFrom(header) {
    if (!header) return '';
    const star = header.match(/filename\*=UTF-8''([^;]+)/i);
    if (star) { try { return decodeURIComponent(star[1]); } catch (_) {} }
    const plain = header.match(/filename="?([^";]+)"?/i);
    return plain ? plain[1] : '';
  }

  // ======================================================================
  // 接线
  // ======================================================================
  document.addEventListener('DOMContentLoaded', bind);
  if (document.readyState !== 'loading') bind();

  let bound = false;
  function bind() {
    if (bound) return;
    bound = true;

    $('#wb-run').onclick = () => runGenerate(true);
    $('#wb-run-fresh').onclick = () => runGenerate(false);
    $('#lib-new').onclick = newProject;
    $('#lib-save').onclick = async () => {
      const data = collectForm();
      if (!data.name) { alert('项目名称必填'); return; }
      try {
        if (LIB.current) await fetch(`/api/db/projects/${LIB.current}`, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(data),
        }).then(r => { if (!r.ok) throw new Error('保存失败'); });
        else {
          const created = await post('/api/db/projects', data);
          LIB.current = created.id;
        }
        LIB.dirty = false;
        await renderLibrary(true);
        alert('已保存');
      } catch (e) { alert('保存失败：' + e.message); }
    };
    $('#lib-delete').onclick = async () => {
      if (!LIB.current || !confirm('确定删除这个项目？不可撤销。')) return;
      try {
        await fetch(`/api/db/projects/${LIB.current}`, { method: 'DELETE' });
        LIB.current = null;
        await renderLibrary(true);
      } catch (e) { alert('删除失败：' + e.message); }
    };

    // ---- URL 入库 ----
    const mt = $('#inbox-manual-toggle');
    if (mt) mt.onclick = () => {
      const box = $('#inbox-manual');
      const on = box.style.display === 'none';
      box.style.display = on ? '' : 'none';
      mt.textContent = on ? '收起手动录入' : '手动录入 JD';
    };

    const runInbox = $('#inbox-run');
    if (runInbox) runInbox.onclick = async () => {
      const urls = ($('#inbox-urls').value || '').split('\n')
        .map(s => s.trim()).filter(Boolean);
      const manual = {};
      const map = { title: 'inbox-title', company: 'inbox-company',
                    city: 'inbox-city', salary: 'inbox-salary', description: 'inbox-desc' };
      for (const [k, id] of Object.entries(map)) {
        const v = ($('#' + id)?.value || '').trim();
        if (v) manual[k] = v;
      }
      if (!urls.length && !manual.title) {
        alert('请粘贴至少一个链接，或在手动区填写岗位名称'); return;
      }
      const box = $('#inbox-result');
      loading(box, urls.length > 1 ? `正在入库 ${urls.length} 个岗位（限速 2 秒/个）` : '正在抓取并解析');
      runInbox.disabled = true;
      try {
        const r = await post('/api/inbox', {
          urls, manual: Object.keys(manual).length ? manual : null,
          respect_robots: $('#inbox-robots').checked,
        });
        box.innerHTML = (r.items || []).map(it => {
          if (!it.ok) {
            return `<div class="notice danger" style="margin-bottom:8px">
              <b>未能入库</b> ${esc(it.url || '')}<br>${esc(it.note || '')}</div>`;
          }
          const trustTag = { high: 'ok', medium: '', low: 'warn' }[it.trust] || '';
          return `<div class="notice ${it.needs_review ? 'warn' : 'info'}" style="margin-bottom:8px">
            <b>${esc(it.title)}</b>${it.company ? ' — ' + esc(it.company) : ''}
            <span class="tag ${trustTag}">来源可信度 ${esc(it.trust)}</span>
            ${it.inserted ? '<span class="tag ok">新增</span>' : '<span class="tag">已更新</span>'}
            ${it.note ? `<br><span class="muted">${esc(it.note)}</span>` : ''}
          </div>`;
        }).join('') || '<div class="muted">没有结果</div>';
        if (r.succeeded !== undefined) {
          box.innerHTML = `<div class="notice info"><b>批量入库完成</b>：
            成功 ${r.succeeded} 个，失败 ${r.failed} 个</div>` + box.innerHTML;
        }
      } catch (e) { errorBox(box, e); }
      finally { runInbox.disabled = false; }
    };

    // 接管 app.js 的视图切换：给这两个新页面挂上各自的渲染
    const tabs = $('#tabs');
    if (tabs) tabs.addEventListener('click', e => {
      const btn = e.target.closest('.tab');
      if (!btn) return;
      if (btn.dataset.view === 'workbench') renderWorkbench();
      if (btn.dataset.view === 'library') renderLibrary();
    });
  }

  window.Workbench = { renderWorkbench, renderLibrary };
})();
