/* ==========================================================================
   账号：登录闸门 + 个人中心

   闸门在数据加载之前挡住整个界面。这不只是"防止看到 401 报错"——
   个人档案、项目库、简历、画像分数全都是按用户隔离的，没有身份就没有
   任何可展示的内容，先登录再进来是唯一说得通的顺序。

   会话用 HttpOnly Cookie 承载，所以这里不碰 token、也不写 localStorage：
   浏览器自己带上，JS 读不到，XSS 也偷不走。
   ========================================================================== */

const Account = (() => {
  let me = null;                       // 当前登录用户
  let resolveBoot = null;              // 登录成功后放行 init()
  let closeMenuBound = false;          // document 上的「点空白关菜单」只挂一次

  const $a = (s) => document.querySelector(s);

  // ---------- 请求 ----------
  async function call(path, body, method = 'POST') {
    const res = await fetch(path, {
      method,
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) throw new Error(data.detail || res.statusText);
    return data;
  }

  async function state() {
    try { return await call('/api/auth/state', null, 'GET'); }
    catch (_) { return { needs_setup: true, authenticated: false }; }
  }

  // ---------- 闸门 ----------
  function gateHTML(needsSetup) {
    const first = needsSetup;
    return `
      <div class="gate-box">
        <div class="gate-logo"><div class="logo-mark">校</div></div>
        <h2>${first ? '创建你的账号' : '登录'}</h2>
        <p class="gate-sub">${first
          ? '这是本机上的第一个账号，将成为管理员。所有数据只存在你自己的电脑上。'
          : '个人档案、项目库与生成记录都按账号隔离。'}</p>

        <div id="gate-error"></div>

        <label class="gate-field">
          <span>用户名</span>
          <input class="input" id="gate-user" autocomplete="username"
                 placeholder="3–32 位，字母数字下划线">
        </label>
        <label class="gate-field">
          <span>密码</span>
          <input class="input" id="gate-pass" type="password"
                 autocomplete="${first ? 'new-password' : 'current-password'}"
                 placeholder="至少 8 位，不能全是数字或字母">
        </label>
        <label class="gate-field" id="gate-name-wrap" ${first ? '' : 'hidden'}>
          <span>显示名称<em>（可选）</em></span>
          <input class="input" id="gate-name" placeholder="给自己起个称呼">
        </label>

        <button class="btn gate-submit" id="gate-submit">
          ${first ? '创建并进入' : '登录'}
        </button>

        <div class="gate-switch">
          ${first ? '' : '<a href="#" id="gate-to-register">没有账号？注册一个</a>'}
          <span id="gate-to-login-wrap" hidden>
            <a href="#" id="gate-to-login">已有账号？去登录</a>
          </span>
        </div>

        <p class="gate-foot">
          密码用 PBKDF2-SHA256（20 万轮加盐）哈希后存储，明文不落盘、不进日志。
        </p>
      </div>`;
  }

  function showGate(needsSetup) {
    // 每次都重建元素而不是复用旧的。复用的话，改写 innerHTML 只换掉子节点，
    // 挂在 #gate 自身上的 keydown 监听器会一次次叠加——登出再登录后按一次
    // 回车会发出两个登录请求，还会让失败计数翻倍。
    $a('#gate')?.remove();
    const el = document.createElement('div');
    el.id = 'gate';
    el.className = 'gate';
    document.body.appendChild(el);
    el.innerHTML = gateHTML(needsSetup);
    el.classList.add('on');
    document.body.classList.add('gated');

    let mode = needsSetup ? 'register' : 'login';

    const err = (msg) => {
      $a('#gate-error').innerHTML = msg
        ? `<div class="notice danger">${Chart.esc(msg)}</div>` : '';
    };

    const setMode = (m) => {
      mode = m;
      $a('#gate h2').textContent = m === 'register' ? '创建账号' : '登录';
      $a('#gate-submit').textContent = m === 'register' ? '创建并进入' : '登录';
      $a('#gate-name-wrap').hidden = m !== 'register';
      const toReg = $a('#gate-to-register');
      if (toReg) toReg.parentElement.hidden = false;
      $a('#gate-to-login-wrap').hidden = m !== 'register';
      if (toReg) toReg.hidden = m === 'register';
      err('');
    };

    $a('#gate-to-register')?.addEventListener('click', (e) => {
      e.preventDefault(); setMode('register');
    });
    $a('#gate-to-login')?.addEventListener('click', (e) => {
      e.preventDefault(); setMode('login');
    });

    const submit = async () => {
      const username = $a('#gate-user').value.trim();
      const password = $a('#gate-pass').value;
      if (!username || !password) return err('用户名和密码都要填');

      const btn = $a('#gate-submit');
      btn.disabled = true;
      btn.textContent = '处理中…';
      try {
        const payload = { username, password };
        if (mode === 'register') payload.display_name = $a('#gate-name').value.trim() || null;
        const r = await call(mode === 'register' ? '/api/auth/register' : '/api/auth/login',
                             payload);
        // 会话中途失效后重新登录：页面上还挂着上一个账号的雷达、简历、项目库。
        // 登录的可能是另一个人，所以整页重来，不做增量刷新。
        if (!resolveBoot) {
          location.reload();
          return;
        }
        me = r.user;
        hideGate();
        if (r.adopted_rows) {
          // 老用户升级后最担心的就是"我的数据呢"，第一时间告诉他
          setTimeout(() => alert(
            `已接管升级前录入的 ${r.adopted_rows} 条个人数据（档案 / 项目库 / 生成记录）。`
          ), 300);
        }
        resolveBoot(true);
        resolveBoot = null;
      } catch (e) {
        err(e.message);
        btn.disabled = false;
        btn.textContent = mode === 'register' ? '创建并进入' : '登录';
      }
    };

    $a('#gate-submit').addEventListener('click', submit);
    $a('#gate').addEventListener('keydown', (e) => { if (e.key === 'Enter') submit(); });
    setTimeout(() => $a('#gate-user')?.focus(), 50);
  }

  function hideGate() {
    $a('#gate')?.classList.remove('on');
    document.body.classList.remove('gated');
    renderUserChip();
  }

  // ---------- 顶栏用户区 ----------
  function renderUserChip() {
    const box = $a('#userbox');
    if (!box) return;
    if (!me) { box.innerHTML = ''; return; }
    const name = me.display_name || me.username;
    box.innerHTML = `
      <button class="userchip" id="userchip">
        <span class="avatar">${Chart.esc(name.slice(0, 1).toUpperCase())}</span>
        <span class="uname">${Chart.esc(name)}</span>
        ${me.role === 'admin' ? '<span class="role">管理员</span>' : ''}
      </button>
      <div class="usermenu" id="usermenu">
        <a href="#" data-act="account">个人中心</a>
        <a href="#" data-act="password">修改密码</a>
        <a href="#" data-act="logout">退出登录</a>
      </div>`;

    $a('#userchip').onclick = (e) => {
      e.stopPropagation();
      $a('#usermenu').classList.toggle('on');
    };
    // 「点空白处关菜单」只挂一次。renderUserChip 每次登录都会跑，
    // 不加这个开关就会在 document 上越积越多个同样的监听器。
    if (!closeMenuBound) {
      document.addEventListener('click', () => $a('#usermenu')?.classList.remove('on'));
      closeMenuBound = true;
    }
    $a('#usermenu').onclick = async (e) => {
      const act = e.target.dataset?.act;
      if (!act) return;
      e.preventDefault();
      $a('#usermenu').classList.remove('on');
      if (act === 'logout') return logout();
      if (act === 'password') return changePassword();
      if (act === 'account') {
        document.querySelector('.tab[data-view="account"]')?.click();
      }
    };
  }

  async function logout() {
    try { await call('/api/auth/logout'); } catch (_) {}
    location.reload();     // 清空所有已加载的个人数据，避免残留在内存里
  }

  async function changePassword() {
    const oldp = prompt('当前密码：');
    if (!oldp) return;
    const newp = prompt('新密码（至少 8 位，不能全是数字或字母）：');
    if (!newp) return;
    try {
      const r = await call('/api/auth/password',
                           { old_password: oldp, new_password: newp });
      alert(r.note || '密码已修改');
      location.reload();   // 改密会踢掉所有会话，包括当前这个
    } catch (e) { alert('修改失败：' + e.message); }
  }

  // ---------- 启动 ----------
  async function boot() {
    const s = await state();
    if (s.authenticated) {
      me = s.user;
      renderUserChip();
      return true;
    }
    return new Promise((resolve) => {
      resolveBoot = resolve;
      showGate(s.needs_setup);
    });
  }

  /** 任何接口返回 401 都说明会话没了，直接把闸门放回来。 */
  function onUnauthorized() {
    if (document.body.classList.contains('gated')) return;
    me = null;
    showGate(false);
  }

  return { boot, onUnauthorized, logout, changePassword,
           get user() { return me; } };
})();
