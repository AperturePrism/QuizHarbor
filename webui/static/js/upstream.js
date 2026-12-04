/* ============================================================
   upstream.js — 外部题库的增删改查
   题库定义完全由配置驱动，UI 支持添加/编辑/删除/排序/试查。
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, el, api, icon, escapeHtml, toast, withBusy, openModal, closeModal,
    confirmAction, copyText } = OCS.core;

  let state = {
    banks: [],
    templates: [],
    adapters: ['generic', 'yanxi', 'ocs'],
    placeholders: ['title', 'options', 'type'],
    enabled: true,
    timeout: 15,
  };

  /* ---------------- 加载 ---------------- */

  async function load() {
    let data;
    try {
      data = await api('/api/upstream/banks');
    } catch (error) {
      toast('读取题库配置失败：' + error.message, 'err');
      return;
    }
    state = Object.assign(state, data);

    const enabled = $('up-enabled');
    if (enabled) enabled.checked = Boolean(data.enabled);
    const timeout = $('up-timeout');
    if (timeout) timeout.value = data.timeout || 15;

    const tokenInput = $('up-yanxi-token');
    if (tokenInput) {
      tokenInput.value = data.yanxi_token || '';
      const hint = $('up-yanxi-token-hint');
      if (hint) {
        hint.textContent = data.yanxi_token_set
          ? '已配置。留空或保持打码值即不改动。'
          : '言溪题库需要 token，未填则查询会失败。';
      }
    }

    renderBanks();
    renderTemplates();
  }

  /* ---------------- 列表渲染 ---------------- */

  function renderBanks() {
    const wrap = $('up-banks');
    if (!wrap) return;
    wrap.innerHTML = '';

    if (!state.banks.length) {
      wrap.append(el('div', { class: 'empty-state', style: 'padding:32px' }, [
        el('div', { html: icon('plug') }),
        el('div', { class: 'title', text: '还没有配置任何外部题库' }),
        el('div', { class: 'hint', text: '从下面的模板一键添加，或点「添加自定义题库」' }),
      ]));
      renderOrder();
      return;
    }

    state.banks.forEach((bank, index) => wrap.append(renderBankRow(bank, index)));
    renderOrder();
  }

  function renderBankRow(bank, index) {
    const card = el('div', {
      class: 'panel',
      style: 'margin-bottom:10px;padding:13px 15px',
      'data-id': bank.id,
    });

    const head = el('div', { class: 'row wrap', style: 'gap:10px' });

    // 启用开关
    const toggle = el('input', {
      type: 'checkbox', checked: bank.enabled !== false,
      title: bank.enabled !== false ? '点击禁用' : '点击启用',
    });
    toggle.style.accentColor = 'var(--accent)';
    toggle.addEventListener('change', async () => {
      try {
        await api(`/api/upstream/banks/${encodeURIComponent(bank.id)}`, {
          method: 'PUT', body: { enabled: toggle.checked },
        });
        bank.enabled = toggle.checked;
        toast(toggle.checked ? '已启用' : '已禁用', 'ok');
        renderOrder();
      } catch (error) {
        toggle.checked = !toggle.checked;
        toast('操作失败：' + error.message, 'err');
      }
    });
    head.append(toggle);

    // 名称 + 信息
    head.append(el('div', { class: 'grow', style: 'min-width:180px' }, [
      el('div', { class: 'row', style: 'gap:7px' }, [
        el('strong', { text: bank.display_name || bank.id }),
        el('span', { class: 'tag', text: bank.method.toUpperCase() }),
        el('span', { class: 'tag' + (bank.adapter === 'yanxi' ? ' ai' : ''),
          text: bank.adapter }),
      ]),
      el('div', { class: 'faint mono', style: 'margin-top:4px',
        text: bank.url }),
    ]));

    // 上移 / 下移
    const move = (delta) => async (event) => {
      const ids = state.banks.map((b) => b.id);
      const target = index + delta;
      if (target < 0 || target >= ids.length) return;
      [ids[index], ids[target]] = [ids[target], ids[index]];
      await withBusy(event.currentTarget, async () => {
        try {
          await api('/api/upstream/banks/order', {
            method: 'POST', body: { order: ids },
          });
          state.banks = ids.map((id) => state.banks.find((b) => b.id === id));
          renderBanks();
        } catch (error) {
          toast('排序失败：' + error.message, 'err');
        }
      });
    };

    head.append(el('div', { class: 'row', style: 'gap:4px' }, [
      el('button', {
        class: 'btn mini ghost', title: '上移', disabled: index === 0,
        onclick: move(-1),
      }, [el('span', { text: '↑' })]),
      el('button', {
        class: 'btn mini ghost', title: '下移',
        disabled: index === state.banks.length - 1,
        onclick: move(1),
      }, [el('span', { text: '↓' })]),
      el('button', {
        class: 'btn mini', title: '试查一次',
        onclick: (e) => testOne(e.currentTarget, bank),
      }, [el('span', { html: icon('flask') })]),
      el('button', {
        class: 'btn mini', title: '编辑',
        onclick: () => openEditor(bank),
      }, [el('span', { html: icon('edit') })]),
      el('button', {
        class: 'btn mini danger', title: '删除',
        onclick: () => removeBank(bank),
      }, [el('span', { html: icon('trash') })]),
    ]));

    card.append(head);
    return card;
  }

  function renderTemplates() {
    const wrap = $('up-templates');
    if (!wrap) return;
    wrap.innerHTML = '';

    if (!state.templates.length) {
      wrap.append(el('span', { class: 'faint', text: '内置模板都已添加。' }));
      return;
    }

    state.templates.forEach((tpl) => {
      wrap.append(el('button', {
        class: 'btn mini',
        title: tpl.url,
        onclick: async (event) => {
          await withBusy(event.currentTarget, async () => {
            try {
              await api('/api/upstream/banks', {
                method: 'POST', body: { id: tpl.id },
              });
              toast(`已添加 ${tpl.name}`, 'ok');
              await load();
            } catch (error) {
              toast('添加失败：' + error.message, 'err');
            }
          });
        },
      }, [
        el('span', { html: icon('plus') }),
        el('span', { text: tpl.name }),
        tpl.needs_token ? el('span', { class: 'tag warn', text: '需 token' }) : null,
      ]));
    });
  }

  function renderOrder() {
    const order = $('up-order');
    if (!order) return;
    const names = state.banks
      .filter((b) => b.enabled !== false)
      .map((b) => b.display_name || b.id);
    order.textContent = names.length
      ? `查询顺序：本地缓存 → ${names.join(' → ')} → AI`
      : '查询顺序：本地缓存 → AI（未启用任何外部题库）';
  }

  /* ---------------- 编辑弹窗 ---------------- */

  let editing = null;

  function openEditor(bank) {
    editing = bank ? { ...bank } : null;
    $('ub-title').textContent = bank ? `编辑：${bank.display_name || bank.id}` : '添加自定义题库';

    $('ub-id').value = bank ? bank.id : '';
    $('ub-id').disabled = Boolean(bank);          // id 不可改
    $('ub-name').value = bank ? (bank.display_name || '') : '';
    $('ub-url').value = bank ? bank.url : '';
    $('ub-method').value = bank ? bank.method : 'post';
    $('ub-adapter').value = bank ? bank.adapter : 'generic';
    $('ub-headers').value = bank ? JSON.stringify(bank.headers || {}, null, 2) : '{}';
    $('ub-body').value = bank
      ? JSON.stringify(bank.body || {}, null, 2)
      : JSON.stringify({ title: '{title}', options: '{options}', type: '{type}' }, null, 2);
    $('ub-enabled').checked = bank ? bank.enabled !== false : true;

    const idHint = $('ub-id-hint');
    if (idHint) {
      idHint.textContent = bank
        ? 'id 是内部标识，创建后不可修改。'
        : '留空则按 url 自动生成。';
    }

    const result = $('ub-result');
    result.className = 'output';
    result.style.display = 'none';
    result.textContent = '';

    openModal('upstream-modal');
  }

  function collectEditor() {
    const errors = [];
    const headersRaw = $('ub-headers').value.trim() || '{}';
    const bodyRaw = $('ub-body').value.trim() || '{}';

    let headers, body;
    try {
      headers = JSON.parse(headersRaw);
      if (typeof headers !== 'object' || Array.isArray(headers)) {
        throw new Error('必须是对象');
      }
    } catch (e) {
      errors.push('请求头不是合法 JSON 对象：' + e.message);
    }
    try {
      body = JSON.parse(bodyRaw);
      if (typeof body !== 'object' || Array.isArray(body)) {
        throw new Error('必须是对象');
      }
    } catch (e) {
      errors.push('请求体不是合法 JSON 对象：' + e.message);
    }
    if (errors.length) return { errors };

    const payload = {
      name: $('ub-name').value.trim(),
      url: $('ub-url').value.trim(),
      method: $('ub-method').value,
      adapter: $('ub-adapter').value,
      headers,
      body,
      enabled: $('ub-enabled').checked,
    };
    if (!editing) {
      const id = $('ub-id').value.trim();
      if (id) payload.id = id;
    }
    if (!payload.url) return { errors: ['请求地址不能为空'] };
    return { payload };
  }

  async function saveBank() {
    const { payload, errors } = collectEditor();
    if (errors) {
      toast(errors[0], 'err');
      return;
    }

    const button = $('ub-save');
    await withBusy(button, async () => {
      try {
        if (editing) {
          await api(`/api/upstream/banks/${encodeURIComponent(editing.id)}`, {
            method: 'PUT', body: payload,
          });
        } else {
          await api('/api/upstream/banks', { method: 'POST', body: payload });
        }
        closeModal('upstream-modal');
        toast('已保存', 'ok');
        await load();
      } catch (error) {
        toast('保存失败：' + error.message, 'err');
      }
    });
  }

  /** 用当前表单（尚未保存）的配置试查一次 */
  async function tryEditor() {
    const { payload, errors } = collectEditor();
    if (errors) {
      toast(errors[0], 'err');
      return;
    }

    const out = $('ub-result');
    out.style.display = '';
    out.className = 'output';
    out.textContent = '试查中…';

    const button = $('ub-test');
    await withBusy(button, async () => {
      try {
        const data = await api('/api/upstream/preview', {
          method: 'POST',
          body: {
            bank: payload,
            title: $('ub-test-title').value.trim() || '中华人民共和国的首都是哪里',
            type: $('ub-test-type').value,
          },
        });
        out.className = 'output ' + (data.ok ? 'ok' : 'err');
        out.textContent = data.ok
          ? `✓ 查询成功（${data.elapsed}s）\n`
            + `题库返回的题干：${data.matched_question || '（未提供）'}\n`
            + `答案：${JSON.stringify(data.answer)}`
          : `✗ 没取到答案（${data.elapsed}s）\n`
            + `${data.error || '题库未收录这道题'}\n\n`
            + '如果这道题该题库确实没有，换个它一定有的题再试。\n'
            + '如果是地址/token/格式问题，上面会显示具体错误。';
      } catch (error) {
        out.className = 'output err';
        out.textContent = JSON.stringify(
          error.payload || { error: error.message }, null, 2);
      }
    });
  }

  /* ---------------- 单项测试 ---------------- */

  async function testOne(button, bank) {
    const out = $('up-test-output');
    out.style.display = '';
    out.className = 'output';
    out.textContent = `正在测试 ${bank.display_name || bank.id}…`;

    await withBusy(button, async () => {
      try {
        const data = await api('/api/upstream/preview', {
          method: 'POST',
          body: {
            bank,
            title: $('up-test-title').value.trim() || '中华人民共和国的首都是哪里',
            type: 'single',
          },
        });
        out.className = 'output ' + (data.ok ? 'ok' : 'err');
        out.textContent = data.ok
          ? `✓ ${data.bank}（${data.elapsed}s）答案 ${JSON.stringify(data.answer)}`
          : `✗ ${data.bank || bank.id}（${data.elapsed}s）`
            + `${data.error || '这道题该题库没收录'}`;
      } catch (error) {
        out.className = 'output err';
        out.textContent = '测试失败：' + error.message;
      }
    });
  }

  async function removeBank(bank) {
    const yes = await confirmAction(
      `确认删除「${bank.display_name || bank.id}」？`,
      '只删除这条配置，不影响已入库的题目。',
    );
    if (!yes) return;
    try {
      await api(`/api/upstream/banks/${encodeURIComponent(bank.id)}`, {
        method: 'DELETE',
      });
      toast('已删除', 'ok');
      await load();
    } catch (error) {
      toast('删除失败：' + error.message, 'err');
    }
  }

  /* ---------------- 全局设置 ---------------- */

  async function saveSettings() {
    const patch = {
      upstream_enabled: $('up-enabled').checked,
      upstream_timeout: Number($('up-timeout').value) || 15,
    };
    const token = $('up-yanxi-token').value.trim();
    if (token && !token.includes('********')) patch.yanxi_token = token;

    const button = $('up-save');
    await withBusy(button, async () => {
      try {
        await api('/api/config', { method: 'POST', body: patch });
        toast('已保存', 'ok');
        await load();
      } catch (error) {
        toast('保存失败：' + error.message, 'err');
      }
    });
  }

  async function runTestAll() {
    const out = $('up-test-output');
    out.style.display = '';
    out.className = 'output';
    out.textContent = '测试中…';

    const button = $('up-test-btn');
    await withBusy(button, async () => {
      try {
        const data = await api('/api/upstream/test', {
          method: 'POST',
          body: {
            title: $('up-test-title').value.trim() || '中华人民共和国的首都是哪里',
            type: 'single',
          },
        });
        if (!data.configured) {
          out.className = 'output err';
          out.textContent = '没有启用任何外部题库。先添加并启用一个。';
          return;
        }
        const lines = data.results.map((r) => {
          const mark = r.ok ? '✓' : '✗';
          const detail = r.ok
            ? `答案 ${JSON.stringify(r.answer)}`
            : (r.error || '这道题该题库没收录');
          return `${mark} ${r.name}（${r.elapsed}s）${detail}`;
        });
        const anyOk = data.results.some((r) => r.ok);
        out.className = 'output ' + (anyOk ? 'ok' : 'err');
        out.textContent = lines.join('\n');
        if (!anyOk) {
          out.textContent += '\n\n「没收录」说明该题库没有这道题，不代表配置有问题。'
            + '想确认配置是否正确，用每行的试查按钮换几道题试试。';
        }
      } catch (error) {
        out.className = 'output err';
        out.textContent = JSON.stringify(
          error.payload || { error: error.message }, null, 2);
      }
    });
  }

  /* ---------------- 初始化 ---------------- */

  function init() {
    const bind = (id, handler) => {
      const node = $(id);
      if (node) node.addEventListener('click', handler);
    };
    bind('up-save', saveSettings);
    bind('up-test-btn', runTestAll);
    bind('up-reload', load);
    bind('up-add', () => openEditor(null));
    bind('ub-save', saveBank);
    bind('ub-test', tryEditor);

    const body = $('ub-body');
    if (body) {
      body.addEventListener('blur', () => {
        // 简单格式化，方便编辑
        try {
          body.value = JSON.stringify(JSON.parse(body.value || '{}'), null, 2);
        } catch (e) { /* 保持原样，保存时报错 */ }
      });
    }

    // 占位符提示
    const ph = $('ub-placeholders');
    if (ph) {
      ph.innerHTML = '';
      state.placeholders.forEach((key) => {
        ph.append(el('button', {
          class: 'btn mini ghost',
          text: '{' + key + '}',
          title: '点击复制',
          onclick: () => copyText('{' + key + '}', '占位符'),
        }));
      });
    }
  }

  OCS.upstream = { init, load };
})(window.OCS);
