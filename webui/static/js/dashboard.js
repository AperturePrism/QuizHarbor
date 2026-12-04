/* ============================================================
   dashboard.js — 概览页：统计卡、柱状图、环形图、最近入库
   图表用手写 SVG，不引第三方库（无构建步骤，且 NAS 可能断网）
   ============================================================ */

(function (OCS) {
  'use strict';

  const { $, api, el, icon, escapeHtml, clip, fmtTime, fmtRelative, toast } = OCS.core;

  const SOURCE_COLORS = {
    ai: 'var(--accent)',
    manual: 'var(--warn)',
    import: 'var(--info)',
    public: 'var(--ok)',
  };
  const TYPE_COLORS = ['var(--accent)', 'var(--ok)', 'var(--warn)', 'var(--info)', 'var(--danger)'];

  function colorForSource(source) {
    return SOURCE_COLORS[source] || 'var(--text-faint)';
  }

  /* ---------------- 柱状图 ---------------- */

  function renderBarChart(container, daily) {
    container.innerHTML = '';
    if (!daily || !daily.length) {
      container.append(el('div', { class: 'empty-state', style: 'padding:30px' }, [
        el('div', { class: 'hint', text: '暂无数据' }),
      ]));
      return;
    }

    const W = 700, H = 190, PAD_L = 34, PAD_R = 10, PAD_T = 14, PAD_B = 26;
    const innerW = W - PAD_L - PAD_R;
    const innerH = H - PAD_T - PAD_B;
    const maxValue = Math.max(1, ...daily.map((d) => d.count));
    // 让 Y 轴刻度取整，读起来舒服
    const step = Math.max(1, Math.ceil(maxValue / 4));
    const yMax = step * 4;
    const slot = innerW / daily.length;
    const barW = Math.max(4, Math.min(38, slot * 0.55));

    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'bar-chart');
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.setAttribute('preserveAspectRatio', 'none');

    // 横向网格线 + Y 轴刻度
    for (let i = 0; i <= 4; i += 1) {
      const value = step * i;
      const y = PAD_T + innerH - (value / yMax) * innerH;
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('x1', PAD_L);
      line.setAttribute('x2', W - PAD_R);
      line.setAttribute('y1', y);
      line.setAttribute('y2', y);
      line.setAttribute('class', 'grid-line');
      svg.append(line);

      const label = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      label.setAttribute('x', PAD_L - 7);
      label.setAttribute('y', y + 3.5);
      label.setAttribute('class', 'axis-label');
      label.setAttribute('text-anchor', 'end');
      label.textContent = value;
      svg.append(label);
    }

    daily.forEach((day, index) => {
      const x = PAD_L + index * slot + (slot - barW) / 2;
      const height = day.count === 0 ? 2 : (day.count / yMax) * innerH;
      const y = PAD_T + innerH - height;

      const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      rect.setAttribute('x', x);
      rect.setAttribute('y', y);
      rect.setAttribute('width', barW);
      rect.setAttribute('height', height);
      rect.setAttribute('rx', 2.5);
      rect.setAttribute('class', 'bar' + (day.count === 0 ? ' zero' : ''));
      const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
      title.textContent = `${day.date}：${day.count} 条`;
      rect.append(title);
      svg.append(rect);

      // 数值标在柱顶（只标非零且不太密的）
      if (day.count > 0 && daily.length <= 20) {
        const value = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        value.setAttribute('x', x + barW / 2);
        value.setAttribute('y', y - 3);
        value.setAttribute('class', 'bar-value');
        value.textContent = day.count;
        svg.append(value);
      }

      // X 轴日期：只显示首尾和稀疏的中间点，避免挤在一起
      const showLabel = daily.length <= 8
        || index === 0 || index === daily.length - 1 || index % Math.ceil(daily.length / 6) === 0;
      if (showLabel) {
        const dateLabel = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        dateLabel.setAttribute('x', x + barW / 2);
        dateLabel.setAttribute('y', H - 8);
        dateLabel.setAttribute('class', 'axis-label');
        dateLabel.setAttribute('text-anchor', 'middle');
        dateLabel.textContent = day.date.slice(5);
        svg.append(dateLabel);
      }
    });

    container.append(svg);
  }

  /* ---------------- 环形图 ---------------- */

  function renderDonut(container, legendContainer, entries, total) {
    container.innerHTML = '';
    legendContainer.innerHTML = '';

    if (!entries.length || total === 0) {
      container.append(el('div', { class: 'empty-state', style: 'padding:30px' }, [
        el('div', { class: 'hint', text: '暂无数据' }),
      ]));
      return;
    }

    const SIZE = 148, R = 58, STROKE = 17;
    const C = 2 * Math.PI * R;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'donut');
    svg.setAttribute('viewBox', `0 0 ${SIZE} ${SIZE}`);

    const center = SIZE / 2;
    let offset = 0;

    entries.forEach(([key, count], index) => {
      const fraction = count / total;
      const dash = fraction * C;

      const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      circle.setAttribute('cx', center);
      circle.setAttribute('cy', center);
      circle.setAttribute('r', R);
      circle.setAttribute('fill', 'none');
      circle.setAttribute('stroke', TYPE_COLORS[index % TYPE_COLORS.length]);
      circle.setAttribute('stroke-width', STROKE);
      circle.setAttribute('stroke-dasharray', `${dash} ${C - dash}`);
      circle.setAttribute('stroke-dashoffset', -offset);
      circle.setAttribute('transform', `rotate(-90 ${center} ${center})`);
      circle.setAttribute('class', 'seg');
      const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
      title.textContent = `${key}：${count} 条（${(fraction * 100).toFixed(1)}%）`;
      circle.append(title);
      svg.append(circle);

      offset += dash;
    });

    const num = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    num.setAttribute('x', center);
    num.setAttribute('y', center + 2);
    num.setAttribute('class', 'center-num');
    num.textContent = total;
    svg.append(num);

    const label = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    label.setAttribute('x', center);
    label.setAttribute('y', center + 18);
    label.setAttribute('class', 'center-label');
    label.textContent = '总题数';
    svg.append(label);

    container.append(svg);

    entries.forEach(([key, count], index) => {
      legendContainer.append(el('div', { class: 'legend-item' }, [
        el('span', {
          class: 'legend-swatch',
          style: `background:${TYPE_COLORS[index % TYPE_COLORS.length]}`,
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

    // ---- 图表 ----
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
