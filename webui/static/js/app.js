/* ============================================================
   app.js — 启动、标签路由、快捷键、登录门
   必须最后加载（依赖前面所有模块）
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, $$, el, api, icon, toast, getToken, setToken, initTheme, cycleTheme,
    bindModalDismiss, closeModal, openModal, applyTheme } = OCS.core;

  const VIEWS = {
    dashboard: { title: '概览', sub: '题库规模与最近动态', load: () => OCS.dashboard.load() },
    questions: { title: '题库', sub: '查看、编辑与检索全部题目', load: () => { OCS.questions.loadFilters(); OCS.questions.load(); } },
    import: { title: '导入 / 导出', sub: '从 CSV、Excel 批量导入题目', load: () => { } },
    ocs: { title: '对接 OCS', sub: '生成题库配置并自测链路', load: () => OCS.ocs.load() },
    playground: { title: '测试台', sub: '手动验证查询链路与上游接口', load: () => { } },
    settings: { title: '配置', sub: 'AI 接口、服务与安全设置', load: () => OCS.settings.load() },
  };

  let currentView = 'dashboard';

  /* ---------------- 视图切换 ---------------- */

  function switchView(name, options) {
    if (!VIEWS[name]) name = 'dashboard';
    currentView = name;
    const opts = options || {};

    document.querySelectorAll('.nav-item').forEach((item) => {
      item.classList.toggle('active', item.dataset.view === name);
    });
    document.querySelectorAll('.view').forEach((view) => {
      view.classList.toggle('active', view.id === 'view-' + name);
    });

    const meta = VIEWS[name];
    const title = $('page-title');
    if (title) title.textContent = meta.title;
    const sub = $('page-sub');
    if (sub) sub.textContent = meta.sub;

    // 显示「新增」按钮只在题库页
    const addBtn = $('top-add');
    if (addBtn) addBtn.classList.toggle('hidden', name !== 'questions');

    if (!opts.skipHash) {
      const hash = '#/' + name;
      if (location.hash !== hash) history.replaceState(null, '', hash);
    }

    closeSidebar();
    if (!opts.skipLoad) {
      Promise.resolve(meta.load()).catch((error) => {
        console.error('视图加载失败', error);
      });
    }
  }

  /* ---------------- 侧边栏（移动端） ---------------- */

  function openSidebar() {
    $('sidebar').classList.add('open');
    if (!$('scrim')) {
      const scrim = el('div', { class: 'scrim', id: 'scrim' });
      scrim.addEventListener('click', closeSidebar);
      document.body.append(scrim);
    }
  }

  function closeSidebar() {
    $('sidebar').classList.remove('open');
    const scrim = $('scrim');
    if (scrim) scrim.remove();
  }

  /* ---------------- 登录门 ---------------- */

  function showGate(message) {
    $('app').classList.add('hidden');
    $('login-gate').classList.remove('hidden');
    $('login-error').textContent = message || '';
    const input = $('login-token');
    if (input) { input.value = ''; input.focus(); }
  }

  function enterApp() {
    $('login-gate').classList.add('hidden');
    $('app').classList.remove('hidden');
    // 按 hash 恢复视图：刷新 / 直接打开深链接（如 #/questions）时
    // 不触发 hashchange，需要显式路由一次，否则永远落在概览页。
    applyRoute();
  }

  async function tryLogin(token) {
    setToken(token);
    try {
      await api('/api/config');
      return true;
    } catch (error) {
      setToken('');
      if (error.unauthorized) return false;
      throw error;
    }
  }

  /* ---------------- 快捷键 ---------------- */

  function isTyping(event) {
    const node = event.target;
    if (!node) return false;
    const tag = node.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
      || node.isContentEditable;
  }

  function initShortcuts() {
    let pendingG = false;
    let gTimer = null;

    document.addEventListener('keydown', (event) => {
      // Esc 关闭弹窗 / 抽屉
      if (event.key === 'Escape') {
        const modals = document.querySelectorAll('.modal:not(.hidden)');
        if (modals.length) {
          closeModal(modals[modals.length - 1].id);
          return;
        }
        if (!$('drawer').classList.contains('hidden')) {
          OCS.questions.closeDetail();
          return;
        }
        closeSidebar();
        return;
      }

      if (isTyping(event)) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;

      // g 前缀导航：g d / g q / g i / g o / g s
      if (pendingG) {
        const map = {
          d: 'dashboard', q: 'questions', i: 'import',
          o: 'ocs', t: 'playground', s: 'settings',
        };
        if (map[event.key]) {
          event.preventDefault();
          switchView(map[event.key]);
        }
        pendingG = false;
        clearTimeout(gTimer);
        return;
      }

      if (event.key === 'g') {
        pendingG = true;
        gTimer = setTimeout(() => { pendingG = false; }, 1200);
        return;
      }

      if (event.key === '/') {
        event.preventDefault();
        if (currentView !== 'questions') switchView('questions');
        setTimeout(() => $('q-keyword').focus(), 60);
        return;
      }

      if (event.key === 'n' && currentView === 'questions') {
        event.preventDefault();
        OCS.questions.openEdit(null);
        return;
      }

      if (event.key === '?') {
        event.preventDefault();
        openModal('shortcut-modal');
        return;
      }

      if (event.key === 't') {
        event.preventDefault();
        cycleTheme();
      }
    });
  }

  /* ---------------- 初始化 ---------------- */

  function bindChrome() {
    document.querySelectorAll('.nav-item').forEach((item) => {
      item.addEventListener('click', () => switchView(item.dataset.view));
    });

    const menu = $('menu-toggle');
    if (menu) menu.addEventListener('click', openSidebar);

    const themeBtn = $('theme-btn');
    if (themeBtn) themeBtn.addEventListener('click', cycleTheme);

    const logout = $('logout-btn');
    if (logout) {
      logout.addEventListener('click', () => {
        setToken('');
        showGate('已退出，请重新输入 token');
      });
    }

    const topAdd = $('top-add');
    if (topAdd) {
      topAdd.addEventListener('click', () => OCS.questions.openEdit(null));
    }

    const refresh = $('top-refresh');
    if (refresh) {
      refresh.addEventListener('click', () => {
        Promise.resolve(VIEWS[currentView].load()).catch(() => { });
      });
    }

    const gateForm = $('login-form');
    if (gateForm) {
      gateForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const value = $('login-token').value.trim();
        const error = $('login-error');
        error.textContent = '验证中…';
        try {
          const okToGo = await tryLogin(value);
          if (okToGo) {
            enterApp();
            toast('登录成功', 'ok');
            bootstrapData();
          } else {
            error.textContent = 'token 不正确';
          }
        } catch (err) {
          error.textContent = '连接失败：' + err.message;
        }
      });
    }

    window.addEventListener('hashchange', applyRoute);
    window.addEventListener('resize', () => {
      if (window.innerWidth > 900) closeSidebar();
    });
  }

  function applyRoute() {
    const hash = location.hash.replace(/^#\/?/, '');
    const [path] = hash.split('?');
    if (!path) {
      switchView('dashboard');
      return;
    }
    if (VIEWS[path]) {
      const restored = path === 'questions' && OCS.questions.applyHash();
      switchView(path, { skipHash: true, skipLoad: !restored ? false : false });
    } else {
      switchView('dashboard');
    }
  }

  async function bootstrapData() {
    try {
      const cfg = await api('/api/config');
      // 主题优先用本地存储，其次用服务端配置
      if (!localStorage.getItem('ocs_theme')) {
        applyTheme(cfg.ui_theme || 'dark');
      }
      updateStatusBar(cfg);
    } catch (error) {
      console.warn('读取配置失败', error);
    }
    switchView(currentView);
  }

  function updateStatusBar(cfg) {
    const upstream = $('status-upstream');
    if (upstream) {
      upstream.innerHTML = '';
      upstream.append(
        el('span', { class: 'status-dot ok' }),
        el('span', { text: cfg.model || '未配置模型' }),
      );
      upstream.title = cfg.endpoint || '';
    }
    const auth = $('status-auth');
    if (auth) {
      auth.innerHTML = '';
      auth.append(
        el('span', { class: 'status-dot ' + (cfg.admin_token_set ? 'ok' : 'warn') }),
        el('span', { text: cfg.admin_token_set ? '已启用鉴权' : '未启用鉴权' }),
      );
    }
  }

  async function start() {
    initTheme('dark');
    bindModalDismiss();
    initShortcuts();
    bindChrome();

    OCS.dashboard && OCS.dashboard;
    OCS.questions.init();
    OCS.importer.init();
    OCS.dedupe.init();
    OCS.ocs.init();
    OCS.playground.init();
    OCS.upstream.init();
    OCS.settings.init();

    OCS.core.setUnauthorizedHandler((message) => {
      setToken('');
      showGate(message + '，请重新输入');
    });

    // URL 带 ?token=xxx 时自动登录：方便「书签直达」场景，也方便
    // 自动化截图 / 集成测试。登录后把 token 从地址栏抹掉，避免被
    // 复制粘贴或历史记录泄漏。
    const urlToken = new URLSearchParams(location.search).get('token');
    if (urlToken) {
      setToken(urlToken);
      const clean = new URL(location.href);
      clean.searchParams.delete('token');
      history.replaceState(null, '', clean.pathname + clean.hash);
    }

    if (!getToken()) {
      // 先用无需鉴权的 /api/auth 判断是否真的需要 token，
      // 避免拿受保护接口去试探、在控制台留下一堆 401
      let auth;
      try {
        auth = await api('/api/auth');
      } catch (error) {
        showGate('无法连接服务：' + error.message);
        return;
      }
      if (!auth.auth_required) {
        enterApp();
        bootstrapData();
        return;
      }
      showGate();
      return;
    }

    try {
      await api('/api/config');
      enterApp();
      bootstrapData();
    } catch (error) {
      if (error.unauthorized) {
        setToken('');
        showGate();
      } else {
        showGate('无法连接服务：' + error.message);
      }
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})(window.OCS);
