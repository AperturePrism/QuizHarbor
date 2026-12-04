/* ============================================================
   docs.js — 共享布局注入 + 代码高亮 + 主题
   每个页面只写 <main> 内容，导航/头尾由这里统一注入，改导航只改一处
   ============================================================ */

(function () {
  'use strict';

  const NAV = [
    {
      label: '开始',
      items: [
        { href: 'index.html', text: '概览' },
        { href: 'deploy.html', text: '部署' },
        { href: 'config.html', text: '配置' },
      ],
    },
    {
      label: '使用',
      items: [
        { href: 'ocs.html', text: '对接 OCS' },
        { href: 'webui.html', text: 'WebUI 指南' },
        { href: 'import.html', text: '导入与导出' },
        { href: 'upstream.html', text: '外部题库' },
        { href: 'api.html', text: 'API 参考' },
      ],
    },
    {
      label: '原理',
      items: [
        { href: 'normalize.html', text: '题干归一化' },
        { href: 'answers.html', text: '答案校验与对齐' },
        { href: 'how-it-works.html', text: '查询链路' },
        { href: 'images.html', text: '图片题' },
      ],
    },
    {
      label: '帮助',
      items: [
        { href: 'faq.html', text: 'FAQ / 故障排查' },
        { href: 'dev.html', text: '开发与测试' },
      ],
    },
  ];

  const LOGO = '<img src="images/logo.png" alt="" style="width:100%;height:100%;object-fit:cover;border-radius:inherit">';

  function currentFile() {
    const path = location.pathname.split('/').pop() || 'index.html';
    // how-it-works.html 是内容页，站点文件名避开图片 architecture.png
    return path;
  }

  function buildSidebar() {
    const file = currentFile();
    const nav = NAV.map((group) => `
      <div class="nav-group">
        <div class="label">${group.label}</div>
        ${group.items.map((item) => `
          <a href="${item.href}" class="${item.href === file ? 'active' : ''}">${item.text}</a>
        `).join('')}
      </div>
    `).join('');

    const aside = document.createElement('aside');
    aside.className = 'sidebar';
    aside.id = 'sidebar';
    aside.innerHTML = `
      <a class="brand" href="index.html">
        <span class="logo">${LOGO}</span>
        <span>Quiz<span class="harbor">Harbor</span></span>
      </a>
      ${nav}
    `;
    // 插进 .layout 容器内（main 的前面），而不是 body —— 否则
    // flex 布局断开：侧栏在 layout 外，main 被挤到看不见的位置。
    const layout = document.querySelector('.layout');
    const main = document.querySelector('main.content');
    layout.insertBefore(aside, main);

    const btn = document.createElement('button');
    btn.className = 'menu-btn';
    btn.textContent = '☰';
    btn.addEventListener('click', () => aside.classList.toggle('open'));
    document.body.append(btn);
  }

  /* 轻量代码高亮：注释 / 字符串 / 关键字，够用且零依赖 */
  function highlightCode() {
    document.querySelectorAll('pre code').forEach((block) => {
      let html = block.innerHTML
        .replace(/(&quot;|"|')(?:[^"'\n]|\\.)*?\1/g, (m) => `<span class="tok-str">${m}</span>`)
        .replace(/(^|\s)(#|\/\/)(?!.*<\/span>)(.*)$/gm, (m, pre, slash, rest) =>
          rest.includes('<span') ? m : `${pre}<span class="tok-com">${slash}${rest}</span>`)
        .replace(/\b(def|class|return|import|from|if|else|elif|for|while|try|except|with|as|in|not|and|or|None|True|False|const|let|function|async|await)\b/g,
          (m) => `<span class="tok-kw">${m}</span>`);
      block.innerHTML = html;
    });
  }

  // 主题跟随系统，与 WebUI 的默认一致
  if (!document.documentElement.dataset.theme) {
    document.documentElement.dataset.theme =
      matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }

  document.addEventListener('DOMContentLoaded', () => {
    buildSidebar();
    highlightCode();
  });
})();
