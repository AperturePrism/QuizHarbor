/* ============================================================
   playground.js — 测试台：完整链路查询、仅测 AI、上游诊断
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, api, toast, withBusy, escapeHtml } = OCS.core;

  async function runFullQuery() {
    const title = $('t-title').value.trim();
    if (!title) { toast('请输入题目', 'err'); return; }

    const params = new URLSearchParams({
      title,
      options: $('t-options').value.trim(),
      type: $('t-type').value,
      verbose: '1',
    });

    const out = $('t-output');
    out.className = 'output';
    out.textContent = '请求中…';

    const started = Date.now();
    try {
      const response = await fetch('/api/query?' + params);
      const body = await response.json();
      const elapsed = Date.now() - started;
      const hit = body.code === 1;

      out.className = 'output ' + (hit ? 'ok' : 'err');
      out.textContent =
        `HTTP ${response.status} · 耗时 ${elapsed} ms · ${hit ? '取到答案' : '未取到答案'}\n` +
        `handler 会返回：${JSON.stringify(hit ? [body.question, body.answer] : [body.msg, undefined])}\n\n` +
        '—— 完整响应 ——\n' +
        JSON.stringify(body, null, 2);
    } catch (error) {
      out.className = 'output err';
      out.textContent = '请求失败：' + error.message;
    }
  }

  async function runAiOnly() {
    const title = $('t-title').value.trim();
    if (!title) { toast('请输入题目', 'err'); return; }

    const out = $('t-output');
    out.className = 'output';
    out.textContent = '调用中…';

    const button = $('t-ai');
    await withBusy(button, async () => {
      try {
        const data = await api('/api/config/test', {
          method: 'POST',
          body: {
            title,
            options: $('t-options').value.trim(),
            type: $('t-type').value,
          },
        });
        out.className = 'output ok';
        out.textContent =
          `模型：${data.model}\n接口：${data.endpoint}\n耗时：${data.elapsed}s\n\n` +
          `AI 原始答案：${JSON.stringify(data.answer)}\n\n` +
          '—— 完整返回 ——\n' + JSON.stringify(data, null, 2);
      } catch (error) {
        out.className = 'output err';
        out.textContent = JSON.stringify(
          error.payload || { success: false, error: error.message }, null, 2);
        toast('调用未成功，详情见下方', 'err');
      }
    });
  }

  function fillExample(title, options, type) {
    $('t-title').value = title;
    $('t-options').value = options;
    $('t-type').value = type;
  }

  function init() {
    const queryBtn = $('t-query');
    if (queryBtn) queryBtn.addEventListener('click', runFullQuery);

    const aiBtn = $('t-ai');
    if (aiBtn) aiBtn.addEventListener('click', runAiOnly);

    // 示例按钮
    document.querySelectorAll('[data-example]').forEach((node) => {
      node.addEventListener('click', () => {
        const examples = {
          single: ['下列哪个是编程语言', 'A.Python\nB.HTML5\nC.北京\nD.猫', 'single'],
          multiple: ['以下哪些属于面向对象特性', 'A.封装\nB.继承\nC.多态\nD.编译', 'multiple'],
          judgement: ['地球是圆的', '对\n错', 'judgement'],
          completion: ['水的化学式是__，氧气由__元素组成', '', 'completion'],
        };
        const ex = examples[node.dataset.example];
        if (ex) fillExample(ex[0], ex[1], ex[2]);
      });
    });
  }

  OCS.playground = { init };
})(window.OCS);
