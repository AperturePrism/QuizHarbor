/* ============================================================
   dashboard.js — 概览页：统计卡、柱状图、环形图、最近入库
   图表用 vendored Chart.js（webui/static/vendor/chart.umd.min.js），
   无构建步骤、不依赖外网 —— 断网的 NAS 也能渲染。
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, api, el, icon, escapeHtml, clip, fmtTime, fmtRelative, toast } = OCS.core;

  /* Chart.js 不认 var(--xxx)，把 CSS 变量解析成实际色值。
     读 getComputedStyle 一次缓存住，主题切换时（dataset.theme 变了）
     下次 load() 自动重建图表并取新色。 */
  let _palette = null;
  let _paletteTheme = '';
  function palette() {
    const theme = document.documentElement.dataset.theme || '';
    if (_palette && _paletteTheme === theme) return _palette;
    const cs = getComputedStyle(document.documentElement);
    const v = (name, fallback) => cs.getPropertyValue(name).trim() || fallback;
    _palette = {
      accent: v('--accent', '#5b8cff'),
      ok: v('--ok', '#34c98a'),
      warn: v('--warn', '#f0b429'),
      info: v('--info', '#a78bfa'),
      danger: v('--danger', '#ef5b6b'),
      textFaint: v('--text-faint', '#6b7489'),
      surface3: v('--surface-3', '#262c3d'),
      text: v('--text', '#e8ebf2'),
    };
    _paletteTheme = theme;
    return _palette;
  }

  /* 活跃图表实例：load() 重建前统一销毁，防 canvas 复用报错与内存泄漏 */
  const _charts = [];
  function destroyCharts() {
    while (_charts.length) {
      const chart = _charts.pop();
      try { chart.destroy(); } catch (_e) { /* 已销毁则忽略 */ }
    }
  }

  /* ---------------- 柱状图（Chart.js） ---------------- */

  function renderBarChart(container, daily) {
    container.innerHTML = '';
    if (!daily || !daily.length) {
      container.append(el('div', { class: 'empty-state', style: 'padding:30px' }, [
        el('div', { class: 'hint', text: '暂无数据' }),
      ]));
      return;
    }

    const c = palette();
    const canvas = document.createElement('canvas');
    canvas.style.width = '100%';
    canvas.style.height = '190px';
    container.append(canvas);

    const counts = daily.map((d) => d.count);
    const maxValue = Math.max(1, ...counts);
    const step = Math.max(1, Math.ceil(maxValue / 4));

    const chart = new Chart(canvas, {
      type: 'bar',
      data: {
        labels: daily.map((d) => d.date.slice(5)),
        datasets: [{
          data: counts,
          backgroundColor: counts.map((n) => (n ? c.accent : c.surface3)),
          borderRadius: 3,
          maxBarThickness: 38,
          categoryPercentage: 0.9,
          barPercentage: 0.55,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 350 },
        plugins: {
          legend: { display: false },
          tooltip: {
            displayColors: false,
            backgroundColor: c.surface3,
            titleColor: c.text,
            bodyColor: c.text,
            borderColor: 'rgba(255,255,255,.08)',
            borderWidth: 1,
            padding: 8,
            callbacks: {
              title: (items) => daily[items[0].dataIndex].date,
              label: (item) => `${item.parsed.y} 条`,
            },
          },
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: {
              color: c.textFaint,
              maxRotation: 0,
              autoSkip: true,
              maxTicksLimit: 8,
              font: { size: 10 },
            },
          },
          y: {
            beginAtZero: true,
            suggestedMax: step * 4,
            grid: { color: 'rgba(128,140,170,.12)' },
            border: { display: false },
            ticks: {
              color: c.textFaint,
              maxTicksLimit: 5,
              font: { size: 10 },
            },
          },
        },
      },
    });
    _charts.push(chart);
    return chart;
  }

  /* ---------------- 环形图（Chart.js） ---------------- */

  function renderDonut(container, legendContainer, entries, total) {
    container.innerHTML = '';
    legendContainer.innerHTML = '';

    if (!entries.length || total === 0) {
      container.append(el('div', { class: 'empty-state', style: 'padding:30px' }, [
        el('div', { class: 'hint', text: '暂无数据' }),
      ]));
      return;
    }

    const c = palette();
    const canvas = document.createElement('canvas');
    canvas.style.width = '148px';
    canvas.style.height = '148px';
    container.append(canvas);

    const colors = [c.accent, c.ok, c.warn, c.info, c.danger];
    const chart = new Chart(canvas, {
      type: 'doughnut',
      data: {
        labels: entries.map(([k]) => k || '未标注'),
        datasets: [{
          data: entries.map(([, v]) => v),
          backgroundColor: entries.map((_, i) => colors[i % colors.length]),
          borderColor: 'transparent',
          borderWidth: 0,
          hoverOffset: 4,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: '62%',
        animation: { duration: 350 },
        plugins: {
          legend: { display: false },
          tooltip: {
            displayColors: false,
            backgroundColor: c.surface3,
            titleColor: c.text,
            bodyColor: c.text,
            borderColor: 'rgba(255,255,255,.08)',
            borderWidth: 1,
            padding: 8,
            callbacks: {
              label: (item) => {
                const pct = ((item.parsed / total) * 100).toFixed(1);
                return `${item.parsed} 条（${pct}%）`;
              },
            },
          },
        },
      },
    });
    _charts.push(chart);

    // 中心数字：Chart.js 没有内建中心文案，用绝对定位的 div
    container.classList.add('has-center');
    container.append(el('div', { class: 'donut-center' }, [
      el('div', { class: 'center-num', text: String(total) }),
      el('div', { class: 'center-label', text: '总题数' }),
    ]));

    entries.forEach(([key, count], index) => {
      legendContainer.append(el('div', { class: 'legend-item' }, [
        el('span', {
          class: 'legend-swatch',
          style: `background:${colors[index % colors.length]}`,
        }),
        el('span', { text: key || '未标注' }),
        el('span', { class: 'val', text: String(count) }),
      ]));
    });
  }

  /* ---------------- 页面渲染 ---------------- */

  async function load() {
    const cards = $('stat-cards');
    if (cards && !cards.children.length) {
      cards.innerHTML = Array.from({ length: 4 }).map(() =>
        '<div class="stat-card"><div class="skeleton" style="height:74px"></div></div>'
      ).join('');
    }

    let stats, recent;
    try {
      const results = await Promise.all([
        api('/api/stats?range=14'),
        api('/api/questions?page=1&page_size=8&order=id%20DESC'),
      ]);
      stats = results[0];
      recent = results[1];
    } catch (error) {
      toast('加载概览失败：' + error.message, 'err');
      if (cards) {
        cards.innerHTML = '';
        cards.append(el('div', { class: 'empty-state' }, [
          el('div', { class: 'title', text: '加载失败' }),
          el('div', { class: 'hint', text: error.message }),
        ]));
      }
      return;
    }

    // ---- 统计卡 ----
    const sources = Object.entries(stats.by_source || {});
    const sourceSummary = sources.map(([k, v]) => `${k} ${v}`).join(' · ') || '暂无';
    const weekTotal = stats.week || 0;
    const todayCount = stats.today || 0;

    cards.innerHTML = '';
    const qs = stats.query_stats || {};
    const rateText = qs.rate != null ? `${Math.round(qs.rate * 100)}%` : '—';
    const rateSub = qs.queries
      ? `${qs.queries} 次查询 · 本地直命中 ${qs.cache_hits ?? 0} · 省 ${qs.ai_saved ?? 0} 次 AI`
      : '暂无查询数据';
    cards.append(
      card({
        label: '题库总量', icon: 'database', tone: '',
        value: stats.total, valueClass: '',
        sub: sourceSummary,
      }),
      card({
        label: '今日新增', icon: 'bolt', tone: 'ok',
        value: todayCount, valueClass: '',
        sub: `近 7 天 ${weekTotal} 条`,
      }),
      card({
        label: '近 7 天命中率', icon: 'target', tone: 'ok',
        value: rateText, valueClass: '',
        sub: rateSub,
      }),
      card({
        label: '当前模型', icon: 'flask', tone: 'info',
        value: stats.model || '—', valueClass: 'sm',
        sub: (stats.endpoint || '').replace(/^https?:\/\//, ''),
      }),
      card({
        label: '最近入库', icon: 'clock', tone: 'warn',
        value: stats.latest ? fmtRelative(stats.latest) : '—', valueClass: 'sm',
        sub: stats.latest ? fmtTime(stats.latest) : '还没有数据',
      }),
    );

    // ---- 图表（先销毁旧实例再重建，主题切换后取到新色）----
    destroyCharts();
    renderBarChart($('chart-daily'), stats.daily || []);
    const typeEntries = Object.entries(stats.by_type || {});
    renderDonut($('chart-donut'), $('chart-legend'), typeEntries, stats.total);

    // ---- 最近入库 ----
    const list = $('recent-list');
    list.innerHTML = '';
    if (!recent.items || !recent.items.length) {
      list.append(el('div', { class: 'empty-state' }, [
        el('div', { class: 'title', text: '题库还是空的' }),
        el('div', { class: 'hint', text: '去「题库」页添加，或用「导入」批量导入 CSV / Excel' }),
      ]));
    } else {
      recent.items.forEach((row) => {
        list.append(el('div', {
          class: 'recent-item',
          onclick: () => OCS.questions && OCS.questions.openDetail(row.id),
          style: 'cursor:pointer',
        }, [
          el('span', { class: 'q', text: truncateSafe(row.question, 70) }),
          el('span', { class: 'a', text: truncateSafe(row.answer, 26) }),
          el('span', { class: 'tag ' + (row.source || ''), text: row.source || '—' }),
          el('span', { class: 't', text: fmtRelative(row.created_at) }),
        ]));
      });
    }

    // 侧栏计数
    const navCount = $('nav-count-questions');
    if (navCount) navCount.textContent = stats.total;
  }

  function truncateSafe(value, max) {
    const text = String(value === null || value === undefined ? '' : value);
    return text.length > max ? text.slice(0, max) + '…' : text;
  }

  function card({ label, icon: iconName, tone, value, valueClass, sub }) {
    const node = el('div', { class: 'stat-card ' + (tone || '') });
    node.innerHTML =
      '<div class="accent-bar"></div>' +
      `<div class="label">${icon(iconName)}${escapeHtml(label)}</div>` +
      `<div class="value ${valueClass || ''}">${escapeHtml(value)}</div>` +
      (sub ? `<div class="sub">${escapeHtml(sub)}</div>` : '');
    return node;
  }

  OCS.dashboard = { load, renderBarChart, renderDonut };
})(window.OCS);
