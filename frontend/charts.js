/* ==========================================================================
   自绘 SVG 图表库
   不依赖 ECharts / D3 等任何外部库，全部手绘 SVG 字符串。

   为什么不用图表库：这套系统要能在断网、内网、以及 CDN 不可达的环境里直接打开。
   引一个 CDN 就意味着「打不开时整页图表空白」，而这些图形本身并不复杂。
   颜色全部走 CSS 变量，因此深色模式自动适配。
   ========================================================================== */

const Chart = (() => {

  // ---------- 工具 ----------
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const fmtMoney = (v) => {
    if (v == null || isNaN(v)) return '—';
    if (v >= 10000) return (v / 10000).toFixed(1).replace(/\.0$/, '') + '万';
    if (v >= 1000) return (v / 1000).toFixed(1) + 'K';
    return Math.round(v).toString();
  };
  const fmtNum = (v) => (v == null || isNaN(v)) ? '—' : Math.round(v).toLocaleString('zh-CN');
  const fmtPct = (v) => (v == null || isNaN(v)) ? '—' : (v * 100).toFixed(1) + '%';

  const truncate = (s, n) => {
    s = String(s ?? '');
    // 中文按 2 个字符宽度算，避免长标签把图挤变形
    let w = 0, out = '';
    for (const ch of s) {
      w += ch.charCodeAt(0) > 255 ? 2 : 1;
      if (w > n) return out + '…';
      out += ch;
    }
    return out;
  };

  const PALETTE = ['var(--c1)', 'var(--c2)', 'var(--c3)', 'var(--c4)',
                   'var(--c5)', 'var(--c6)', 'var(--c7)', 'var(--c8)'];
  const color = (i) => PALETTE[i % PALETTE.length];

  const svgOpen = (w, h) =>
    `<svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" xmlns="http://www.w3.org/2000/svg" role="img">`;

  const axisStyle = 'stroke="currentColor" stroke-opacity=".14" stroke-width="1"';
  const labelStyle = 'fill="currentColor" fill-opacity=".55" font-size="11"';
  const valueStyle = 'fill="currentColor" fill-opacity=".85" font-size="11.5" font-weight="600"';

  const empty = (msg = '暂无数据') =>
    `<div class="empty"><div class="big">📊</div>${esc(msg)}</div>`;

  // ======================================================================
  // 水平柱状图
  // ======================================================================
  function barH(items, opt = {}) {
    const {
      labelKey = 'label', valueKey = 'value', width = 720,
      rowH = 26, labelW = 118, fmt = fmtNum, subKey = null, subFmt = fmtMoney,
      colorBy = null,
    } = opt;
    if (!items || !items.length) return empty();

    const max = Math.max(...items.map(d => +d[valueKey] || 0)) || 1;
    const h = items.length * rowH + 16;
    const barX = labelW + 8;
    const subW = subKey ? 76 : 10;
    const barW = width - barX - subW - 46;

    let s = svgOpen(width, h);
    items.forEach((d, i) => {
      const y = i * rowH + 8;
      const v = +d[valueKey] || 0;
      const w = Math.max((v / max) * barW, 2);
      const c = colorBy ? color(colorBy(d, i)) : 'var(--c1)';
      const tip = `${d[labelKey]}：${fmt(v)}` + (subKey ? ` ｜ ${subFmt(d[subKey])}` : '');

      s += `<g><title>${esc(tip)}</title>`;
      s += `<text x="${labelW}" y="${y + rowH / 2}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${esc(truncate(d[labelKey], 16))}</text>`;
      s += `<rect x="${barX}" y="${y + 4}" width="${barW}" height="${rowH - 12}" rx="3" fill="currentColor" fill-opacity=".06"/>`;
      s += `<rect x="${barX}" y="${y + 4}" width="${w}" height="${rowH - 12}" rx="3" fill="${c}" fill-opacity=".85"/>`;
      s += `<text x="${barX + w + 7}" y="${y + rowH / 2}" dominant-baseline="middle" ${valueStyle}>${esc(fmt(v))}</text>`;
      if (subKey) {
        s += `<text x="${width - 4}" y="${y + rowH / 2}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${esc(subFmt(d[subKey]))}</text>`;
      }
      s += `</g>`;
    });
    return s + '</svg>';
  }

  // ======================================================================
  // 箱线图 —— 薪资分布的正确画法
  // 只给平均数会骗人：薪资分布右偏，少数高薪岗位就能把均值拉高一截。
  // 箱线图把 P25 / 中位数 / P75 一并摊开，「一般能拿多少」才看得清。
  // ======================================================================
  function boxPlot(items, opt = {}) {
    const {
      labelKey = 'group', width = 720, rowH = 34, labelW = 92, fmt = fmtMoney,
    } = opt;
    if (!items || !items.length) return empty();

    const lo = Math.min(...items.map(d => d.min ?? 0));
    const hi = Math.max(...items.map(d => d.p75 * 1.35 ?? 0), ...items.map(d => d.max ?? 0));
    const plotX = labelW + 10, plotW = width - plotX - 92;
    const h = items.length * rowH + 34;
    const x = (v) => plotX + ((v - lo) / (hi - lo || 1)) * plotW;

    let s = svgOpen(width, h);

    // 纵向网格
    const ticks = 5;
    for (let i = 0; i <= ticks; i++) {
      const v = lo + (hi - lo) * (i / ticks);
      const px = x(v);
      s += `<line x1="${px}" y1="6" x2="${px}" y2="${h - 22}" ${axisStyle}/>`;
      s += `<text x="${px}" y="${h - 7}" text-anchor="middle" ${labelStyle}>${esc(fmt(v))}</text>`;
    }

    items.forEach((d, i) => {
      const y = i * rowH + 8, cy = y + (rowH - 10) / 2;
      const c = color(i);
      const tip = `${d[labelKey]}｜样本 ${d.count} 个\n最低 ${fmt(d.min)}　P25 ${fmt(d.p25)}　中位 ${fmt(d.median)}　P75 ${fmt(d.p75)}　最高 ${fmt(d.max)}`;

      s += `<g><title>${esc(tip)}</title>`;
      s += `<text x="${labelW}" y="${cy}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${esc(truncate(d[labelKey], 12))}</text>`;
      // 须
      s += `<line x1="${x(d.min)}" y1="${cy}" x2="${x(d.max)}" y2="${cy}" stroke="${c}" stroke-opacity=".35" stroke-width="1.5"/>`;
      s += `<line x1="${x(d.min)}" y1="${cy - 5}" x2="${x(d.min)}" y2="${cy + 5}" stroke="${c}" stroke-opacity=".55" stroke-width="1.5"/>`;
      s += `<line x1="${x(d.max)}" y1="${cy - 5}" x2="${x(d.max)}" y2="${cy + 5}" stroke="${c}" stroke-opacity=".55" stroke-width="1.5"/>`;
      // 箱体 P25–P75
      const bx = x(d.p25), bw = Math.max(x(d.p75) - bx, 2);
      s += `<rect x="${bx}" y="${cy - 8}" width="${bw}" height="16" rx="3" fill="${c}" fill-opacity=".28" stroke="${c}" stroke-opacity=".65"/>`;
      // 中位数
      s += `<line x1="${x(d.median)}" y1="${cy - 9}" x2="${x(d.median)}" y2="${cy + 9}" stroke="${c}" stroke-width="2.5"/>`;
      // 中位数数值
      s += `<text x="${width - 4}" y="${cy}" text-anchor="end" dominant-baseline="middle" ${valueStyle}>${esc(fmt(d.median))}</text>`;
      s += `</g>`;
    });
    return s + '</svg>';
  }

  // ======================================================================
  // 直方图
  // ======================================================================
  function histogram(bins, opt = {}) {
    const { width = 720, height = 190, fmt = fmtMoney } = opt;
    if (!bins || !bins.length) return empty();

    const max = Math.max(...bins.map(b => b.count)) || 1;
    const padL = 34, padB = 30, padT = 12;
    const plotW = width - padL - 12, plotH = height - padB - padT;
    const bw = plotW / bins.length;

    let s = svgOpen(width, height);
    for (let i = 0; i <= 4; i++) {
      const y = padT + plotH * (i / 4);
      s += `<line x1="${padL}" y1="${y}" x2="${width - 12}" y2="${y}" ${axisStyle}/>`;
      s += `<text x="${padL - 6}" y="${y}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${Math.round(max * (1 - i / 4))}</text>`;
    }
    bins.forEach((b, i) => {
      const bh = (b.count / max) * plotH;
      const x = padL + i * bw;
      s += `<g><title>${esc(`${fmt(b.from)} ~ ${fmt(b.to)}：${b.count} 个岗位`)}</title>`;
      s += `<rect x="${x + 1.5}" y="${padT + plotH - bh}" width="${bw - 3}" height="${Math.max(bh, 1)}" rx="2.5" fill="var(--c1)" fill-opacity=".78"/>`;
      s += `</g>`;
      if (i % Math.ceil(bins.length / 6) === 0) {
        s += `<text x="${x + bw / 2}" y="${height - 9}" text-anchor="middle" ${labelStyle}>${esc(fmt(b.from))}</text>`;
      }
    });
    return s + '</svg>';
  }

  // ======================================================================
  // 散点图 —— 城市：岗位量 × 薪资
  // 两个维度必须一起看：薪资最高的城市未必有岗位，岗位最多的未必给得起钱。
  // ======================================================================
  function scatter(items, opt = {}) {
    const {
      xKey = 'count', yKey = 'median_salary', labelKey = 'city',
      width = 720, height = 340, xLabel = '岗位数量', yLabel = '薪资中位数',
    } = opt;
    if (!items || !items.length) return empty();

    const xs = items.map(d => +d[xKey] || 0), ys = items.map(d => +d[yKey] || 0);
    const xMax = Math.max(...xs) * 1.12 || 1, yMin = Math.min(...ys) * 0.88, yMax = Math.max(...ys) * 1.08 || 1;
    const padL = 52, padB = 38, padT = 16, padR = 16;
    const plotW = width - padL - padR, plotH = height - padB - padT;
    const px = (v) => padL + (v / xMax) * plotW;
    const py = (v) => padT + plotH - ((v - yMin) / (yMax - yMin || 1)) * plotH;
    const rMax = Math.max(...items.map(d => d.campus || 0)) || 1;

    let s = svgOpen(width, height);
    for (let i = 0; i <= 4; i++) {
      const y = padT + plotH * (i / 4);
      const v = yMax - (yMax - yMin) * (i / 4);
      s += `<line x1="${padL}" y1="${y}" x2="${width - padR}" y2="${y}" ${axisStyle}/>`;
      s += `<text x="${padL - 7}" y="${y}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${esc(fmtMoney(v))}</text>`;
    }
    for (let i = 1; i <= 4; i++) {
      const x = padL + plotW * (i / 4);
      s += `<text x="${x}" y="${height - 20}" text-anchor="middle" ${labelStyle}>${Math.round(xMax * i / 4)}</text>`;
    }
    s += `<text x="${padL + plotW / 2}" y="${height - 4}" text-anchor="middle" ${labelStyle}>${esc(xLabel)}</text>`;
    s += `<text x="11" y="${padT + plotH / 2}" text-anchor="middle" ${labelStyle} transform="rotate(-90 11 ${padT + plotH / 2})">${esc(yLabel)}</text>`;

    items.forEach((d, i) => {
      const cx = px(+d[xKey] || 0), cy = py(+d[yKey] || 0);
      const r = 5 + ((d.campus || 0) / rMax) * 9;   // 圆点大小 = 校招岗数量
      s += `<g><title>${esc(`${d[labelKey]}\n岗位 ${d[xKey]} 个（校招 ${d.campus || 0}）\n薪资中位数 ${fmtMoney(d[yKey])}`)}</title>`;
      s += `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${color(i)}" fill-opacity=".5" stroke="${color(i)}" stroke-width="1.5"/>`;
      s += `<text x="${cx}" y="${cy - r - 5}" text-anchor="middle" ${valueStyle}>${esc(d[labelKey])}</text>`;
      s += `</g>`;
    });
    return s + '</svg>';
  }

  // ======================================================================
  // 环形图
  // ======================================================================
  function donut(items, opt = {}) {
    const { labelKey = 'label', valueKey = 'value', size = 200, thickness = 30 } = opt;
    if (!items || !items.length) return empty();
    const total = items.reduce((a, b) => a + (+b[valueKey] || 0), 0);
    if (!total) return empty();

    const R = size / 2, r = R - thickness, cx = R, cy = R;
    let angle = -Math.PI / 2;
    let s = svgOpen(size, size);

    items.forEach((d, i) => {
      const v = +d[valueKey] || 0;
      if (!v) return;
      const a = (v / total) * Math.PI * 2;
      const [x1, y1] = [cx + R * Math.cos(angle), cy + R * Math.sin(angle)];
      const [x2, y2] = [cx + R * Math.cos(angle + a), cy + R * Math.sin(angle + a)];
      const [x3, y3] = [cx + r * Math.cos(angle + a), cy + r * Math.sin(angle + a)];
      const [x4, y4] = [cx + r * Math.cos(angle), cy + r * Math.sin(angle)];
      const large = a > Math.PI ? 1 : 0;
      s += `<g><title>${esc(`${d[labelKey]}：${fmtNum(v)}（${fmtPct(v / total)}）`)}</title>`;
      s += `<path d="M${x1} ${y1} A${R} ${R} 0 ${large} 1 ${x2} ${y2} L${x3} ${y3} A${r} ${r} 0 ${large} 0 ${x4} ${y4} Z" fill="${color(i)}" fill-opacity=".82"/>`;
      s += `</g>`;
      angle += a;
    });
    s += `<text x="${cx}" y="${cy - 6}" text-anchor="middle" fill="currentColor" font-size="21" font-weight="750">${fmtNum(total)}</text>`;
    s += `<text x="${cx}" y="${cy + 13}" text-anchor="middle" ${labelStyle}>总计</text>`;
    return s + '</svg>';
  }

  function legend(items, opt = {}) {
    const { labelKey = 'label', valueKey = 'value' } = opt;
    const total = items.reduce((a, b) => a + (+b[valueKey] || 0), 0) || 1;
    return `<div class="legend">` + items.map((d, i) =>
      `<span><i style="background:${color(i)}"></i>${esc(d[labelKey])} ${fmtNum(d[valueKey])}（${fmtPct(d[valueKey] / total)}）</span>`
    ).join('') + `</div>`;
  }

  // ======================================================================
  // 折线图
  // ======================================================================
  function line(items, opt = {}) {
    const { xKey = 'week', series = [{ key: 'count', label: '岗位数' }], width = 720, height = 210 } = opt;
    if (!items || items.length < 2) return empty('数据点不足，无法绘制趋势');

    const padL = 40, padB = 34, padT = 14, padR = 14;
    const plotW = width - padL - padR, plotH = height - padB - padT;
    const max = Math.max(...items.flatMap(d => series.map(s => +d[s.key] || 0))) || 1;
    const px = (i) => padL + (i / (items.length - 1)) * plotW;
    const py = (v) => padT + plotH - (v / max) * plotH;

    let s = svgOpen(width, height);
    for (let i = 0; i <= 4; i++) {
      const y = padT + plotH * (i / 4);
      s += `<line x1="${padL}" y1="${y}" x2="${width - padR}" y2="${y}" ${axisStyle}/>`;
      s += `<text x="${padL - 6}" y="${y}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${Math.round(max * (1 - i / 4))}</text>`;
    }
    series.forEach((se, si) => {
      const pts = items.map((d, i) => `${px(i)},${py(+d[se.key] || 0)}`).join(' ');
      s += `<polyline points="${pts}" fill="none" stroke="${color(si)}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`;
      items.forEach((d, i) => {
        s += `<g><title>${esc(`${d[xKey]}｜${se.label} ${d[se.key]}`)}</title>`;
        s += `<circle cx="${px(i)}" cy="${py(+d[se.key] || 0)}" r="3.2" fill="${color(si)}"/></g>`;
      });
    });
    const step = Math.ceil(items.length / 7);
    items.forEach((d, i) => {
      if (i % step === 0) {
        s += `<text x="${px(i)}" y="${height - 10}" text-anchor="middle" ${labelStyle}>${esc(truncate(d[xKey], 9))}</text>`;
      }
    });
    return s + '</svg>';
  }

  // ======================================================================
  // 技能共现网络（力导向布局）
  // 回答的是「学了 A 之后接着学什么最划算」——连线越粗，两个技能越常被一起要求。
  // 布局用简化的力模拟：节点间库仑斥力 + 连边胡克引力 + 向心力，迭代 400 次。
  // 节点只有十几个，纯 JS 跑完是毫秒级。
  // ======================================================================
  function network(nodes, links, opt = {}) {
    const { width = 720, height = 430 } = opt;
    if (!nodes || nodes.length < 2) return empty('技能数据不足');

    const N = nodes.length;
    const cx = width / 2, cy = height / 2;
    const maxCount = Math.max(...nodes.map(n => n.count)) || 1;

    // 初始位置：均匀撒在圆周上，避免所有点重合导致斥力爆炸
    const pos = nodes.map((_, i) => {
      const a = (i / N) * Math.PI * 2;
      return { x: cx + Math.cos(a) * 140, y: cy + Math.sin(a) * 110, vx: 0, vy: 0 };
    });

    const adj = new Map();
    links.forEach(l => {
      const k = `${l.source}-${l.target}`;
      adj.set(k, Math.max(adj.get(k) || 0, l.strength || 0.1));
    });

    const K_REPEL = 9000, K_SPRING = 0.014, DAMP = 0.82, CENTER = 0.006;
    for (let iter = 0; iter < 400; iter++) {
      for (let i = 0; i < N; i++) {
        let fx = 0, fy = 0;
        for (let j = 0; j < N; j++) {
          if (i === j) continue;
          let dx = pos[i].x - pos[j].x, dy = pos[i].y - pos[j].y;
          let d2 = dx * dx + dy * dy;
          if (d2 < 100) { d2 = 100; dx = dx || 0.6; dy = dy || 0.6; }
          const f = K_REPEL / d2;
          const d = Math.sqrt(d2);
          fx += (dx / d) * f; fy += (dy / d) * f;
        }
        fx += (cx - pos[i].x) * CENTER;
        fy += (cy - pos[i].y) * CENTER;
        pos[i].vx = (pos[i].vx + fx) * DAMP;
        pos[i].vy = (pos[i].vy + fy) * DAMP;
      }
      links.forEach(l => {
        const a = pos[l.source], b = pos[l.target];
        if (!a || !b) return;
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const rest = 96 - (l.strength || 0) * 46;      // 关系越强，静止长度越短
        const f = (d - rest) * K_SPRING * (0.35 + (l.strength || 0));
        const ux = (dx / d) * f, uy = (dy / d) * f;
        a.vx += ux; a.vy += uy; b.vx -= ux; b.vy -= uy;
      });
      for (let i = 0; i < N; i++) {
        pos[i].x += pos[i].vx; pos[i].y += pos[i].vy;
        pos[i].x = Math.max(48, Math.min(width - 48, pos[i].x));
        pos[i].y = Math.max(26, Math.min(height - 26, pos[i].y));
      }
    }

    const maxStrength = Math.max(...links.map(l => l.strength || 0)) || 1;
    let s = svgOpen(width, height);

    links.forEach(l => {
      const a = pos[l.source], b = pos[l.target];
      if (!a || !b) return;
      const w = 0.6 + (l.strength / maxStrength) * 3.4;
      const o = 0.1 + (l.strength / maxStrength) * 0.42;
      s += `<g><title>${esc(`${nodes[l.source].name} ↔ ${nodes[l.target].name}\n同时出现在 ${l.value} 个岗位中（关联度 ${l.strength}）`)}</title>`;
      s += `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" stroke="currentColor" stroke-opacity="${o.toFixed(2)}" stroke-width="${w.toFixed(1)}"/>`;
      s += `</g>`;
    });

    const cats = [...new Set(nodes.map(n => n.category))];
    nodes.forEach((n, i) => {
      const p = pos[i];
      const r = 7 + (n.count / maxCount) * 15;
      const c = color(cats.indexOf(n.category));
      s += `<g><title>${esc(`${n.name}\n${n.category_label}｜出现在 ${n.count} 个岗位中`)}</title>`;
      s += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${r.toFixed(1)}" fill="${c}" fill-opacity=".62" stroke="${c}" stroke-width="1.6"/>`;
      s += `<text x="${p.x.toFixed(1)}" y="${(p.y + r + 11).toFixed(1)}" text-anchor="middle" fill="currentColor" fill-opacity=".82" font-size="11.5" font-weight="600">${esc(truncate(n.name, 12))}</text>`;
      s += `</g>`;
    });
    return s + '</svg>';
  }

  // ======================================================================
  // 学历阶梯：柱状 + 环比涨幅
  // ======================================================================
  function ladder(items, opt = {}) {
    const { width = 720, height = 240 } = opt;
    if (!items || !items.length) return empty();

    const padL = 46, padB = 44, padT = 26, padR = 14;
    const plotW = width - padL - padR, plotH = height - padB - padT;
    const max = Math.max(...items.map(d => d.p75)) * 1.08 || 1;
    const bw = plotW / items.length;

    let s = svgOpen(width, height);
    for (let i = 0; i <= 4; i++) {
      const y = padT + plotH * (i / 4);
      s += `<line x1="${padL}" y1="${y}" x2="${width - padR}" y2="${y}" ${axisStyle}/>`;
      s += `<text x="${padL - 6}" y="${y}" text-anchor="end" dominant-baseline="middle" ${labelStyle}>${esc(fmtMoney(max * (1 - i / 4)))}</text>`;
    }

    items.forEach((d, i) => {
      const x = padL + i * bw + bw * 0.24;
      const w = bw * 0.52;
      const yMed = padT + plotH - (d.median / max) * plotH;
      const y25 = padT + plotH - (d.p25 / max) * plotH;
      const y75 = padT + plotH - (d.p75 / max) * plotH;
      const c = color(i);

      s += `<g><title>${esc(`${d.education}｜样本 ${d.count} 个\nP25 ${fmtMoney(d.p25)}　中位 ${fmtMoney(d.median)}　P75 ${fmtMoney(d.p75)}`)}</title>`;
      s += `<rect x="${x}" y="${y75}" width="${w}" height="${Math.max(y25 - y75, 2)}" rx="3" fill="${c}" fill-opacity=".22"/>`;
      s += `<rect x="${x}" y="${yMed}" width="${w}" height="${padT + plotH - yMed}" rx="3" fill="${c}" fill-opacity=".7"/>`;
      s += `<text x="${x + w / 2}" y="${yMed - 6}" text-anchor="middle" ${valueStyle}>${esc(fmtMoney(d.median))}</text>`;
      s += `<text x="${x + w / 2}" y="${height - 24}" text-anchor="middle" fill="currentColor" fill-opacity=".7" font-size="12" font-weight="600">${esc(d.education)}</text>`;
      s += `<text x="${x + w / 2}" y="${height - 9}" text-anchor="middle" ${labelStyle}>${d.count} 个岗位</text>`;

      if (i > 0) {
        const prev = items[i - 1].median;
        const delta = prev ? ((d.median - prev) / prev) * 100 : 0;
        if (Math.abs(delta) >= 1) {
          const sign = delta > 0 ? '+' : '';
          s += `<text x="${x + w / 2}" y="${padT - 9}" text-anchor="middle" font-size="11" font-weight="700" fill="${delta > 0 ? 'var(--c3)' : 'var(--c5)'}">${sign}${delta.toFixed(0)}%</text>`;
        }
      }
      s += `</g>`;
    });
    return s + '</svg>';
  }

  return { barH, boxPlot, histogram, scatter, donut, legend, line, network, ladder,
           fmtMoney, fmtNum, fmtPct, esc, truncate, color, empty };
})();
