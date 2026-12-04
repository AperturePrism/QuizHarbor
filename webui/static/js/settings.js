/* ============================================================
   settings.js — 配置页：AI 接口、服务与安全、题库维护
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, el, api, icon, toast, withBusy, confirmAction } = OCS.core;

  const TEXT_FIELDS = [
    'base_url', 'model', 'temperature', 'max_tokens', 'timeout', 'max_retries',
    'host', 'port', 'import_separator', 'import_max_bytes', 'rate_limit',
    'ocs_bank_name', 'ocs_homepage', 'ocs_public_url',
  ];
  const SECRET_FIELDS = ['api_key', 'admin_token'];
  const BOOL_FIELDS = [
    'native_params', 'webui_enabled', 'cache_ai_answer', 'ocs_protect_query',
  ];

  async function load() {
    let cfg;
    try {
      cfg = await api('/api/config');
    } catch (error) {
      toast('读取配置失败：' + error.message, 'err');
      return;
    }

    TEXT_FIELDS.forEach((field) => {
      const node = $(`s-${field}`);
      if (node) node.value = cfg[field] === undefined || cfg[field] === null ? '' : cfg[field];
    });
    SECRET_FIELDS.forEach((field) => {
      const node = $(`s-${field}`);
      if (node) node.value = cfg[field] || '';
    });
    BOOL_FIELDS.forEach((field) => {
      const node = $(`s-${field}`);
      if (node) node.checked = Boolean(cfg[field]);
    });

    const apiHint = $('s-api_key-hint');
    if (apiHint) {
      apiHint.textContent = cfg.api_key_set
        ? `已配置（${cfg.api_key}）。留空或不改动即保持原值。`
        : '尚未配置，AI 兜底查询不可用。';
    }
    const tokenHint = $('s-admin_token-hint');
    if (tokenHint) {
      tokenHint.textContent = cfg.admin_token_set
        ? `已启用鉴权（${cfg.admin_token}）。留空即保持原值。`
        : '未启用，管理接口任何人都能访问。';
    }

    const endpoint = $('s-endpoint');
    if (endpoint) endpoint.textContent = cfg.endpoint || '—';

    const tokenState = $('s-token-state');
    if (tokenState) {
      tokenState.innerHTML = cfg.admin_token_set
        ? '<span class="tag ok">已启用鉴权</span>'
        : '<span class="tag err">未启用鉴权</span>';
    }
    const protectNote = $('s-protect-note');
    if (protectNote) {
      protectNote.textContent = cfg.ocs_protect_query
        ? '当前 /api/query 也需要 token，OCS 配置里会带上请求头。'
        : '当前 /api/query 开放访问，任何能访问到本服务的设备都可查询。';
    }

    // 题库维护区
    await loadMaintenance();
    // 外部题库兜底面板
    if (OCS.upstream) OCS.upstream.load();
    // 备份面板
    loadBackups();
  }

  /* ---------------- 备份与恢复 ---------------- */

  async function loadBackups() {
    const wrap = $('backup-list');
    if (!wrap) return;
    try {
      const data = await api('/api/backups');
      renderBackupList(data.backups || []);
    } catch (error) {
      wrap.innerHTML = '';
      wrap.append(el('div', { class: 'empty-state', style: 'padding:18px' }, [
        el('div', { class: 'hint', text: '备份列表加载失败：' + error.message }),
      ]));
    }
  }

  function renderBackupList(items) {
    const wrap = $('backup-list');
    wrap.innerHTML = '';
    if (!items.length) {
      wrap.append(el('div', { class: 'empty-state', style: 'padding:18px' }, [
        el('div', { class: 'hint', text: '还没有备份。点右上角「立即备份」创建第一份。' }),
      ]));
      return;
    }
    items.forEach((item) => {
      wrap.append(el('div', { class: 'backup-item' }, [
        el('div', { class: 'b-info' }, [
          el('div', { class: 'b-name mono', text: item.name }),
          el('div', { class: 'b-meta', text:
            `${fmtSize(item.size)} · ${fmtDateTime(item.created_at)}` }),
        ]),
        el('div', { class: 'b-actions' }, [
          el('button', {
            class: 'btn mini ghost', text: '下载',
            onclick: () => downloadBackup(item.name),
          }),
          el('button', {
            class: 'btn mini danger', text: '恢复',
            onclick: () => restoreBackup(item),
          }),
        ]),
      ]));
    });
  }

  function fmtSize(bytes) {
    if (!bytes && bytes !== 0) return '—';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / 1024 / 1024).toFixed(2) + ' MB';
  }

  function fmtDateTime(iso) {
    if (!iso) return '';
    return iso.replace('T', ' ');
  }

  function downloadBackup(name) {
    // 带 token 的下载链接（fetch blob 也行，直接 a[download] 最简单）
    const a = document.createElement('a');
    a.href = `/api/backups/${encodeURIComponent(name)}?token=${encodeURIComponent(OCS.core.getToken())}`;
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
  }

  async function restoreBackup(item) {
    const okToGo = await confirmAction(
      `确认用这份备份覆盖当前题库？`,
      `${item.name}（${fmtSize(item.size)}）。当前数据会先自动备份一份，恢复需重启服务生效。`,
    );
    if (!okToGo) return;
    try {
      await api(`/api/backups/${encodeURIComponent(item.name)}/restore`, { method: 'POST' });
      toast('已恢复，重启服务后生效', 'ok');
      loadBackups();
    } catch (error) {
      toast('恢复失败：' + error.message, 'err');
    }
  }

  async function createBackup() {
    const button = $('backup-create');
    await withBusy(button, async () => {
      try {
        await api('/api/backups', { method: 'POST' });
        toast('备份完成', 'ok');
        loadBackups();
      } catch (error) {
        toast('备份失败：' + error.message, 'err');
      }
    });
  }

  async function loadMaintenance() {
    try {
      const data = await api('/api/questions/normalize-types', {
        method: 'POST', body: { dry_run: true },
      });
      const wrap = $('s-normalize');
      if (!wrap) return;
      wrap.innerHTML = '';
      const pending = data.pending || {};
      const total = Object.values(pending).reduce((a, b) => a + b, 0);

      if (!total) {
        wrap.append(el('div', { class: 'notice ok' }, [
          el('span', { html: icon('check') }),
          el('div', { text: '没有需要转换的题型，全部都是 OCS 词汇或原本就是中文规范写法。' }),
        ]));
        return;
      }

      const detail = Object.entries(pending)
        .map(([k, v]) => `${k} → ${({ '单选': 'single', '多选': 'multiple', '判断': 'judgement', '填空': 'completion' })[k] || '?'}（${v} 条）`)
        .join('，');

      wrap.append(el('div', { class: 'notice warn' }, [
        el('span', { html: icon('warn') }),
        el('div', { class: 'grow' }, [
          el('strong', { text: `检测到 ${total} 条记录的题型用的是中文写法。` }),
          el('div', { class: 'faint', style: 'margin-top:4px', text: detail }),
          el('div', {
            class: 'faint',
            style: 'margin-top:6px',
            text: '不影响使用（存储层本来就存中文）；只有你希望库里统一成 OCS 词汇时才需要转换。',
          }),
        ]),
      ]));

      wrap.append(el('div', { class: 'row', style: 'margin-top:12px' }, [
        el('button', {
          class: 'btn', text: '转换为 OCS 词汇',
          onclick: async (event) => {
            const yes = await confirmAction(
              `确认把 ${total} 条记录的题型转成 OCS 词汇？`,
              '存储层改为 single / multiple / judgement / completion。此操作会更新 updated_at。',
            );
            if (!yes) return;
            await withBusy(event.currentTarget, async () => {
              try {
                const result = await api('/api/questions/normalize-types', {
                  method: 'POST', body: { dry_run: false },
                });
                const changed = Object.values(result.changed || {}).reduce((a, b) => a + b, 0);
                toast(`已转换 ${changed} 条`, 'ok');
                await loadMaintenance();
                if (OCS.questions) OCS.questions.loadFilters();
              } catch (error) {
                toast('转换失败：' + error.message, 'err');
              }
            });
          },
        }),
      ]));
    } catch (error) {
      console.warn('读取题型状态失败', error);
    }
  }

  async function save() {
    const patch = {};

    TEXT_FIELDS.forEach((field) => {
      const node = $(`s-${field}`);
      if (!node) return;
      const value = node.value.trim();
      if (value === '') return;
      if (['temperature', 'max_tokens', 'timeout', 'max_retries', 'port', 'import_max_bytes'].includes(field)) {
        const num = Number(value);
        if (!isNaN(num)) patch[field] = num;
      } else {
        patch[field] = value;
      }
    });

    SECRET_FIELDS.forEach((field) => {
      const node = $(`s-${field}`);
      if (!node) return;
      const value = node.value.trim();
      // 打码值或空值表示不修改
      if (!value || value.includes('********')) return;
      patch[field] = value;
    });

    BOOL_FIELDS.forEach((field) => {
      const node = $(`s-${field}`);
      if (node) patch[field] = node.checked;
    });

    const button = $('s-save');
    await withBusy(button, async () => {
      try {
        await api('/api/config', { method: 'POST', body: patch });
        toast('配置已保存并生效', 'ok');
        await load();
      } catch (error) {
        toast('保存失败：' + error.message, 'err');
      }
    });
  }

  /* ---------------- 上游诊断 ---------------- */

  async function testUpstream() {
    const out = $('s-test-output');
    out.style.display = '';
    out.className = 'output';
    out.textContent = '测试中…';
    const button = $('s-test-btn');
    await withBusy(button, async () => {
      try {
        const data = await api('/api/config/test', {
          method: 'POST', body: { title: '1+1等于几', type: '填空' },
        });
        out.className = 'output ok';
        out.textContent = JSON.stringify(data, null, 2);
        toast('上游可用，耗时 ' + data.elapsed + 's', 'ok');
      } catch (error) {
        out.className = 'output err';
        out.textContent = JSON.stringify(
          error.payload || { success: false, error: error.message }, null, 2);
        toast('上游不可用，详情见下方', 'err');
      }
    });
  }

  /* ---------------- 危险操作 ---------------- */

  async function clearAll() {
    const first = await confirmAction(
      '确认清空整个题库？',
      '所有记录将被永久删除，此操作不可撤销。建议先导出备份。',
    );
    if (!first) return;

    const second = await confirmAction(
      '再次确认：真的要清空吗？',
      '这是最后一步确认，点击「确认」后立即删除全部数据。',
    );
    if (!second) return;

    try {
      const result = await api('/api/questions/clear', {
        method: 'POST', body: { confirm: 'DELETE_ALL' },
      });
      toast(`已清空 ${result.deleted} 条记录`, 'ok');
      if (OCS.questions) { OCS.questions.load(); OCS.questions.loadFilters(); }
      if (OCS.dashboard) OCS.dashboard.load();
      await loadMaintenance();
    } catch (error) {
      toast('清空失败：' + error.message, 'err');
    }
  }

  function init() {
    const saveBtn = $('s-save');
    if (saveBtn) saveBtn.addEventListener('click', save);

    const testBtn = $('s-test-btn');
    if (testBtn) testBtn.addEventListener('click', testUpstream);

    const clearBtn = $('s-clear');
    if (clearBtn) clearBtn.addEventListener('click', clearAll);

    const normalizeRefresh = $('s-normalize-refresh');
    if (normalizeRefresh) normalizeRefresh.addEventListener('click', loadMaintenance);

    const backupBtn = $('backup-create');
    if (backupBtn) backupBtn.addEventListener('click', createBackup);
  }

  OCS.settings = { init, load, testUpstream };
})(window.OCS);
