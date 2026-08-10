(() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const colors = ['#087f85', '#1c9b72', '#d58a21', '#8a65b6', '#d95e63', '#3977b8'];

  function viewData() {
    const element = document.getElementById('qweb-view-data');
    if (!element) return {};
    try { return JSON.parse(element.textContent || '{}'); }
    catch (error) { console.error('Invalid QWeb view data', error); return {}; }
  }

  function svgElement(name, attrs = {}) {
    const element = document.createElementNS(SVG_NS, name);
    for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
    return element;
  }

  function drawTopology(data) {
    const canvas = document.getElementById('topology-canvas');
    const svg = canvas?.querySelector('svg.topology-edges');
    if (!canvas || !svg || !data.graph) return;
    const box = canvas.getBoundingClientRect();
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    svg.replaceChildren();
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    const nodes = new Map();
    for (const element of canvas.querySelectorAll('[data-node-id]')) {
      const rect = element.getBoundingClientRect();
      nodes.set(element.getAttribute('data-node-id'), {
        left: rect.left - box.left,
        right: rect.right - box.left,
        top: rect.top - box.top,
        bottom: rect.bottom - box.top,
        x: rect.left - box.left + rect.width / 2,
        y: rect.top - box.top + rect.height / 2,
      });
    }
    for (const edge of data.graph.edges || []) {
      const source = nodes.get(edge.source);
      const target = nodes.get(edge.target);
      if (!source || !target) continue;
      const horizontal = Math.abs(target.x - source.x) >= Math.abs(target.y - source.y);
      const forward = horizontal ? target.x >= source.x : target.y >= source.y;
      const sx = horizontal ? (forward ? source.right : source.left) : source.x;
      const sy = horizontal ? source.y : (forward ? source.bottom : source.top);
      const tx = horizontal ? (forward ? target.left : target.right) : target.x;
      const ty = horizontal ? target.y : (forward ? target.top : target.bottom);
      const middle = horizontal ? (sx + tx) / 2 : (sy + ty) / 2;
      const pathData = horizontal
        ? `M ${sx} ${sy} H ${middle} V ${ty} H ${tx}`
        : `M ${sx} ${sy} V ${middle} H ${tx} V ${ty}`;
      const path = svgElement('path', {
        d: pathData,
        class: `topology-edge ${edge.status || 'unknown'}${edge.active ? ' active' : ''}`,
      });
      svg.append(path);
      if (edge.latency_ms != null) {
        const label = svgElement('text', {
          x: horizontal ? middle + 3 : (sx + tx) / 2 + 3,
          y: horizontal ? (sy + ty) / 2 - 3 : middle - 3,
          class: 'edge-label',
        });
        label.textContent = `${edge.latency_ms} ms`;
        svg.append(label);
      }
    }
  }

  function finiteValues(series) {
    return series.flatMap(item => item.values || []).filter(value => Number.isFinite(Number(value))).map(Number);
  }

  function formatNumber(value, unit) {
    if (!Number.isFinite(value)) return '—';
    if (unit === '%') return `${value.toFixed(0)}%`;
    if (unit === 'rate') {
      const units = ['B/s', 'KB/s', 'MB/s', 'GB/s'];
      let current = value;
      let index = 0;
      while (current >= 1024 && index < units.length - 1) { current /= 1024; index += 1; }
      return `${current.toFixed(current >= 10 ? 0 : 1)} ${units[index]}`;
    }
    if (Math.abs(value) >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
    if (Math.abs(value) >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
    return value.toFixed(value >= 100 ? 0 : 1);
  }

  function condensedSeries(series) {
    if (series.length <= 6) return series;
    const hidden = series.slice(5);
    const width = Math.max(0, ...hidden.map(item => (item.values || []).length));
    const aggregate = Array.from({ length: width }, (_, index) => {
      const values = hidden
        .map(item => Number(item.values?.[index]))
        .filter(value => Number.isFinite(value));
      return values.length ? values.reduce((total, value) => total + value, 0) / values.length : null;
    });
    return [
      ...series.slice(0, 5),
      { name: `其余 ${hidden.length} 条平均`, values: aggregate, color: '#71848c' },
    ];
  }

  function drawChart(kind, labels, series, unit = '') {
    const shell = document.querySelector(`[data-chart="${kind}"]`);
    const svg = shell?.querySelector('svg');
    const legend = document.querySelector(`[data-chart-legend="${kind}"]`);
    if (!shell || !svg) return;
    const width = Math.max(500, shell.clientWidth || 960);
    const height = Math.max(180, shell.clientHeight || 270);
    const padding = { left: 44, right: 16, top: 18, bottom: 28 };
    svg.replaceChildren();
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    const displaySeries = condensedSeries(series);
    const values = finiteValues(displaySeries);
    if (!values.length || !labels.length) {
      const empty = svgElement('text', { x: width / 2, y: height / 2, class: 'chart-empty' });
      empty.textContent = '暂无可绘制的持久化采样';
      svg.append(empty);
      if (legend) legend.replaceChildren();
      return;
    }
    let min = unit === '%' || unit === 'rate' ? 0 : Math.min(...values);
    let max = unit === '%' ? 100 : Math.max(...values);
    if (max === min) max = min + 1;
    const chartWidth = width - padding.left - padding.right;
    const chartHeight = height - padding.top - padding.bottom;
    const x = index => padding.left + (labels.length <= 1 ? 0 : index * chartWidth / (labels.length - 1));
    const y = value => padding.top + chartHeight - (Number(value) - min) * chartHeight / (max - min);

    for (let index = 0; index <= 4; index += 1) {
      const value = min + (max - min) * (4 - index) / 4;
      const label = svgElement('text', { x: 4, y: padding.top + index * chartHeight / 4 + 3, class: 'chart-label' });
      label.textContent = formatNumber(value, unit);
      svg.append(label);
    }
    const start = svgElement('text', { x: padding.left, y: height - 8, class: 'chart-label' });
    start.textContent = String(labels[0] || '').replace('T', ' ').slice(0, 16);
    svg.append(start);
    const end = svgElement('text', { x: width - padding.right, y: height - 8, class: 'chart-label', 'text-anchor': 'end' });
    end.textContent = String(labels.at(-1) || '').replace('T', ' ').slice(0, 16);
    svg.append(end);

    displaySeries.forEach((item, seriesIndex) => {
      const color = item.color || colors[seriesIndex % colors.length];
      let current = [];
      const segments = [];
      (item.values || []).forEach((value, index) => {
        if (value == null || !Number.isFinite(Number(value))) {
          if (current.length) segments.push(current);
          current = [];
        } else current.push([x(index), y(Number(value))]);
      });
      if (current.length) segments.push(current);
      for (const points of segments) {
        const d = points.map((point, index) => `${index ? 'L' : 'M'} ${point[0]} ${point[1]}`).join(' ');
        svg.append(svgElement('path', { d, class: 'chart-path', stroke: color }));
      }
    });
    if (legend) {
      legend.replaceChildren(...displaySeries.map((item, index) => {
        const row = document.createElement('span');
        const marker = document.createElement('i');
        marker.style.background = item.color || colors[index % colors.length];
        row.append(marker, document.createTextNode(item.name));
        return row;
      }));
    }
  }

  function ownerChart(data) {
    const history = data.history || {};
    const labels = [...new Set((history.series || []).map(item => item.at))].sort();
    const series = (history.probes || []).map(probe => ({
      name: `${probe.name} · ${probe.observer_role === 'auxiliary' ? '辅助' : '主'}`,
      values: labels.map(at => {
        const sample = (history.series || []).find(item => item.probe_id === probe.id && item.at === at);
        if (!sample || sample.status === 'unknown') return null;
        if (sample.logic_value === false || sample.status === 'offline') return 1000;
        if (sample.status === 'degraded') return sample.latency_ms == null ? 600 : sample.latency_ms;
        return sample.latency_ms == null ? 1 : Math.max(1, sample.latency_ms);
      }),
    }));
    drawChart('owner', labels, series, '');
  }

  function resourceCharts(data) {
    const rows = data.history?.series || [];
    const labels = rows.map(item => item.at);
    drawChart('resource-percent', labels, [
      { name: 'CPU', values: rows.map(item => item.cpu_percent) },
      { name: '内存', values: rows.map(item => item.memory_percent) },
      { name: 'Swap', values: rows.map(item => item.swap_percent) },
    ], '%');
    drawChart('resource-network', labels, [
      { name: '接收', values: rows.map(item => item.network_recv_bps) },
      { name: '发送', values: rows.map(item => item.network_sent_bps) },
    ], 'rate');
    drawChart('resource-disk', labels, [
      { name: '读取', values: rows.map(item => item.disk_read_bps) },
      { name: '写入', values: rows.map(item => item.disk_write_bps) },
    ], 'rate');
  }

  function messageChart(data) {
    const value = data.messages || {};
    drawChart('messages', value.labels || [], [
      { name: '汇总接收', values: value.aggregate?.received || [], color: '#087f85' },
      { name: '汇总发送', values: value.aggregate?.sent || [], color: '#d58a21' },
      ...(value.agents || []).flatMap(agent => [
        { name: `${agent.name} · 接收`, values: agent.received || [] },
        { name: `${agent.name} · 发送`, values: agent.sent || [] },
      ]),
    ]);
  }

  globalThis.plugins.push(async () => {
    if (document.fonts?.ready) await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const data = viewData();
    if (data.kind === 'topology') drawTopology(data);
    if (data.kind === 'owner') ownerChart(data);
    if (data.kind === 'resource') resourceCharts(data);
    if (data.kind === 'messages') messageChart(data);
  });
})();
