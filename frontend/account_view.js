/* ==========================================================================
   个人中心

   把「这套工具认为你是谁」一次性摊开给你看：
     个人档案   → 简历抬头与联系方式
     求职画像   → 雷达按什么规则给你打分（改完立刻重算）
     教育与经历 → AI 唯一可以引用的事实来源
     账号与数据 → 改密、导出、注销

   画像编辑器故意做成一个文本框而不是一堆表单控件：画像结构会随需求长出新
   字段，表单每加一个字段就要改一次前端，文本框不用；而且用户能直接看到全貌，
   知道系统究竟按哪些规则在筛岗位。

   文本用 JSON 而不是 YAML —— 画像本来就以 JSON 存在库里，用原生
   JSON.parse/stringify 就够了。为了让文本框显示成 YAML 而手写一个解析器，
   是给自己找 bug。
   ========================================================================== */

const AccountView = (() => {
  const $v = (s) => document.querySelector(s);
  let cache = { me: null, profile: null };

  /** 内部字段（_is_example 之类）不该出现在编辑框里。 */
  function toEditable(obj) {
    return JSON.stringify(obj, (k, v) => (k.startsWith('_') ? undefined : v), 2);
  }

  // ---------- 渲染 ----------
  const ME_FIELDS = [
    ['name_zh', '中文姓名', 'text'],
    ['name_en', '英文姓名', 'text'],
    ['phone', '手机', 'text'],
    ['email', '邮箱', 'text'],
    ['city_current', '现居城市', 'text'],
    ['city_target', '目标城市', 'text'],
    ['diploma_year', '毕业证落款年度', 'number'],
    ['graduation_date', '毕业时间（YYYY-MM）', 'text'],
    ['overseas_graduate', '境外院校毕业生', 'bool'],
    ['credential_ready', '中留服认证已办妥', 'bool'],
    ['summary', '一句话自我介绍', 'textarea'],
  ];

  async function render() {
    const u = Account.user;
    if (!u) return;

    try {
      const [meResp, profResp, facts, resumes, expStatus, props] = await Promise.all([
        api('/api/me'),
        api('/api/radar/profile'),
        api('/api/facts').catch(() => ({})),
        api('/api/resumes', { limit: 50 }).catch(() => ({ items: [] })),
        api('/api/export/status').catch(() => ({ docx: false })),
        api('/api/proposals').catch(() => ({ items: [] })),
      ]);
      cache.me = meResp;
      cache.profile = profResp.profile;

      renderKpis(u, meResp, facts);
      renderMe(meResp.me || {});
      renderProfile();
      renderHistory(meResp);
      renderResumes(resumes.items || [], expStatus);
      renderProposals(props.items || []);
      renderDanger(u);
    } catch (e) {
      $v('#acct-me').innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
    }
  }

  function renderKpis(u, meResp, facts) {
    const items = [
      ['账号', esc(u.display_name || u.username),
       u.role === 'admin' ? '管理员' : '普通用户'],
      ['项目库', meResp.project_count ?? 0, '生成简历的素材来源'],
      ['经历条数', (meResp.experience || []).length, '教育 ' + (meResp.education || []).length + ' 条'],
      ['可引用数字', Object.keys(facts.numbers || {}).length || 0, '事实校验的白名单'],
    ];
    $v('#acct-kpis').innerHTML = items.map(([k, v, d]) => `
      <div class="kpi"><div class="k">${k}</div><div class="v">${v}</div>
      <div class="d">${d}</div></div>`).join('');
  }

  function renderMe(me) {
    const rows = ME_FIELDS.map(([key, label, type]) => {
      const v = me[key];
      if (type === 'bool') {
        return `<label class="acct-row"><span>${label}</span>
          <input type="checkbox" data-me="${key}" ${v ? 'checked' : ''}></label>`;
      }
      if (type === 'textarea') {
        return `<label class="acct-row wide"><span>${label}</span>
          <textarea class="input" rows="3" data-me="${key}">${esc(v || '')}</textarea></label>`;
      }
      return `<label class="acct-row"><span>${label}</span>
        <input class="input" type="${type}" data-me="${key}" value="${esc(v ?? '')}"></label>`;
    }).join('');

    $v('#acct-me').innerHTML = `
      <div class="acct-form">${rows}</div>
      <div class="btn-row" style="margin-top:14px">
        <button class="btn" id="acct-me-save">保存档案</button>
        <button class="btn ghost" id="acct-me-import">从 profile.yaml 导入</button>
      </div>
      <div id="acct-me-msg"></div>`;

    $v('#acct-me-save').onclick = async () => {
      const data = {};
      document.querySelectorAll('[data-me]').forEach((el) => {
        const k = el.dataset.me;
        data[k] = el.type === 'checkbox' ? (el.checked ? 1 : 0)
                : el.value === '' ? null
                : el.type === 'number' ? Number(el.value) : el.value;
      });
      try {
        await post('/api/me', data);
        msg('#acct-me-msg', '已保存', 'info');
      } catch (e) { msg('#acct-me-msg', e.message, 'danger'); }
    };

    $v('#acct-me-import').onclick = async () => {
      if (!confirm('从 config/profile.yaml 导入教育与经历？已有内容不会被覆盖。')) return;
      try {
        const r = await post('/api/me/import', {});
        msg('#acct-me-msg',
            `导入教育 ${r.education} 条、经历 ${r.experience} 条、项目骨架 ${r.project_skeletons} 个`,
            'info');
        render();
      } catch (e) { msg('#acct-me-msg', e.message, 'danger'); }
    };
  }

  function renderProfile() {
    const p = cache.profile || {};
    const summary = [
      p.school && `${p.school} ${p.degree || ''} ${p.major || ''}`,
      p.graduation_date && `${p.graduation_date} 毕业`,
      p.graduate_window_until && `择业期至 ${p.graduate_window_until}`,
      p.cities_allowed?.length && `目标城市 ${p.cities_allowed.join('/')}`,
      p.min_salary_monthly && `月薪下限 ${p.min_salary_monthly}`,
    ].filter(Boolean);

    $v('#acct-profile').innerHTML = `
      ${p.is_example ? `<div class="notice warn">
        当前用的是<b>示例画像</b>，打分结果没有参考价值。请编辑下方内容改成你自己的。
      </div>` : ''}
      <ul class="acct-sum">${summary.map((s) => `<li>${esc(s)}</li>`).join('')}</ul>
      <div class="btn-row" style="margin:10px 0">
        <button class="btn sm ghost" id="acct-prof-edit">编辑完整画像</button>
        <button class="btn sm ghost" id="acct-prof-reload">用 profile.yaml 覆盖</button>
      </div>
      <div id="acct-prof-editor" hidden>
        <p class="muted" style="margin-bottom:6px">
          JSON 格式。改完保存，岗位雷达会立刻按新规则重新打分。
        </p>
        <textarea class="input mono" id="acct-prof-text" rows="18"
          spellcheck="false"></textarea>
        <div class="btn-row" style="margin-top:10px">
          <button class="btn" id="acct-prof-save">保存并重新打分</button>
          <button class="btn ghost" id="acct-prof-cancel">取消</button>
        </div>
      </div>
      <div id="acct-prof-msg"></div>`;

    $v('#acct-prof-edit').onclick = async () => {
      const box = $v('#acct-prof-editor');
      box.hidden = !box.hidden;
      if (box.hidden) return;
      try {
        // 摘要只有几个字段，编辑要拿完整那份
        const full = await api('/api/radar/profile/full');
        $v('#acct-prof-text').value = toEditable(full.profile);
      } catch (e) { msg('#acct-prof-msg', e.message, 'danger'); }
    };
    $v('#acct-prof-cancel').onclick = () => { $v('#acct-prof-editor').hidden = true; };

    $v('#acct-prof-save').onclick = async () => {
      try {
        let obj;
        try { obj = JSON.parse($v('#acct-prof-text').value); }
        catch (e) { throw new Error('JSON 格式有误：' + e.message); }
        if (!obj || !Object.keys(obj).length) throw new Error('内容为空');
        await api('/api/radar/profile', null, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ profile: obj }),
        });
        msg('#acct-prof-msg', '画像已更新，雷达会按新规则重新打分', 'info');
        state.loaded.radar = false;
        render();
      } catch (e) { msg('#acct-prof-msg', e.message, 'danger'); }
    };

    $v('#acct-prof-reload').onclick = async () => {
      if (!confirm('用 config/profile.yaml 的内容覆盖你当前的画像？')) return;
      try {
        await post('/api/radar/reload', {});
        msg('#acct-prof-msg', '已从 profile.yaml 重新导入', 'info');
        render();
      } catch (e) { msg('#acct-prof-msg', e.message, 'danger'); }
    };
  }

  function renderHistory(meResp) {
    const edu = (meResp.education || []).map((e) => `
      <li><b>${esc(e.school || '')}</b> ${esc(e.degree || '')} ${esc(e.major || '')}
      <span class="muted">${esc(e.start_date || '')} ~ ${esc(e.end_date || '')}</span></li>`).join('');
    const exp = (meResp.experience || []).map((e) => `
      <li><b>${esc(e.org || '')}</b> ${esc(e.role || '')}
      <span class="muted">${esc(e.start_date || '')} ~ ${esc(e.end_date || '至今')}</span>
      ${e.summary ? `<div class="muted">${esc(e.summary)}</div>` : ''}</li>`).join('');

    $v('#acct-history').innerHTML = `
      <div class="grid grid-2">
        <div><h4 class="acct-h4">教育背景</h4>
          <ul class="acct-list">${edu || '<li class="muted">还没有记录</li>'}</ul></div>
        <div><h4 class="acct-h4">工作与实习</h4>
          <ul class="acct-list">${exp || '<li class="muted">还没有记录</li>'}</ul></div>
      </div>
      <p class="muted" style="margin-top:12px">
        项目库在「项目库」页维护——那是生成简历时最主要的素材来源。
      </p>`;
  }

  function renderResumes(items, expStatus) {
    const box = $v('#acct-resumes');
    if (!items.length) {
      box.innerHTML = `<p class="muted">还没有生成过简历。到「生成工作台」选一个岗位试试——
        每份简历都是按那个 JD 定制的，所以是一岗一版，不是一份走天下。</p>`;
      return;
    }

    const rows = items.map(r => `
      <tr>
        <td>${esc(r.title || '未命名')}</td>
        <td class="muted">${esc((r.created_at || '').replace('T', ' ').slice(0, 16))}</td>
        <td class="muted">${r.size ? Math.round(r.size / 100) / 10 + ' 千字' : '—'}</td>
        <td class="acct-actions">
          <button class="btn sm ghost" data-export="${r.id}" data-fmt="md">.md</button>
          <button class="btn sm" data-export="${r.id}" data-fmt="docx"
            ${expStatus.docx ? '' : 'disabled title="需要 python-docx"'}>Word</button>
        </td>
      </tr>`).join('');

    box.innerHTML = `
      ${expStatus.docx ? '' : `<div class="notice warn">${esc(expStatus.hint || '')}</div>`}
      <table class="acct-table">
        <thead><tr><th>版本</th><th>生成时间</th><th>篇幅</th><th></th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;

    box.querySelectorAll('[data-export]').forEach(btn => {
      btn.onclick = () => downloadFile(
        btn, `/api/resumes/${btn.dataset.export}/export?format=${btn.dataset.fmt}`);
    });
  }

  const PROP_STATUS = {
    proposed: ['待开工', ''],
    building: ['进行中', 'brand'],
    done: ['已完成', 'ok'],
    dropped: ['已放弃', ''],
  };

  function renderProposals(items) {
    const box = $v('#acct-props');
    if (!items.length) {
      box.innerHTML = `<p class="muted">还没有提案。到「生成工作台」选一个目标岗位，
        生成类型选「补齐项目提案」——它会比对 JD 要求和你的项目库，
        算出缺什么，然后给出能立刻开工的项目（含可直接丢给编码 Agent 的指令）。</p>`;
      return;
    }

    box.innerHTML = items.map(p => {
      const [label, cls] = PROP_STATUS[p.status] || [p.status, ''];
      return `
      <div class="prop" data-pid="${p.id}">
        <div class="prop-head">
          <div>
            <div class="prop-name">${esc(p.name)}</div>
            <div class="muted" style="font-size:12.5px">${esc(p.pitch || '')}</div>
          </div>
          <span class="tag ${cls}">${esc(label)}</span>
        </div>
        <div class="job-tags" style="margin:8px 0">
          ${p.effort ? `<span class="tag brand">${esc(p.effort)}</span>` : ''}
          ${(p.gap_skills || []).map(s => `<span class="tag ok">补 ${esc(s)}</span>`).join('')}
        </div>
        ${p.repo_url ? `<p style="font-size:12.5px">仓库：
          <a href="${esc(p.repo_url)}" target="_blank" rel="noopener noreferrer">${esc(p.repo_url)}</a></p>` : ''}
        <details style="margin-top:8px">
          <summary class="muted" style="font-size:12.5px;cursor:pointer">展开里程碑与 Agent 指令</summary>
          <ol class="prop-list" style="margin-top:8px">
            ${(p.milestones || []).map(m => `<li>${esc(m)}</li>`).join('')}
          </ol>
          <div class="prop-prompt" style="margin-top:10px">
            <div class="prop-prompt-head">
              <b>丢给编码 Agent 的启动指令</b>
              <button class="btn sm" data-copy="${p.id}">复制指令</button>
            </div>
            <pre>${esc(p.agent_prompt || '')}</pre>
          </div>
        </details>
        <div class="btn-row" style="margin-top:10px">
          ${p.status === 'proposed' ? `<button class="btn sm ghost" data-set="${p.id}" data-status="building">开工</button>` : ''}
          ${p.status !== 'done' ? `<button class="btn sm" data-promote="${p.id}">做完了，转入项目库</button>` : ''}
          <button class="btn sm ghost" data-repo="${p.id}">填仓库地址</button>
          ${p.status !== 'dropped' && p.status !== 'done'
            ? `<button class="btn sm ghost" data-set="${p.id}" data-status="dropped">放弃</button>` : ''}
          <button class="btn sm ghost" data-del="${p.id}">删除</button>
        </div>
      </div>`;
    }).join('');

    box.querySelectorAll('[data-copy]').forEach(b => {
      const p = items.find(x => x.id === +b.dataset.copy);
      b.onclick = () => {
        navigator.clipboard?.writeText(p.agent_prompt || '').then(() => {
          b.textContent = '已复制';
          setTimeout(() => { b.textContent = '复制指令'; }, 1500);
        });
      };
    });

    box.querySelectorAll('[data-set]').forEach(b => {
      b.onclick = async () => {
        await api(`/api/proposals/${b.dataset.set}`, null, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: b.dataset.status }),
        });
        render();
      };
    });

    box.querySelectorAll('[data-repo]').forEach(b => {
      b.onclick = async () => {
        const url = prompt('仓库地址（GitHub 链接）：');
        if (url === null) return;
        await api(`/api/proposals/${b.dataset.repo}`, null, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repo_url: url.trim() }),
        });
        render();
      };
    });

    box.querySelectorAll('[data-del]').forEach(b => {
      b.onclick = async () => {
        if (!confirm('删除这个提案？')) return;
        await api(`/api/proposals/${b.dataset.del}`, null, { method: 'DELETE' });
        render();
      };
    });

    box.querySelectorAll('[data-promote]').forEach(b => {
      b.onclick = async () => {
        const outcome = prompt('这个项目实际做出了什么？（会写进项目库的「结果」）');
        if (outcome === null) return;
        // 数字单独问，且明确说明为什么不能编：生成简历时数字只能来自 metrics
        const raw = prompt(
          '有可以引用的量化数据吗？格式：说明=数值，多条用分号隔开\n' +
          '例：处理请求量=12万/天；响应时间=从 800ms 降到 120ms\n\n' +
          '没有就留空——AI 写简历时只能引用这里的数字，编一个等于给自己埋雷。');
        const metrics = {};
        (raw || '').split(/[;；]/).forEach(pair => {
          const [k, v] = pair.split(/[=＝]/);
          if (k && v) metrics[k.trim()] = v.trim();
        });
        try {
          const r = await api(`/api/proposals/${b.dataset.promote}/promote`, null, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ outcome: outcome.trim(), metrics }),
          });
          alert(r.note || '已转入项目库');
          render();
        } catch (e) { alert('转入失败：' + e.message); }
      };
    });
  }

  /** 走后端导出并下载，文件名以服务端返回的为准（中文靠 filename*）。 */
  async function downloadFile(btn, url) {
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '…';
    try {
      const res = await fetch(url, { credentials: 'same-origin' });
      if (!res.ok) {
        let detail = res.statusText;
        try { detail = (await res.json()).detail || detail; } catch (_) {}
        throw new Error(detail);
      }
      const blob = await res.blob();
      const cd = res.headers.get('content-disposition') || '';
      const star = cd.match(/filename\*=UTF-8''([^;]+)/i);
      const plain = cd.match(/filename="?([^";]+)"?/i);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = star ? decodeURIComponent(star[1]) : (plain ? plain[1] : '简历');
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) {
      alert('导出失败：' + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  function renderDanger(u) {
    $v('#acct-danger').innerHTML = `
      <div class="acct-meta">
        <div><span>用户名</span><b>${esc(u.username)}</b></div>
        <div><span>角色</span><b>${u.role === 'admin' ? '管理员' : '普通用户'}</b></div>
        <div><span>注册于</span><b>${esc((u.created_at || '').slice(0, 10))}</b></div>
        <div><span>上次登录</span><b>${esc((u.last_login_at || '').replace('T', ' ').slice(0, 16) || '—')}</b></div>
      </div>
      <div class="btn-row" style="margin-top:14px">
        <button class="btn ghost" id="acct-pw">修改密码</button>
        <button class="btn ghost" id="acct-logout-all">退出全部设备</button>
        <button class="btn ghost" id="acct-export">导出我的数据</button>
        <button class="btn danger" id="acct-delete">注销账号</button>
      </div>
      <div id="acct-danger-msg"></div>`;

    $v('#acct-pw').onclick = () => Account.changePassword();
    $v('#acct-logout-all').onclick = async () => {
      if (!confirm('所有设备都需要重新登录，包括当前这台。继续？')) return;
      await post('/api/auth/logout-all', {});
      location.reload();
    };

    $v('#acct-export').onclick = async () => {
      try {
        const [me, projects, exp, edu, resumes] = await Promise.all([
          api('/api/me'), api('/api/db/projects'), api('/api/db/experience'),
          api('/api/db/education'), api('/api/resumes', { limit: 100 }),
        ]);
        const blob = new Blob(
          [JSON.stringify({ exported_at: new Date().toISOString(), user: u.username,
                            me, projects, experience: exp, education: edu, resumes }, null, 2)],
          { type: 'application/json' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = `${u.username}-数据导出-${new Date().toISOString().slice(0, 10)}.json`;
        a.click();
        URL.revokeObjectURL(a.href);
      } catch (e) { msg('#acct-danger-msg', e.message, 'danger'); }
    };

    $v('#acct-delete').onclick = async () => {
      const typed = prompt(
        `注销会删除这个账号的全部个人数据（档案、项目库、简历、投递、生成记录），无法恢复。\n\n` +
        `确认请输入用户名：${u.username}`);
      if (typed !== u.username) return;
      try {
        await api(`/api/auth/users/${u.id}`, null, {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirm: typed }),
        });
        alert('账号已注销');
        location.reload();
      } catch (e) { msg('#acct-danger-msg', e.message, 'danger'); }
    };
  }

  function msg(sel, text, kind) {
    const el = document.querySelector(sel);
    if (el) el.innerHTML = `<div class="notice ${kind}" style="margin-top:12px">${esc(text)}</div>`;
  }

  return { render };
})();
