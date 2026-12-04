/* ============================================================
   ocs.js — 对接 OCS 页：配置生成、@connect 片段、浏览器内自测
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, el, api, icon, escapeHtml, toast, copyText, withBusy } = OCS.core;

  let currentVariant = 'simple';
  let currentMode = 'auto';
  let configData = null;

  const CHECKLIST_KEY = 'ocs_checklist_done';

  async function load(mode) {
    if (mode) currentMode = mode;
    try {
      configData = await api('/api/ocs/config?mode=' + encodeURIComponent(currentMode));
    } catch (error) {
      toast('加载 OCS 配置失败：' + error.message, 'err');
      return;
    }
    render();
  }

  function render() {
    const data = configData;
    if (!data) return;

    // ---- 地址与 @connect ----
    // 这两个是 readonly <input>，要用 value 而不是 textContent
    $('ocs-url').value = data.url;
    $('ocs-connect').value = data.connect_directive || '（无法从地址推断）';
    $('ocs-meta').textContent = data.userscript_meta || '—';

    // 用 127.0.0.1 或 localhost 时给出警告：脚本在别的机器上跑，这个地址不通
    const warn = $('ocs-url-warn');
    const isLoopback = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])/i.test(data.url);
    if (isLoopback) {
      warn.classList.remove('hidden');
      warn.innerHTML = '';
      warn.append(el('div', { class: 'notice warn' }, [
        el('span', { html: icon('warn') }),
        el('div', {}, [
          el('strong', { text: '当前地址是回环地址，OCS 脚本用不了。' }),
          document.createTextNode(
            ' 你正通过 127.0.0.1 访问管理台，所以自动推断出的地址也是它。'
            + '请从别的机器用局域网 IP 打开本页面，或在「配置」页把 ocs_public_url '
            + '设成本机在局域网里的地址（例如 http://192.168.1.100:5000）。'
          ),
        ]),
      ]));
    } else {
      warn.classList.add('hidden');
    }

    // ---- token 提示 ----
    const tokenNote = $('ocs-token-note');
    tokenNote.innerHTML = '';
    if (data.token_included) {
      tokenNote.append(el('div', { class: 'notice info' }, [
        el('span', { html: icon('info') }),
        el('div', { text: '配置里已带上 X-Admin-Token 请求头。注意 token 会明文存在 OCS 配置中。' }),
      ]));
    } else if (data.admin_token_set) {
      tokenNote.append(el('div', { class: 'notice ok' }, [
        el('span', { html: icon('check') }),
        el('div', { text: '查询接口 /api/query 未启用 token 校验，配置可直接使用。' }),
      ]));
    } else {
      tokenNote.append(el('div', { class: 'notice warn' }, [
        el('span', { html: icon('warn') }),
        el('div', {
          text: '当前没有设置 admin_token，管理接口任何人都能访问。'
            + '如果服务暴露在局域网或公网，建议在「配置」页设一个。',
        }),
      ]));
    }

    renderMode();
    renderVariant();
    renderChecklist();
  }

  function renderMode() {
    document.querySelectorAll('.mode-tab').forEach((tab) => {
      tab.classList.toggle('active', tab.dataset.mode === configData.mode);
    });

    // 入口列表
    const list = $('ocs-entries');
    if (list) {
      list.innerHTML = '';
      (configData.entries || []).forEach((entry) => {
        list.append(el('div', { class: 'row', style: 'gap:8px;margin-bottom:4px' }, [
          entry.tag ? el('span', { class: 'tag', text: entry.tag }) : null,
          el('code', { text: entry.url }),
        ]));
      });
    }

    // 多个入口时，复制的是合并后的配置
    const note = $('ocs-mode-note');
    if (note) {
      const n = (configData.entries || []).length;
      if (!configData.public_configured) {
        note.textContent = '还没配对外地址。在「配置」页填 ocs_public_url 后，'
          + '「域名」和「两个都填」才有第二个入口。';
      } else if (n > 1) {
        note.textContent = `已配置 ${n} 个入口，复制时会用 ### 连起来`
          + '（按顺序尝试，局域网优先）';
      } else {
        note.textContent = '只有一个入口。';
      }
    }
  }

  function renderVariant() {
    const variants = (configData && configData.variants) || {};
    const wrapper = variants[currentVariant] || variants.simple;
    if (!wrapper) {
      console.warn('缺少可用的配置变体', sorted(Object.keys(variants)));
      return;
    }
    $('ocs-json').textContent = JSON.stringify([wrapper], null, 2);
    $('ocs-handler').textContent = wrapper.handler || '';

    // 注意：模式标签也带 variant-tab 类（共用样式），
    // 这里必须只选有 data-variant 的，否则会误改 currentVariant
    document.querySelectorAll('.variant-tab[data-variant]').forEach((tab) => {
      tab.classList.toggle('active', tab.dataset.variant === currentVariant);
    });

    const note = $('ocs-variant-note');
    if (currentVariant === 'simple') {
      note.textContent = '官方文档的标准写法，日常使用选这个。';
    } else {
      note.textContent = '带错误信息回显：查不到题或服务出错时，会把原因显示在 OCS 界面上，排障时用。';
    }

    // 协议字段说明：这几个缺一个 OCS 就可能报错
    const detail = $('ocs-field-note');
    if (detail) {
      const d = wrapper.data || {};
      const rows = [
        ['images', '声明支持图片题。缺这个 OCS 会显示「暂不支持图片、公式等题目处理」'
                   + '并把题库标记为连接失败（400）'],
        ['v', '协议版本号，官方题库都用 2'],
        ['suggestion_title / suggestion_options', '话题建议参数，OCS 新版会传'],
        ['method', '用 POST —— 图片是 base64，GET 拼到 URL 上会超长'],
      ];
      detail.innerHTML = '';
      rows.forEach(([key, why]) => {
        detail.append(OCS.core.el('div', { style: 'margin-bottom:6px' }, [
          OCS.core.el('code', { text: key }),
          OCS.core.el('span', { class: 'faint', text: '  ' + why }),
        ]));
      });
      if (!d.images) {
        detail.append(OCS.core.el('div', { class: 'notice danger', style: 'margin-top:8px' }, [
          OCS.core.el('div', { text: '当前配置缺少 images 字段，OCS 会报连接失败。'
            + '请重新生成配置。' }),
        ]));
      }
    }
  }

  /* ---------------- 自测 ---------------- */

  async function selfTest() {
    const title = $('ocs-test-title').value.trim();
    if (!title) {
      toast('请输入一个测试题目', 'err');
      return;
    }
    const out = $('ocs-test-output');
    out.className = 'output';
    out.textContent = '请求中…';

    const button = $('ocs-test-btn');
    await withBusy(button, async () => {
      const steps = [];
      const started = Date.now();

      try {
        // 完全模拟 OCS 脚本：用生成的配置里的方式（POST + 这些字段）
        const payload = {
          title,
          type: $('ocs-test-type').value,
          options: '',
          images: [],
          suggestion_title: '',
          suggestion_options: '',
          v: '2',
        };
        steps.push({
          label: '发起请求',
          detail: `POST /api/query  title=${title.slice(0, 20)}…`,
          ok: true,
        });

        const response = await fetch('/api/query', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        steps.push({
          label: 'HTTP 状态',
          detail: String(response.status) + (response.ok ? '（服务端接受 POST）' : ''),
          ok: response.ok,
        });

        const body = await response.json();
        steps.push({
          label: '响应格式',
          detail: '顶层 code=' + body.code + '，answer=' + JSON.stringify(body.answer),
          ok: typeof body.code === 'number',
        });

        // 2. 用当前配置的 handler 语义解析
        const handlerResult = body.code === 1
          ? [body.question, body.answer]
          : [body.msg, undefined];

        steps.push({
          label: 'handler 解析结果',
          detail: JSON.stringify(handlerResult),
          ok: Boolean(handlerResult[1]),
        });

        const success = Boolean(handlerResult[1]);
        out.className = 'output ' + (success ? 'ok' : 'err');
        out.textContent = renderSteps(steps, Date.now() - started) + '\n\n' +
          '—— 完整响应 ——\n' + JSON.stringify(body, null, 2);

        if (success) toast('链路正常，OCS 应能取到答案', 'ok');
        else toast('能连通，但没取到答案（题库确实没有这题时会这样）', 'warn');
      } catch (error) {
        steps.push({ label: '请求失败', detail: error.message, ok: false });
        out.className = 'output err';
        out.textContent = renderSteps(steps, Date.now() - started);
        toast('链路异常：' + error.message, 'err');
      }
    });
  }

  function renderSteps(steps, elapsed) {
    const lines = steps.map((s) =>
      `${s.ok ? '✓' : '✗'} ${s.label}：${s.detail}`
    );
    lines.push('');
    lines.push(`耗时 ${elapsed} ms`);
    return lines.join('\n');
  }

  /* ---------------- 检查清单 ---------------- */

  const CHECKLIST = [
    { id: 'copy', text: '复制上面的题库配置' },
    { id: 'ocs', text: '打开 OCS，在「设置 → 题库配置」里粘贴并保存' },
    { id: 'connect', text: '如果请求失败，在油猴脚本头部加入 @connect 那一行（或把 @connect 模式设为宽松）' },
    { id: 'test', text: '用下方的自测确认链路通，再去实际页面答题' },
  ];

  function renderChecklist() {
    let done = {};
    try {
      done = JSON.parse(localStorage.getItem(CHECKLIST_KEY) || '{}');
    } catch (e) {
      done = {};
    }

    const list = $('ocs-checklist');
    list.innerHTML = '';
    CHECKLIST.forEach((item, index) => {
      const mark = el('span', {
        class: 'mark' + (done[item.id] ? ' done' : ''),
        text: done[item.id] ? '✓' : String(index + 1),
        title: '点击标记完成',
      });
      mark.addEventListener('click', () => {
        done[item.id] = !done[item.id];
        localStorage.setItem(CHECKLIST_KEY, JSON.stringify(done));
        renderChecklist();
      });
      list.append(el('li', {}, [mark, el('span', { text: item.text })]));
    });
  }

  /* ---------------- 初始化 ---------------- */

  function init() {
    document.querySelectorAll('.variant-tab[data-variant]').forEach((tab) => {
      tab.addEventListener('click', () => {
        currentVariant = tab.dataset.variant;
        renderVariant();
      });
    });

    const copyJson = $('ocs-copy-json');
    if (copyJson) {
      copyJson.addEventListener('click', () => {
        // 多入口时复制合并后的完整配置
        const text = (configData && configData.entries && configData.entries.length > 1)
          ? configData.combined
          : $('ocs-json').textContent;
        copyText(text, '题库配置');
      });
    }
    document.querySelectorAll('.mode-tab').forEach((tab) => {
      tab.addEventListener('click', () => load(tab.dataset.mode));
    });

    const copyConnect = $('ocs-copy-connect');
    if (copyConnect) {
      copyConnect.addEventListener('click', () => {
        copyText($('ocs-meta').textContent || $('ocs-connect').value, '@connect 片段');
      });
    }

    const testBtn = $('ocs-test-btn');
    if (testBtn) testBtn.addEventListener('click', selfTest);

    const reload = $('ocs-reload');
    if (reload) reload.addEventListener('click', load);
  }

  OCS.ocs = { init, load };
})(window.OCS);
