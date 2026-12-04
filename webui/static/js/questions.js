/* ============================================================
   questions.js — 题库表格：筛选、排序、分页、行内编辑、批量操作、抽屉
   ============================================================ */

(function (OCS) {
  'use strict';

  const {
    $, el, api, icon, escapeHtml, clip, fmtTime, fmtRelative, toast,
    withBusy, openModal, closeModal, confirmAction, copyText,
  } = OCS.core;

  const state = {
    page: 1,
    pageSize: 20,
    keyword: '',
    source: '',
    type: '',
    order: 'created_at DESC',
    total: 0,
    pages: 1,
    items: [],
    selected: new Set(),
    editingId: null,
    detailId: null,
  };

  const TYPE_LABELS = {
    '单选': '单选', '多选': '多选', '判断': '判断', '填空': '填空',
    single: '单选', multiple: '多选', judgement: '判断', completion: '填空',
  };

  const COLUMNS = [
    { key: 'question', label: '题目', sortable: true },
    { key: 'answer', label: '答案', sortable: true },
    { key: 'options', label: '选项', sortable: false },
    { key: 'type', label: '题型', sortable: true },
    { key: 'source', label: '来源', sortable: false },
    { key: 'created_at', label: '时间', sortable: true },
  ];

  /* ---------------- 加载 ---------------- */

  async function load() {
    const params = new URLSearchParams({
      page: state.page,
      page_size: state.pageSize,
      keyword: state.keyword,
      source: state.source,
      type: state.type,
      order: state.order,
    });

    let data;
    try {
      data = await api('/api/questions?' + params);
    } catch (error) {
      toast('加载题库失败：' + error.message, 'err');
      return;
    }

    state.items = data.items || [];
    state.total = data.total || 0;
    state.pages = data.pages || 1;
    state.selected.clear();

    renderRows();
    renderPager();
    renderBulkBar();

    const count = $('q-count');
    if (count) {
      count.textContent = state.keyword || state.source || state.type
        ? `筛选出 ${state.total} 条`
        : `共 ${state.total} 条`;
    }
    const navCount = $('nav-count-questions');
    if (navCount && !state.keyword && !state.source && !state.type) {
      navCount.textContent = state.total;
    }
    updateHash();
  }

  async function loadFilters() {
    try {
      const data = await api('/api/questions/filters');
      const typeSelect = $('q-type');
      const sourceSelect = $('q-source');

      if (typeSelect) {
        const current = typeSelect.value;
        typeSelect.innerHTML = '<option value="">全部题型</option>';
        (data.types || []).forEach((entry) => {
          if (!entry.type) return;
          typeSelect.append(el('option', {
            value: entry.type,
            text: `${TYPE_LABELS[entry.type] || entry.type} (${entry.count})`,
          }));
        });
        typeSelect.value = current;
      }

      if (sourceSelect) {
        const current = sourceSelect.value;
        sourceSelect.innerHTML = '<option value="">全部来源</option>';
        (data.sources || []).forEach((entry) => {
          if (!entry.source) return;
          sourceSelect.append(el('option', {
            value: entry.source,
            text: `${entry.source} (${entry.count})`,
          }));
        });
        sourceSelect.value = current;
      }
    } catch (error) {
      // 筛选项加载失败不阻塞主流程
      console.warn('加载筛选项失败', error);
    }
  }

  /* ---------------- 表格渲染 ---------------- */

  function renderRows() {
    const tbody = $('q-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    if (!state.items.length) {
      const searching = state.keyword || state.source || state.type;
      const box = el('div', { class: 'empty-state' }, [
        el('div', { html: icon('list') }),
        el('div', {
          class: 'title',
          text: searching ? '没有匹配的记录' : '题库还是空的',
        }),
        el('div', {
          class: 'hint',
          text: searching
            ? '换个关键词试试，或直接清除筛选条件'
            : '手工添加一条，或批量导入 CSV / Excel',
        }),
        // 空状态给出口：搜索时给「清除筛选」，真空库给「新增 / 导入」
        el('div', { class: 'actions' }, searching
          ? [el('button', { class: 'btn ghost', text: '清除筛选', onclick: () => resetFilters() })]
          : [
              el('button', { class: 'btn', text: '+ 新增题目', onclick: () => openEdit(null) }),
              el('button', {
                class: 'btn ghost', text: '去导入',
                onclick: () => { location.hash = '#/import'; },
              }),
            ]),
      ]);
      const tr = el('tr');
      const td = el('td', { colspan: '9' });
      td.append(box);
      tr.append(td);
      tbody.append(tr);
      return;
    }

    state.items.forEach((row) => tbody.append(renderRow(row)));
  }

  function renderRow(row) {
    const tr = el('tr', { 'data-id': row.id });
    if (state.selected.has(row.id)) tr.classList.add('selected');

    tr.append(el('td', { class: 'cb' }, [
      el('input', {
        type: 'checkbox',
        checked: state.selected.has(row.id),
        onchange: (event) => {
          if (event.target.checked) state.selected.add(row.id);
          else state.selected.delete(row.id);
          tr.classList.toggle('selected', event.target.checked);
          renderBulkBar();
        },
      }),
    ]));

    tr.append(el('td', { class: 'cell-id', text: String(row.id) }));

    const qCell = el('td', { class: 'cell-q' });
    qCell.innerHTML = clip(row.question, 96);
    qCell.title = String(row.question || '');
    tr.append(qCell);

    tr.append(answerCell(row));

    const optCell = el('td', { class: 'cell-opts' });
    optCell.innerHTML = row.options ? clip(row.options, 40) : '<span class="faint">—</span>';
    tr.append(optCell);

    tr.append(el('td', { class: 'cell-type' }, [
      el('span', {
        class: 'tag',
        text: TYPE_LABELS[row.type] || row.type || '未标注',
      }),
    ]));

    tr.append(el('td', { class: 'cell-src' }, [
      el('span', { class: 'tag ' + (row.source || ''), text: row.source || '—' }),
    ]));

    const timeCell = el('td', { class: 'cell-time' });
    timeCell.title = fmtTime(row.created_at);
    timeCell.textContent = fmtRelative(row.created_at);
    tr.append(timeCell);

    tr.append(el('td', { class: 'cell-act' }, [
      el('button', {
        class: 'btn mini ghost', title: '查看详情',
        onclick: () => openDetail(row.id),
      }, [el('span', { html: icon('search') })]),
      el('button', {
        class: 'btn mini', title: '编辑',
        onclick: () => openEdit(row.id),
      }, [el('span', { html: icon('edit') })]),
      el('button', {
        class: 'btn mini', title: '重新问 AI',
        onclick: (event) => reanswer(row.id, event.currentTarget),
      }, [el('span', { html: icon('refresh') })]),
      el('button', {
        class: 'btn mini danger', title: '删除',
        onclick: () => removeOne(row),
      }, [el('span', { html: icon('trash') })]),
    ]));

    return tr;
  }

  /** 答案单元格：双击进入行内编辑 */
  function answerCell(row) {
    const td = el('td', { class: 'cell-a' });
    td.innerHTML = clip(row.answer, 44);
    td.title = String(row.answer || '') + '\n（双击可直接修改）';
    td.addEventListener('dblclick', () => startInlineEdit(td, row));
    return td;
  }

  function startInlineEdit(td, row) {
    if (state.editingId) return;
    state.editingId = row.id;

    const original = String(row.answer || '');
    td.classList.add('inline-edit');
    td.innerHTML = '';

    const input = el('input', { value: original });
    td.append(input);
    input.focus();
    input.select();

    let finished = false;

    const restore = (text) => {
      if (finished) return;
      finished = true;
      state.editingId = null;
      td.classList.remove('inline-edit');
      td.innerHTML = clip(text, 44);
    };

    const save = async () => {
      const value = input.value.trim();
      if (!value || value === original) return restore(original);
      try {
        await api('/api/questions/' + row.id, {
          method: 'PUT',
          body: { answer: value },
        });
        row.answer = value;
        toast('已保存', 'ok');
        restore(value);
      } catch (error) {
        toast('保存失败：' + error.message, 'err');
        restore(original);
      }
    };

    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); save(); }
      if (event.key === 'Escape') { event.preventDefault(); restore(original); }
    });
    input.addEventListener('blur', save);
  }

  /* ---------------- 分页 ---------------- */

  function renderPager() {
    const info = $('page-info');
    if (info) info.textContent = `第 ${state.page} / ${state.pages} 页`;

    const prev = $('page-prev');
    const next = $('page-next');
    if (prev) prev.disabled = state.page <= 1;
    if (next) next.disabled = state.page >= state.pages;

    const numbers = $('page-numbers');
    if (!numbers) return;
    numbers.innerHTML = '';

    // 当前页附近最多展示 7 个页码
    const total = state.pages;
    const current = state.page;
    let start = Math.max(1, current - 3);
    let end = Math.min(total, start + 6);
    start = Math.max(1, end - 6);

    if (start > 1) {
      numbers.append(pageButton(1));
      if (start > 2) numbers.append(el('span', { class: 'faint', text: '…' }));
    }
    for (let n = start; n <= end; n += 1) numbers.append(pageButton(n));
    if (end < total) {
      if (end < total - 1) numbers.append(el('span', { class: 'faint', text: '…' }));
      numbers.append(pageButton(total));
    }
  }

  function pageButton(n) {
    return el('button', {
      class: 'btn page-btn' + (n === state.page ? ' active' : ''),
      text: String(n),
      onclick: () => { state.page = n; load(); },
    });
  }

  function renderBulkBar() {
    const bar = $('bulk-bar');
    if (!bar) return;
    if (!state.selected.size) {
      bar.classList.add('hidden');
      return;
    }
    bar.classList.remove('hidden');
    bar.innerHTML = '';
    bar.append(
      el('span', {}, [
        el('span', { class: 'count', text: String(state.selected.size) }),
        el('span', { text: ' 条已选中' }),
      ]),
      el('span', { class: 'spacer' }),
      el('button', {
        class: 'btn mini', text: '导出选中',
        onclick: exportSelected,
      }),
      el('button', {
        class: 'btn mini danger', text: '删除选中',
        onclick: removeSelected,
      }),
      el('button', {
        class: 'btn mini ghost', text: '取消选择',
        onclick: () => {
          state.selected.clear();
          $$rows().forEach((tr) => {
            tr.classList.remove('selected');
            const cb = tr.querySelector('input[type=checkbox]');
            if (cb) cb.checked = false;
          });
          const all = $('q-check-all');
          if (all) all.checked = false;
          renderBulkBar();
        },
      }),
    );
  }

  function $$rows() {
    return Array.from(document.querySelectorAll('#q-tbody tr[data-id]'));
  }

  /* ---------------- 操作 ---------------- */

  async function removeOne(row) {
    // 删除可撤销：不再弹确认框（高频操作里确认框很烦），先删，
    // toast 上给 6 秒撤销窗口。撤销按内容 upsert 恢复（id 会变，
    // 但题干/答案/选项/题型都回来，匹配键是归一化题干所以查询不受影响）。
    try {
      await api('/api/questions/' + row.id, { method: 'DELETE' });
      // 删掉当前页最后一条时回退一页
      if (state.items.length === 1 && state.page > 1) state.page -= 1;
      await Promise.all([load(), loadFilters()]);
      toast('已删除 1 条', 'ok', {
        label: '撤销',
        fn: async () => {
          try {
            await api('/api/questions', {
              method: 'POST',
              body: {
                question: row.question,
                answer: row.answer,
                options: row.options || '',
                type: row.type || '',
                source: row.source || 'manual',
              },
            });
            toast('已恢复', 'ok');
            await Promise.all([load(), loadFilters()]);
          } catch (error) {
            toast('恢复失败：' + error.message, 'err');
          }
        },
      });
    } catch (error) {
      toast('删除失败：' + error.message, 'err');
    }
  }

  async function removeSelected() {
    const ids = Array.from(state.selected);
    const okToGo = await confirmAction(
      `确认删除选中的 ${ids.length} 条记录？`,
      '此操作不可撤销',
    );
    if (!okToGo) return;
    try {
      const result = await api('/api/questions/batch-delete', {
        method: 'POST', body: { ids },
      });
      toast(`已删除 ${result.deleted} 条`, 'ok');
      await Promise.all([load(), loadFilters()]);
    } catch (error) {
      toast('批量删除失败：' + error.message, 'err');
    }
  }

  async function reanswer(id, button) {
    await withBusy(button, async () => {
      try {
        const result = await api(`/api/questions/${id}/reanswer`, { method: 'POST' });
        toast('AI 新答案：' + String(result.answer).slice(0, 40), 'ok');
        await load();
      } catch (error) {
        toast('重新提问失败：' + error.message, 'err');
      }
    });
  }

  /** 导出当前筛选结果（或仅选中的记录） */
  async function exportSelected() {
    const ids = state.selected;
    const items = state.items.filter((r) => ids.has(r.id));
    const blob = new Blob([JSON.stringify({ success: true, data: items }, null, 2)],
      { type: 'application/json' });
    downloadBlob(blob, `question_bank_selected_${items.length}.json`);
    toast(`已导出 ${items.length} 条`, 'ok');
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = el('a', { href: url, download: filename });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function exportAll(format) {
    const params = new URLSearchParams({
      format,
      keyword: state.keyword,
      source: state.source,
      type: state.type,
    });
    try {
      const response = await fetch('/api/questions/export?' + params, {
        headers: OCS.core.getToken() ? { 'X-Admin-Token': OCS.core.getToken() } : {},
      });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const blob = await response.blob();
      const ext = format === 'csv' ? 'csv' : format === 'xlsx' ? 'xlsx' : 'json';
      downloadBlob(blob, `question_bank.${ext}`);
      toast('已导出 ' + ext.toUpperCase(), 'ok');
    } catch (error) {
      toast('导出失败：' + error.message, 'err');
    }
  }

  /* ---------------- 编辑弹窗 ---------------- */

  let editingId = null;

  function openEdit(id) {
    editingId = id;
    const row = id ? state.items.find((r) => r.id === id) : null;

    $('edit-title').textContent = id ? `编辑记录 #${id}` : '新增题目';
    $('e-question').value = row ? row.question : '';
    $('e-answer').value = row ? row.answer : '';
    $('e-options').value = row ? (row.options || '') : '';
    $('e-type').value = row ? normalizeTypeForSelect(row.type) : '';

    openModal('edit-modal');
  }

  function normalizeTypeForSelect(type) {
    if (!type) return '';
    const map = {
      '单选': '单选', '多选': '多选', '判断': '判断', '填空': '填空',
      single: '单选', multiple: '多选', judgement: '判断', completion: '填空',
    };
    return map[type] || '';
  }

  async function saveEdit() {
    const payload = {
      question: $('e-question').value.trim(),
      answer: $('e-answer').value.trim(),
      options: $('e-options').value.trim(),
      type: $('e-type').value,
    };
    if (!payload.question || !payload.answer) {
      toast('题目和答案不能为空', 'err');
      return;
    }

    const button = $('edit-save');
    await withBusy(button, async () => {
      try {
        if (editingId) {
          await api('/api/questions/' + editingId, { method: 'PUT', body: payload });
        } else {
          await api('/api/questions', {
            method: 'POST',
            body: Object.assign({ source: 'manual' }, payload),
          });
        }
        closeModal('edit-modal');
        toast('已保存', 'ok');
        await Promise.all([load(), loadFilters()]);
      } catch (error) {
        toast('保存失败：' + error.message, 'err');
      }
    });
  }

  /* ---------------- 详情抽屉 ---------------- */

  async function openDetail(id) {
    let row = state.items.find((r) => r.id === id);
    // 列表里没有就单独拉一次（有专门的 GET /<id> 接口，不用翻页找）
    if (!row) {
      try {
        row = await api('/api/questions/' + id);
      } catch (error) {
        toast('读取失败：' + error.message, 'err');
        return;
      }
    }
    state.detailId = id;

    $('drawer-title').textContent = `题目 #${row.id}`;
    const body = $('drawer-body');
    body.innerHTML = '';

    body.append(el('dl', { class: 'kv' }, [
      el('dt', { text: '题目' }),
      el('dd', { class: 'pre', text: row.question }),
      el('dt', { text: '答案' }),
      el('dd', { class: 'pre', text: row.answer }),
      el('dt', { text: '选项' }),
      el('dd', { class: 'pre', text: row.options || '—' }),
      el('dt', { text: '题型' }),
      el('dd', { text: TYPE_LABELS[row.type] || row.type || '未标注' }),
      el('dt', { text: '来源' }),
      el('dd', {}, [el('span', { class: 'tag ' + (row.source || ''), text: row.source || '—' })]),
      el('dt', { text: '创建时间' }),
      el('dd', { class: 'mono', text: fmtTime(row.created_at) }),
      el('dt', { text: '更新时间' }),
      el('dd', { class: 'mono', text: fmtTime(row.updated_at) }),
    ]));

    body.append(el('div', { class: 'row wrap', style: 'margin-top:18px' }, [
      el('button', {
        class: 'btn mini', text: '复制题目',
        onclick: () => copyText(row.question, '题目'),
      }),
      el('button', {
        class: 'btn mini', text: '复制答案',
        onclick: () => copyText(row.answer, '答案'),
      }),
      el('button', {
        class: 'btn mini', text: '复制原始 JSON',
        onclick: () => copyText(JSON.stringify(row, null, 2), 'JSON'),
      }),
    ]));

    // 原始响应预览：方便对照 OCS 实际会收到什么
    const preview = el('pre', { class: 'output' });
    preview.textContent =
      '—— OCS 会收到的响应 ——\n' +
      JSON.stringify({
        success: true,
        code: 1,
        question: null,
        answer: row.answer,
        msg: '来于本地数据库题库',
        source: row.source || 'public',
        data: { code: 1, data: row.answer, msg: '来于本地数据库题库', source: row.source || 'public' },
      }, null, 2);
    body.append(el('h4', { text: 'OCS 响应预览', style: 'margin:20px 0 0' }), preview);

    $('drawer').classList.remove('hidden');
  }

  function closeDetail() {
    state.detailId = null;
    $('drawer').classList.add('hidden');
  }

  function openEditFromDetail() {
    const id = state.detailId;
    closeDetail();
    openEdit(id);
  }

  /* ---------------- 筛选 ---------------- */

  function resetFilters() {
    state.keyword = '';
    state.source = '';
    state.type = '';
    state.page = 1;
    const keyword = $('q-keyword');
    if (keyword) keyword.value = '';
    const source = $('q-source');
    if (source) source.value = '';
    const type = $('q-type');
    if (type) type.value = '';
    load();
  }

  /* ---------------- hash 路由 ---------------- */

  function updateHash() {
    const params = new URLSearchParams();
    if (state.page > 1) params.set('page', state.page);
    if (state.keyword) params.set('q', state.keyword);
    if (state.type) params.set('type', state.type);
    if (state.source) params.set('source', state.source);
    const suffix = params.toString();
    history.replaceState(null, '', '#/questions' + (suffix ? '?' + suffix : ''));
  }

  function applyHash() {
    const hash = location.hash.replace(/^#\/?/, '');
    const [path, query] = hash.split('?');
    if (path !== 'questions') return false;
    const params = new URLSearchParams(query || '');
    state.page = Number(params.get('page')) || 1;
    state.keyword = params.get('q') || '';
    state.type = params.get('type') || '';
    state.source = params.get('source') || '';
    const keyword = $('q-keyword');
    if (keyword) keyword.value = state.keyword;
    return true;
  }

  /* ---------------- 初始化 ---------------- */

  function init() {
    const search = $('q-search');
    const keyword = $('q-keyword');
    if (keyword) {
      keyword.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          state.keyword = keyword.value.trim();
          state.page = 1;
          load();
        }
      });
    }
    if (search) {
      search.addEventListener('click', () => {
        state.keyword = keyword ? keyword.value.trim() : '';
        state.page = 1;
        load();
      });
    }

    ['q-source', 'q-type'].forEach((id) => {
      const node = $(id);
      if (!node) return;
      node.addEventListener('change', () => {
        state.source = $('q-source') ? $('q-source').value : '';
        state.type = $('q-type') ? $('q-type').value : '';
        state.page = 1;
        load();
      });
    });

    const order = $('q-order');
    if (order) {
      order.addEventListener('change', () => {
        state.order = order.value;
        state.page = 1;
        load();
      });
    }

    const size = $('q-page-size');
    if (size) {
      size.addEventListener('change', () => {
        state.pageSize = Number(size.value) || 20;
        state.page = 1;
        load();
      });
    }

    const reset = $('q-reset');
    if (reset) reset.addEventListener('click', resetFilters);

    const prev = $('page-prev');
    if (prev) prev.addEventListener('click', () => {
      if (state.page > 1) { state.page -= 1; load(); }
    });
    const next = $('page-next');
    if (next) next.addEventListener('click', () => {
      if (state.page < state.pages) { state.page += 1; load(); }
    });

    const checkAll = $('q-check-all');
    if (checkAll) {
      checkAll.addEventListener('change', (event) => {
        const checked = event.target.checked;
        state.selected.clear();
        $$rows().forEach((tr) => {
          const cb = tr.querySelector('input[type=checkbox]');
          if (cb) cb.checked = checked;
          tr.classList.toggle('selected', checked);
          if (checked) state.selected.add(Number(tr.dataset.id));
        });
        renderBulkBar();
      });
    }

    const add = $('q-add');
    if (add) add.addEventListener('click', () => openEdit(null));

    ['q-export-json', 'q-export-csv', 'q-export-xlsx'].forEach((id) => {
      const node = $(id);
      if (!node) return;
      const fmt = id.replace('q-export-', '');
      node.addEventListener('click', () => exportAll(fmt === 'json' ? 'json' : fmt));
    });

    const editSave = $('edit-save');
    if (editSave) editSave.addEventListener('click', saveEdit);
    const editCancel = $('edit-cancel');
    if (editCancel) editCancel.addEventListener('click', () => closeModal('edit-modal'));

    const drawerClose = $('drawer-close');
    if (drawerClose) drawerClose.addEventListener('click', closeDetail);
    const drawerEdit = $('drawer-edit');
    if (drawerEdit) drawerEdit.addEventListener('click', openEditFromDetail);

    // 表头排序
    document.querySelectorAll('#q-table thead th.sortable').forEach((th) => {
      th.addEventListener('click', () => {
        const key = th.dataset.key;
        const current = state.order.split(' ')[0];
        const currentDir = state.order.split(' ')[1];
        const nextDir = current === key && currentDir === 'DESC' ? 'ASC' : 'DESC';
        state.order = `${key} ${nextDir}`;
        state.page = 1;
        syncSortIndicator();
        load();
      });
    });
    syncSortIndicator();
  }

  function syncSortIndicator() {
    const [key, dir] = state.order.split(' ');
    document.querySelectorAll('#q-table thead th').forEach((th) => {
      const indicator = th.querySelector('.sort-ind');
      if (!indicator) return;
      const isCurrent = th.dataset.key === key;
      th.classList.toggle('sorted', isCurrent);
      indicator.textContent = isCurrent ? (dir === 'DESC' ? '▼' : '▲') : '↕';
    });
  }

  OCS.questions = {
    init, load, loadFilters, openEdit, openDetail, closeDetail,
    applyHash, state,
    setKeyword(value) {
      state.keyword = value;
      state.page = 1;
      const keyword = $('q-keyword');
      if (keyword) keyword.value = value;
    },
  };
})(window.OCS);
