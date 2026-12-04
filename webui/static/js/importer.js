/* ============================================================
   importer.js — 导入向导：上传 → 预览映射 → 校验 → 提交
   解析结果在客户端往返，服务端不保存会话状态。
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, el, api, icon, escapeHtml, clip, fmtSize, toast, withBusy } = OCS.core;

  const state = {
    file: null,
    step: 1,
    preview: null,     // 服务端返回的完整预览数据
    mapping: {},       // 字段 -> 列下标
    rows: [],          // 当前生效的行数据
    overwrite: true,
    source: 'import',
  };

  const FIELD_LABELS = {
    question: '题目',
    answer: '答案',
    options: '选项',
    type: '题型',
    source: '来源',
  };
  const REQUIRED_FIELDS = ['question', 'answer'];

  const STATUS_LABELS = {
    'ok': ['正常', 'ok'],
    'dup-in-file': ['文件内重复', 'warn'],
    'missing-answer': ['缺少答案', 'err'],
  };

  /* ---------------- 步骤切换 ---------------- */

  function goStep(n) {
    state.step = n;
    $$stepNodes().forEach((node) => {
      const index = Number(node.dataset.step);
      node.classList.toggle('active', index === n);
      node.classList.toggle('done', index < n);
    });
    [1, 2, 3, 4].forEach((i) => {
      const panel = $(`step-panel-${i}`);
      if (panel) panel.classList.toggle('hidden', i !== n);
    });
  }

  function $$stepNodes() {
    return Array.from(document.querySelectorAll('#import-steps .step'));
  }

  /* ---------------- 步骤 1：选择文件 ---------------- */

  function initDropzone() {
    const zone = $('dropzone');
    const input = $('import-file');
    if (!zone || !input) return;

    zone.addEventListener('click', () => input.click());

    ['dragenter', 'dragover'].forEach((evt) => {
      zone.addEventListener(evt, (event) => {
        event.preventDefault();
        zone.classList.add('hover');
      });
    });
    ['dragleave', 'drop'].forEach((evt) => {
      zone.addEventListener(evt, (event) => {
        event.preventDefault();
        if (evt === 'dragleave' && zone.contains(event.relatedTarget)) return;
        zone.classList.remove('hover');
      });
    });
    zone.addEventListener('drop', (event) => {
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files.length) handleFile(files[0]);
    });

    input.addEventListener('change', () => {
      if (input.files && input.files.length) handleFile(input.files[0]);
    });
  }

  function handleFile(file) {
    const name = (file.name || '').toLowerCase();
    if (name.endsWith('.xls') && !name.endsWith('.xlsx')) {
      toast('不支持旧版 .xls，请在 Excel 里另存为 .xlsx 或 .csv', 'err');
      return;
    }
    state.file = file;
    const info = $('file-info');
    if (info) {
      info.classList.remove('hidden');
      info.innerHTML = '';
      info.append(
        el('span', { class: 'name' }, [
          el('span', { html: icon('file') }),
          document.createTextNode(file.name),
        ]),
        el('span', { class: 'faint', text: fmtSize(file.size) }),
        el('button', {
          class: 'btn mini ghost', text: '重新选择',
          onclick: () => { $('import-file').value = ''; preview(); },
        }),
      );
    }
    preview();
  }

  /* ---------------- 步骤 2：预览与映射 ---------------- */

  async function preview(overrides) {
    if (!state.file) {
      toast('请先选择文件', 'err');
      return;
    }

    const form = new FormData();
    form.append('file', state.file);

    const opts = overrides || {};
    if (opts.mapping) form.append('mapping', JSON.stringify(opts.mapping));
    if (opts.sheet) form.append('sheet', opts.sheet);
    if (opts.encoding) form.append('encoding', opts.encoding);
    if (opts.delimiter) form.append('delimiter', opts.delimiter);

    const loading = $('import-loading');
    if (loading) loading.classList.remove('hidden');

    try {
      const data = await api('/api/questions/import/preview', {
        method: 'POST', body: form,
      });
      state.preview = data;
      state.mapping = data.mapping || {};
      state.rows = data.rows || [];
      renderPreview();
      goStep(2);
    } catch (error) {
      toast('解析失败：' + error.message, 'err');
      const info = $('file-info');
      if (info) info.classList.add('hidden');
    } finally {
      if (loading) loading.classList.add('hidden');
    }
  }

  function renderPreview() {
    const data = state.preview;
    if (!data) return;

    // ---- 文件信息 ----
    const meta = $('import-meta');
    meta.innerHTML = '';
    const items = [
      ['文件', data.file],
      ['大小', fmtSize(data.size)],
      ['编码', data.encoding || '（Excel 内部）'],
      ['分隔符', data.delimiter ? (data.delimiter === '\t' ? '\\t' : data.delimiter) : '—'],
      ['表头', data.has_header ? '已识别' : '未识别（按位置推断）'],
      ['数据行', `${data.rows.length} 行` + (data.truncated ? `（仅预览前 ${data.max_preview_rows} 行）` : '')],
    ];
    if (data.sheets && data.sheets.length > 1) {
      items.push(['工作表', `${data.sheet}（共 ${data.sheets.length} 个）`]);
    }
    meta.innerHTML = items.map(([k, v]) =>
      `<div class="field"><span>${escapeHtml(k)}</span><div class="mono">${escapeHtml(v)}</div></div>`
    ).join('');

    if (!data.encoding_credible) {
      const warn = $('import-encoding-warn');
      if (warn) {
        warn.classList.remove('hidden');
        warn.innerHTML = '';
        warn.append(el('div', { class: 'notice warn' }, [
          el('span', { html: icon('warn') }),
          el('div', {}, [
            el('strong', { text: '编码可能识别不准。' }),
            document.createTextNode('如果下面的预览出现乱码，请手动指定编码后重新解析：'),
            renderEncodingPicker(),
          ]),
        ]));
      }
    } else {
      const warn = $('import-encoding-warn');
      if (warn) warn.classList.add('hidden');
    }

    // ---- 多工作表选择 ----
    const sheetPicker = $('import-sheet-picker');
    if (sheetPicker) {
      if (data.sheets && data.sheets.length > 1) {
        sheetPicker.classList.remove('hidden');
        sheetPicker.innerHTML = '';
        const select = el('select', { class: 'input', style: 'max-width:280px' });
        data.sheets.forEach((name) => {
          select.append(el('option', {
            value: name, text: name, selected: name === data.sheet,
          }));
        });
        select.addEventListener('change', () => preview({ sheet: select.value }));
        sheetPicker.append(
          el('span', { class: 'muted', text: '工作表：' }),
          select,
        );
      } else {
        sheetPicker.classList.add('hidden');
      }
    }

    renderMapping();
    renderStats();
    renderRowPreview();
  }

  function renderEncodingPicker() {
    const wrap = el('div', { class: 'row', style: 'margin-top:8px' });
    const select = el('select', { class: 'input', style: 'max-width:200px' });
    ['utf-8', 'gb18030', 'big5', 'utf-16'].forEach((enc) => {
      select.append(el('option', {
        value: enc, text: enc, selected: enc === state.preview.encoding,
      }));
    });
    select.addEventListener('change', () => preview({ encoding: select.value }));
    wrap.append(select);
    return wrap;
  }

  function renderMapping() {
    const grid = $('import-mapping');
    grid.innerHTML = '';

    const columnCount = state.preview.column_count || 0;
    const headers = state.preview.headers || [];
    const firstRow = (state.preview.rows || [])[0] || {};

    Object.keys(FIELD_LABELS).forEach((field) => {
      const item = el('div', { class: 'map-item' });
      const label = el('div', { class: 'field-name' }, [
        document.createTextNode(FIELD_LABELS[field]),
        REQUIRED_FIELDS.includes(field) ? el('span', { class: 'req', text: '*' }) : null,
      ]);
      item.append(label);

      const select = el('select', { class: 'input' });
      select.append(el('option', { value: '', text: '— 不导入 —' }));
      for (let i = 0; i < columnCount; i += 1) {
        const headerText = headers[i] ? headers[i] : `第 ${i + 1} 列`;
        select.append(el('option', {
          value: String(i),
          text: `${headerText}`,
          selected: state.mapping[field] === i,
        }));
      }
      select.addEventListener('change', () => {
        const next = Object.assign({}, state.mapping);
        if (select.value === '') delete next[field];
        else next[field] = Number(select.value);
        state.mapping = next;
        // 映射变了要重新解析（题型推断依赖映射后的列）
        preview({ mapping: next });
      });
      item.append(select);

      // 样例值
      const index = state.mapping[field];
      if (index !== undefined && index !== null) {
        const raw = field === 'question' ? firstRow.question
          : field === 'answer' ? firstRow.answer
            : field === 'options' ? firstRow.options
              : field === 'type' ? firstRow.type : firstRow.source;
        item.append(el('div', {
          class: 'sample',
          text: raw ? `例：${String(raw).slice(0, 34)}` : '例：（空）',
          title: raw ? String(raw) : '',
        }));
      } else {
        item.append(el('div', { class: 'sample', text: '未映射' }));
      }

      grid.append(item);
    });

    // 缺少必填字段时给明确提示
    const missing = REQUIRED_FIELDS.filter((f) => state.mapping[f] === undefined);
    const warn = $('import-mapping-warn');
    if (warn) {
      if (missing.length) {
        warn.classList.remove('hidden');
        warn.textContent = `请为「${missing.map((f) => FIELD_LABELS[f]).join('、')}」指定对应的列，否则无法导入。`;
      } else {
        warn.classList.add('hidden');
      }
    }

    const next = $('to-step3');
    if (next) next.disabled = missing.length > 0;
  }

  function renderStats() {
    const stats = (state.preview && state.preview.stats) || {};
    const wrap = $('import-stats');
    if (!wrap) return;
    wrap.innerHTML = '';
    const defs = [
      ['ok', '正常', stats['ok'] || 0],
      ['warn', '文件内重复', stats['dup-in-file'] || 0],
      ['err', '缺少答案', stats['missing-answer'] || 0],
    ];
    defs.forEach(([tone, label, count]) => {
      wrap.append(el('div', { class: 'stat-pill ' + tone }, [
        el('span', { class: 'n', text: String(count) }),
        el('span', { text: label }),
      ]));
    });
  }

  function renderRowPreview() {
    const tbody = $('import-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    const rows = state.rows || [];
    if (!rows.length) {
      tbody.append(el('tr', {}, [
        el('td', { colspan: '6' }, [
          el('div', { class: 'empty-state', style: 'padding:28px' }, [
            el('div', { class: 'hint', text: '没有解析到有效数据行' }),
          ]),
        ]),
      ]));
      return;
    }

    rows.slice(0, 200).forEach((row) => {
      const tr = el('tr');
      if (row._status === 'missing-answer') tr.classList.add('row-err');
      else if (row._status === 'dup-in-file') tr.classList.add('row-warn');

      tr.append(
        el('td', { class: 'cell-line', text: String(row.line) }),
        el('td', { class: 'cell-q' }, [textCell(row.question, 90)]),
        el('td', { class: 'cell-a' }, [textCell(row.answer || '（空）', 34)]),
        el('td', { class: 'cell-opts' }, [textCell(row.options || '—', 34)]),
        el('td', { class: 'cell-type' }, [
          el('span', { class: 'tag', text: row.type || '未标注' }),
        ]),
        el('td', { class: 'cell-type' }, [
          el('span', {
            class: 'tag ' + ((STATUS_LABELS[row._status] || ['', ''])[1] || ''),
            text: (STATUS_LABELS[row._status] || [row._status, ''])[0],
          }),
        ]),
      );
      tbody.append(tr);
    });

    if (rows.length > 200) {
      tbody.append(el('tr', {}, [
        el('td', { colspan: '6', class: 'center faint', text: `仅显示前 200 行，共 ${rows.length} 行` }),
      ]));
    }
  }

  function textCell(value, max) {
    const span = el('span');
    span.innerHTML = clip(value, max);
    span.title = String(value || '');
    return span;
  }

  /* ---------------- 步骤 3：确认 ---------------- */

  function renderConfirm() {
    const wrap = $('import-confirm');
    if (!wrap) return;
    const valid = state.rows.filter((r) => r._status !== 'missing-answer');
    const skipped = state.rows.length - valid.length;

    wrap.innerHTML = '';
    wrap.append(el('dl', { class: 'kv' }, [
      el('dt', { text: '文件' }), el('dd', { text: state.preview.file }),
      el('dt', { text: '将导入' }), el('dd', { class: 'text-ok', text: `${valid.length} 条` }),
      el('dt', { text: '将跳过' }), el('dd', { text: `${skipped} 条（缺少答案）` }),
      el('dt', { text: '写入方式' }), el('dd', {
        text: state.overwrite ? '已存在的题目会被覆盖更新' : '已存在的题目会被跳过',
      }),
    ]));

    if (skipped > 0) {
      wrap.append(el('div', { class: 'notice warn', style: 'margin-top:14px' }, [
        el('span', { html: icon('warn') }),
        el('div', {
          text: `有 ${skipped} 条记录缺少答案，导入时会被跳过。可以在第 2 步检查原始数据，`
            + '或调整「答案」列映射。',
        }),
      ]));
    }
  }

  /* ---------------- 步骤 4：提交 ---------------- */

  async function commit() {
    const valid = state.rows
      .filter((r) => r._status !== 'missing-answer')
      .map((row) => {
        const out = {};
        Object.keys(row).forEach((key) => {
          if (!key.startsWith('_')) out[key] = row[key];
        });
        return out;
      });

    if (!valid.length) {
      toast('没有可导入的数据', 'err');
      return;
    }

    const button = $('commit-btn');
    await withBusy(button, async () => {
      try {
        const result = await api('/api/questions/import/commit', {
          method: 'POST',
          body: { items: valid, source: state.source, overwrite: state.overwrite },
        });
        // 大批量导入走后台任务：轮询进度直到完成，再渲染结果
        let final = result;
        if (result && result.async && result.job_id) {
          final = await pollJob(result.job_id, result.total);
        }
        renderResult(final);
        goStep(4);
        // 刷新题库与筛选项
        if (OCS.questions) {
          OCS.questions.load();
          OCS.questions.loadFilters();
        }
        if (OCS.dashboard) OCS.dashboard.load();
      } catch (error) {
        toast('导入失败：' + error.message, 'err');
      }
    });
  }

  /* 轮询后台导入任务，进度实时刷在按钮上 */
  async function pollJob(jobId, total) {
    const button = $('commit-btn');
    for (;;) {
      const job = await api('/api/questions/jobs/' + jobId);
      if (job.status === 'done') return job.result;
      if (job.status === 'error') {
        throw new Error(job.error || '后台导入失败');
      }
      if (button && job.total) {
        const pct = Math.min(100, Math.round((job.done / job.total) * 100));
        button.textContent = `导入中 ${pct}%（${job.done}/${job.total}）`;
      }
      await new Promise((resolve) => setTimeout(resolve, 400));
    }
  }

  function renderResult(result) {
    const wrap = $('import-result');
    wrap.innerHTML = '';
    const hasErrors = (result.errors || []).length > 0;

    const iconName = result.added + result.updated > 0 ? 'check' : 'warn';
    const tone = result.added + result.updated > 0 ? 'ok' : 'err';

    wrap.append(el('div', { class: 'result-card' }, [
      el('div', { class: 'icon ' + tone, html: icon(iconName) }),
      el('div', {
        class: 'title',
        text: result.added + result.updated > 0 ? '导入完成' : '没有数据被写入',
      }),
      el('div', {
        class: 'detail',
        text: `共处理 ${result.added + result.updated + result.skipped} 条记录`,
      }),
    ]));

    wrap.append(el('div', { class: 'result-nums' }, [
      el('div', { class: 'item' }, [
        el('div', { class: 'n text-ok', text: String(result.added) }),
        el('div', { class: 'l', text: '新增' }),
      ]),
      el('div', { class: 'item' }, [
        el('div', { class: 'n text-accent', text: String(result.updated) }),
        el('div', { class: 'l', text: '更新' }),
      ]),
      el('div', { class: 'item' }, [
        el('div', { class: 'n', text: String(result.skipped) }),
        el('div', { class: 'l', text: '跳过' }),
      ]),
    ]));

    if (hasErrors) {
      const details = el('details', { class: 'advanced' });
      details.append(el('summary', { text: `查看跳过的 ${result.errors.length} 条明细` }));
      const body = el('div', { class: 'body' });
      const list = el('div', { style: 'display:flex;flex-direction:column;gap:6px;max-height:260px;overflow:auto' });
      result.errors.slice(0, 100).forEach((err) => {
        list.append(el('div', { class: 'row', style: 'font-size:12px;align-items:flex-start' }, [
          err.line ? el('span', { class: 'faint mono', text: 'L' + err.line }) : null,
          el('span', { class: 'grow truncate', text: err.question || '（空）' }),
          el('span', { class: 'tag err', text: err.reason }),
        ]));
      });
      body.append(list);
      details.append(body);
      wrap.append(details);
    }

    const again = $('import-again');
    if (again) again.classList.remove('hidden');
  }

  /* ---------------- 初始化 ---------------- */

  function init() {
    initDropzone();

    const toStep3 = $('to-step3');
    if (toStep3) toStep3.addEventListener('click', () => { renderConfirm(); goStep(3); });

    const backTo1 = $('back-to-step1');
    if (backTo1) backTo1.addEventListener('click', () => goStep(1));
    const backTo2 = $('back-to-step2');
    if (backTo2) backTo2.addEventListener('click', () => goStep(2));

    const commitBtn = $('commit-btn');
    if (commitBtn) commitBtn.addEventListener('click', commit);

    const overwrite = $('import-overwrite');
    if (overwrite) {
      overwrite.addEventListener('change', () => { state.overwrite = overwrite.checked; });
    }
    const sourceInput = $('import-source');
    if (sourceInput) {
      sourceInput.addEventListener('input', () => { state.source = sourceInput.value.trim() || 'import'; });
    }

    const again = $('import-again');
    if (again) {
      again.addEventListener('click', () => {
        state.file = null;
        state.preview = null;
        state.rows = [];
        const input = $('import-file');
        if (input) input.value = '';
        const info = $('file-info');
        if (info) info.classList.add('hidden');
        again.classList.add('hidden');
        goStep(1);
      });
    }

    goStep(1);
  }

  OCS.importer = { init, goStep, state };
})(window.OCS);
