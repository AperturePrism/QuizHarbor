/* ============================================================
   dedupe.js — 查重与相似匹配
   用于导入/拉题后核对重复，以及判断某题是否已在库中。
   注意：相似匹配只作提示，不参与自动作答。
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, el, api, icon, clip, toast, withBusy, confirmAction } = OCS.core;

  async function lookup() {
    const question = $('dedupe-q').value.trim();
    if (!question) { toast('请输入题干', 'err'); return; }

    const out = $('dedupe-result');
    out.innerHTML = '<div class="row"><span class="spinner"></span><span class="muted">查找中…</span></div>';

    let data;
    try {
      data = await api('/api/questions/lookup?'
        + new URLSearchParams({ question, limit: 8, threshold: 0.6 }));
    } catch (error) {
      out.innerHTML = '';
      out.append(el('div', { class: 'notice danger' }, [el('span', { html: icon('warn') }),
        el('div', { text: '查找失败：' + error.message })]));
      return;
    }

    out.innerHTML = '';

    // 归一化结果：让用户看到「系统认为它等价于什么」
    out.append(el('div', { class: 'notice info', style: 'margin-bottom:12px' }, [
      el('span', { html: icon('info') }),
      el('div', {}, [
        el('div', { text: '归一化后用于匹配的键：' }),
        el('code', { text: data.normalized || '（空）' }),
        el('div', { class: 'faint', style: 'margin-top:6px',
          text: '题目前缀、题号、末尾标点、全半角差异都会被忽略，所以同一道题的不同写法能匹配上。' }),
      ]),
    ]));

    if (data.exact) {
      out.append(el('div', { class: 'notice ok', style: 'margin-bottom:12px' }, [
        el('span', { html: icon('check') }),
        el('div', {}, [
          el('strong', { text: '库里已有这道题' }),
          el('div', { style: 'margin-top:6px' }, [
            el('span', { class: 'tag ' + (data.exact.source || ''), text: data.exact.source || '—' }),
            el('span', { class: 'mono', style: 'margin-left:8px', text: '答案：' + String(data.exact.answer) }),
          ]),
          el('div', { class: 'faint', style: 'margin-top:6px',
            text: `原始题干：${data.exact.question}` }),
        ]),
      ]));
    } else {
      out.append(el('div', { class: 'notice warn', style: 'margin-bottom:12px' }, [
        el('span', { html: icon('warn') }),
        el('div', { text: '库里没有精确等价的题目。如果下面有高相似度的结果，请人工确认是不是同一道题。' }),
      ]));
    }

    if (data.similar.length) {
      const wrap = el('div');
      wrap.append(el('h4', { text: '相似题目（仅供参考，不要直接采信）',
        style: 'margin:0 0 10px' }));
      const table = el('div', { class: 'table-wrap', style: 'max-height:320px' });
      const inner = el('table');
      inner.innerHTML = '<thead><tr><th>相似度</th><th>题目</th><th>答案</th>'
        + '<th>来源</th><th>操作</th></tr></thead>';
      const tbody = el('tbody');

      data.similar.forEach((row) => {
        const score = row._similarity;
        const tone = score >= 0.9 ? 'ok' : score >= 0.75 ? 'warn' : '';
        const tr = el('tr');
        tr.append(
          el('td', {}, [el('span', { class: 'tag ' + tone, text: score.toFixed(2) })]),
          el('td', { class: 'cell-q' }, [textCell(row.question, 70)]),
          el('td', { class: 'cell-a' }, [textCell(row.answer, 40)]),
          el('td', { class: 'cell-src' }, [
            el('span', { class: 'tag ' + (row.source || ''), text: row.source || '—' }),
          ]),
          el('td', { class: 'cell-act' }, [
            el('button', {
              class: 'btn mini', text: '查看',
              onclick: () => OCS.questions.openDetail(row.id),
            }),
          ]),
        );
        tbody.append(tr);
      });

      inner.append(tbody);
      table.append(inner);
      wrap.append(table);
      out.append(wrap);
    }
  }

  function textCell(value, max) {
    const span = el('span');
    span.innerHTML = clip(value, max);
    span.title = String(value || '');
    return span;
  }

  async function scan() {
    const out = $('dedupe-result');
    out.innerHTML = '<div class="row"><span class="spinner"></span><span class="muted">扫描全库…</span></div>';

    let data;
    try {
      data = await api('/api/questions/dedupe', { method: 'POST', body: { dry_run: true } });
    } catch (error) {
      out.innerHTML = '';
      out.append(el('div', { class: 'notice danger' }, [
        el('span', { html: icon('warn') }),
        el('div', { text: '扫描失败：' + error.message }),
      ]));
      return;
    }

    out.innerHTML = '';

    if (!data.group_count) {
      out.append(el('div', { class: 'notice ok' }, [
        el('span', { html: icon('check') }),
        el('div', { text: '没有发现重复题目。' }),
      ]));
      return;
    }

    out.append(el('div', { class: 'notice warn', style: 'margin-bottom:14px' }, [
      el('span', { html: icon('warn') }),
      el('div', {}, [
        el('strong', { text: `发现 ${data.group_count} 组重复，共 ${data.redundant_rows} 条冗余记录。` }),
        el('div', { class: 'faint', style: 'margin-top:4px',
          text: '这些记录的题干只是写法不同，实际是同一道题。可以合并，每组只保留一条。' }),
      ]),
    ]));

    const actions = el('div', { class: 'row wrap', style: 'margin-bottom:14px' }, [
      el('button', {
        class: 'btn', text: '合并（保留最新答案）',
        onclick: (e) => merge(e.currentTarget, 'newest', data.redundant_rows),
      }),
      el('button', {
        class: 'btn', text: '合并（保留最早答案）',
        onclick: (e) => merge(e.currentTarget, 'oldest', data.redundant_rows),
      }),
    ]);
    out.append(actions);

    data.groups.slice(0, 30).forEach((group) => {
      const box = el('div', { class: 'panel', style: 'margin-bottom:10px;padding:12px 14px' });
      box.append(el('div', { class: 'row', style: 'margin-bottom:8px' }, [
        el('span', { class: 'tag warn', text: group.count + ' 条重复' }),
        el('code', { text: group.normalized }),
      ]));
      group.items.forEach((item) => {
        box.append(el('div', { class: 'row', style: 'font-size:12.5px;padding:3px 0' }, [
          el('span', { class: 'faint mono', text: '#' + item.id }),
          el('span', { class: 'grow truncate', text: item.question, title: item.question }),
          el('span', { class: 'text-ok mono', text: String(item.answer).slice(0, 24) }),
        ]));
      });
      out.append(box);
    });

    if (data.groups.length > 30) {
      out.append(el('div', { class: 'faint center', text: `仅显示前 30 组，共 ${data.group_count} 组` }));
    }
  }

  async function merge(button, keep, count) {
    const label = keep === 'newest' ? '最新' : '最早';
    const okToGo = await confirmAction(
      `确认合并这 ${count} 条冗余记录？`,
      `每组只保留答案${label}的一条，其余删除。此操作不可撤销，建议先导出备份。`,
    );
    if (!okToGo) return;

    await withBusy(button, async () => {
      try {
        const data = await api('/api/questions/dedupe', {
          method: 'POST', body: { keep, dry_run: false },
        });
        toast(`已合并，删除 ${data.deleted || 0} 条`, 'ok');
        if (OCS.questions) { OCS.questions.load(); OCS.questions.loadFilters(); }
        if (OCS.dashboard) OCS.dashboard.load();
        scan();
      } catch (error) {
        toast('合并失败：' + error.message, 'err');
      }
    });
  }

  function init() {
    const check = $('dedupe-check');
    if (check) check.addEventListener('click', lookup);

    const input = $('dedupe-q');
    if (input) {
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') lookup();
      });
    }

    const scanBtn = $('dedupe-scan');
    if (scanBtn) scanBtn.addEventListener('click', scan);
  }

  OCS.dedupe = { init, lookup, scan };
})(window.OCS);
