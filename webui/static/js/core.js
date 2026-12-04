/* ============================================================
   core.js — 基础设施：请求、提示、格式化、主题、弹窗、快捷键
   所有模块挂在 window.OCS 命名空间下。
   ============================================================ */

window.OCS = window.OCS || {};

(function (OCS) {
  'use strict';

  const TOKEN_KEY = 'ocs_admin_token';
  const THEME_KEY = 'ocs_theme';

  /* ---------------- DOM ---------------- */

  const $ = (id) => document.getElementById(id);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key === 'html') node.innerHTML = value;
        else if (key.startsWith('on') && typeof value === 'function') {
          node.addEventListener(key.slice(2).toLowerCase(), value);
        } else if (value !== null && value !== undefined && value !== false) {
          node.setAttribute(key, value === true ? '' : value);
        }
      }
    }
    for (const child of [].concat(children || [])) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  /* ---------------- 转义与格式化 ---------------- */

  const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  /** HTML 转义。注意：先截断再转义，顺序反了会把实体截断成 &am */
  function escapeHtml(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/[&<>"']/g, (ch) => ESCAPES[ch]);
  }

  /** 截断并转义（顺序安全） */
  function clip(value, max) {
    const text = String(value === null || value === undefined ? '' : value);
    const cut = text.length > max ? text.slice(0, max) + '…' : text;
    return escapeHtml(cut);
  }

  function truncate(value, max) {
    const text = String(value === null || value === undefined ? '' : value);
    return text.length > max ? text.slice(0, max) + '…' : text;
  }

  function fmtTime(value) {
    if (!value) return '—';
    return String(value).replace('T', ' ').slice(0, 19);
  }

  function fmtSize(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(2) + ' MB';
  }

  function fmtRelative(value) {
    if (!value) return '—';
    const then = new Date(String(value).replace(' ', 'T'));
    if (isNaN(then)) return fmtTime(value);
    const diff = (Date.now() - then.getTime()) / 1000;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + ' 天前';
    return fmtTime(value).slice(0, 10);
  }

  function plural(n, unit) {
    return String(n) + ' ' + unit;
  }

  /* ---------------- 提示 ---------------- */

  function toast(message, kind, action) {
    const stack = $('toast-stack');
    if (!stack) return;
    const node = el('div', { class: 'toast ' + (kind || '') });
    node.append(el('span', { text: message }));
    // action: {label, fn} —— toast 上的操作按钮（如「撤销」）
    let done = false;
    if (action && action.label && typeof action.fn === 'function') {
      const btn = el('button', {
        class: 'toast-action',
        text: action.label,
        onclick: () => {
          done = true;
          btn.disabled = true;
          Promise.resolve(action.fn()).catch(() => {});
          dismiss();
        },
      });
      node.append(btn);
    }
    stack.append(node);
    const dismiss = () => {
      if (done) return;
      node.style.transition = 'opacity .2s, transform .2s';
      node.style.opacity = '0';
      node.style.transform = 'translateY(6px)';
      setTimeout(() => node.remove(), 220);
    };
    // 带操作按钮的 toast 停留更久，给用户反应时间
    const ttl = action ? 6000 : (kind === 'err' ? 4200 : 2600);
    setTimeout(dismiss, ttl);
  }

  /* ---------------- token ---------------- */

  function getToken() {
    return localStorage.getItem(TOKEN_KEY) || '';
  }
  function setToken(value) {
    if (value) localStorage.setItem(TOKEN_KEY, value);
    else localStorage.removeItem(TOKEN_KEY);
  }

  let onUnauthorized = null;

  /* ---------------- 请求 ---------------- */

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({}, options && options.headers);

    const token = getToken();
    if (token) opts.headers['X-Admin-Token'] = token;

    if (opts.body && typeof opts.body !== 'string' && !(opts.body instanceof FormData)) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }

    const response = await fetch(path, opts);
    const ctype = response.headers.get('content-type') || '';

    if (response.status === 401) {
      if (onUnauthorized) onUnauthorized('token 无效或已过期');
      const err = new Error('未授权');
      err.unauthorized = true;
      throw err;
    }

    if (ctype.includes('application/json')) {
      let body;
      try {
        body = await response.json();
      } catch (e) {
        throw new Error('响应不是合法 JSON（HTTP ' + response.status + '）');
      }
      if (!response.ok || body.success === false) {
        // 优先透出服务端给的 error / answer / msg，其次才是状态码
        const detail = body.error
          || (body.data && (body.data.answer || body.data.msg))
          || body.message
          || ('HTTP ' + response.status);
        const err = new Error(detail);
        err.payload = body;
        err.status = response.status;
        throw err;
      }
      return body.data !== undefined ? body.data : body;
    }

    if (!response.ok) {
      throw new Error('HTTP ' + response.status + ' ' + response.statusText);
    }
    return response.text();
  }

  /** 带按钮 loading 状态的请求包装 */
  async function withBusy(button, fn) {
    if (!button) return fn();
    const original = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span>';
    try {
      return await fn();
    } finally {
      button.disabled = false;
      button.innerHTML = original;
    }
  }

  async function copyText(text, label) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        // http 环境下 clipboard API 不可用，退回 textarea + execCommand
        const area = el('textarea', { style: 'position:fixed;opacity:0;top:0;left:0' });
        area.value = text;
        document.body.append(area);
        area.select();
        document.execCommand('copy');
        area.remove();
      }
      toast((label || '内容') + '已复制', 'ok');
      return true;
    } catch (e) {
      toast('复制失败，请手动选中复制', 'err');
      return false;
    }
  }

  /* ---------------- 主题 ---------------- */

  function applyTheme(theme) {
    const resolved = theme === 'auto'
      ? (window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark')
      : theme;
    document.documentElement.setAttribute('data-theme', resolved);
    document.documentElement.setAttribute('data-theme-mode', theme);
    const btn = $('theme-btn');
    if (btn) {
      btn.title = theme === 'dark' ? '切换到浅色' : theme === 'light' ? '切换到跟随系统' : '切换到深色';
      btn.dataset.mode = theme;
    }
  }

  function cycleTheme() {
    const order = ['dark', 'light', 'auto'];
    const current = localStorage.getItem(THEME_KEY)
      || document.documentElement.getAttribute('data-theme-mode') || 'dark';
    const next = order[(order.indexOf(current) + 1) % order.length];
    localStorage.setItem(THEME_KEY, next);
    applyTheme(next);
    toast('主题：' + ({ dark: '深色', light: '浅色', auto: '跟随系统' }[next]));
  }

  function initTheme(defaultTheme) {
    const stored = localStorage.getItem(THEME_KEY);
    applyTheme(stored || defaultTheme || 'dark');
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      if ((localStorage.getItem(THEME_KEY) || 'dark') === 'auto') applyTheme('auto');
    });
  }

  /* ---------------- 弹窗 / 抽屉 ---------------- */

  const modalStack = [];

  function openModal(id) {
    const node = $(id);
    if (!node) return;
    node.classList.remove('hidden');
    modalStack.push(id);
    const focusable = node.querySelector('input, textarea, select, button');
    if (focusable) setTimeout(() => focusable.focus(), 30);
  }

  function closeModal(id) {
    const node = $(id);
    if (!node) return;
    node.classList.add('hidden');
    const index = modalStack.indexOf(id);
    if (index >= 0) modalStack.splice(index, 1);
  }

  /** 点击遮罩关闭 */
  function bindModalDismiss(root) {
    (root || document).addEventListener('mousedown', (event) => {
      if (event.target.classList && event.target.classList.contains('modal')) {
        closeModal(event.target.id);
      }
    });
  }

  /* ---------------- 图标 ---------------- */

  const ICONS = {
    dashboard: '<path d="M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z"/>',
    list: '<path d="M3 5h18v2H3V5zm0 6h18v2H3v-2zm0 6h18v2H3v-2z"/>',
    upload: '<path d="M12 3l5 5h-3v6h-4V8H7l5-5zM5 18h14v2H5v-2z"/>',
    plug: '<path d="M7 2v6H5v2h2v3a5 5 0 0010 0v-3h2V8h-2V2h-2v6h-4V2H7zm3 8h4v3a2 2 0 11-4 0v-3z"/>',
    flask: '<path d="M9 2v6L4 19a2 2 0 001.8 3h12.4A2 2 0 0020 19L15 8V2h-6zm2 2h2v5l4 10H7l4-10V4z"/>',
    settings: '<path d="M12 8a4 4 0 100 8 4 4 0 000-8zm9 4a7.9 7.9 0 00-.1-1.2l2-1.6-2-3.4-2.4 1a8 8 0 00-2-1.2L16 3H8l-.5 2.6c-.7.3-1.4.7-2 1.2l-2.4-1-2 3.4 2 1.6a8.1 8.1 0 000 2.4l-2 1.6 2 3.4 2.4-1c.6.5 1.3.9 2 1.2L8 21h8l.5-2.6c.7-.3 1.4-.7 2-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2z"/>',
    search: '<path d="M15.5 14h-.8l-.3-.3a6.5 6.5 0 10-.7.7l.3.3v.8l5 5 1.5-1.5-5-5zm-6 0a4.5 4.5 0 110-9 4.5 4.5 0 010 9z"/>',
    file: '<path d="M6 2h8l6 6v14H6V2zm7 1.5V9h5.5L13 3.5z"/>',
    copy: '<path d="M16 1H4a2 2 0 00-2 2v14h2V3h12V1zm3 4H8a2 2 0 00-2 2v14a2 2 0 002 2h11a2 2 0 002-2V7a2 2 0 00-2-2z"/>',
    check: '<path d="M9 16.2L4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z"/>',
    close: '<path d="M19 6.4L17.6 5 12 10.6 6.4 5 5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12 19 6.4z"/>',
    menu: '<path d="M3 6h18v2H3V6zm0 5h18v2H3v-2zm0 5h18v2H3v-2z"/>',
    refresh: '<path d="M17.65 6.35A8 8 0 1019.73 14h-2.08A6 6 0 1112 6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>',
    trash: '<path d="M6 19a2 2 0 002 2h8a2 2 0 002-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"/>',
    edit: '<path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 000-1.41l-2.34-2.34a1 1 0 00-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/>',
    plus: '<path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z"/>',
    download: '<path d="M5 20h14v-2H5v2zM19 9h-4V3H9v6H5l7 7 7-7z"/>',
    warn: '<path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/>',
    info: '<path d="M11 7h2v2h-2V7zm0 4h2v6h-2v-6zm1-9a10 10 0 100 20 10 10 0 000-20z"/>',
    bolt: '<path d="M11 21h-1l1-7H7.5c-.6 0-.6-.3-.4-.7L13 2h1l-1 7h3.5c.5 0 .6.3.4.7L11 21z"/>',
    target: '<path d="M12 2a10 10 0 100 20 10 10 0 000-20zm0 2a8 8 0 110 16 8 8 0 010-16zm0 3a5 5 0 100 10 5 5 0 000-10zm0 2a3 3 0 110 6 3 3 0 010-6zm0 2a1 1 0 100 2 1 1 0 000-2z"/>',
    clock: '<path d="M12 2a10 10 0 100 20 10 10 0 000-20zm1 11h-4v-2h2V7h2v6z"/>',
    database: '<path d="M12 3C7.6 3 4 4.3 4 6s3.6 3 8 3 8-1.3 8-3-3.6-3-8-3zm0 18c-4.4 0-8-1.3-8-3v-3c0 1.7 3.6 3 8 3s8-1.3 8-3v3c0 1.7-3.6 3-8 3zm0-6c-4.4 0-8-1.3-8-3V9c0 1.7 3.6 3 8 3s8-1.3 8-3v3c0 1.7-3.6 3-8 3z"/>',
    sun: '<path d="M12 7a5 5 0 100 10 5 5 0 000-10zm0-5v3m0 14v3M2 12h3m14 0h3M4.9 4.9l2.1 2.1m10 10l2.1 2.1m0-14.2l-2.1 2.1m-10 10l-2.1 2.1"/>',
  };

  function icon(name, size) {
    const path = ICONS[name] || '';
    const attrs = 'xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="currentColor"';
    const sizeAttr = size ? ` width="${size}" height="${size}"` : '';
    return `<svg ${attrs}${sizeAttr}>${path}</svg>`;
  }

  /* ---------------- 确认框 ---------------- */

  function confirmAction(message, detail) {
    return new Promise((resolve) => {
      const wrap = el('div', { class: 'modal' });
      const card = el('div', { class: 'modal-card', style: 'width:420px' });
      card.append(
        el('div', { class: 'modal-head' }, [
          el('h3', { text: '确认操作' }),
        ]),
        el('p', { text: message, style: 'font-size:13.5px;line-height:1.7;margin-bottom:6px' }),
        detail ? el('p', { class: 'faint', text: detail }) : null,
      );
      const foot = el('div', { class: 'modal-foot' });
      const cancel = el('button', { class: 'btn ghost', text: '取消' });
      const confirm = el('button', { class: 'btn danger', text: '确认' });
      cancel.addEventListener('click', () => { wrap.remove(); resolve(false); });
      confirm.addEventListener('click', () => { wrap.remove(); resolve(true); });
      foot.append(cancel, confirm);
      card.append(foot);
      wrap.append(card);
      wrap.addEventListener('mousedown', (e) => {
        if (e.target === wrap) { wrap.remove(); resolve(false); }
      });
      document.body.append(wrap);
      confirm.focus();
    });
  }

  /* ---------------- 导出 ---------------- */

  OCS.core = {
    $, $$, el, icon, ICONS,
    escapeHtml, clip, truncate, fmtTime, fmtSize, fmtRelative, plural,
    toast, api, withBusy, copyText,
    getToken, setToken,
    setUnauthorizedHandler(fn) { onUnauthorized = fn; },
    initTheme, applyTheme, cycleTheme,
    openModal, closeModal, bindModalDismiss, confirmAction,
  };
})(window.OCS);
