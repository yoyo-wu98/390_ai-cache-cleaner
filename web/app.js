/* Prune · AI 空间修剪 */
(() => {
  'use strict';

  const TOKEN = document.querySelector('meta[name=token]').content;
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const TAGS = ['', 'SAFE', 'ADV', 'WARN', 'KEEP', 'UNK'];
  const PATH_LIMIT = 6;
  const AGE_STEPS = [0, 1, 3, 7, 14, 30, 60, 90, 180, 365];
  const AGE_LABEL = ['全部', '1 天前', '3 天前', '7 天前', '14 天前', '30 天前', '60 天前', '90 天前', '半年前', '一年前'];
  const AGE_SHORT = ['全部', '1天', '3天', '7天', '14天', '30天', '60天', '90天', '半年', '1年'];
  const CAT_COLORS = {
    cache: '#4e79a7', log: '#59a14f', session: '#e15759', checkpoint: '#f28e2b', temp: '#76b7b2',
    version: '#d4a72c', runtime: '#b07aa1', model: '#9c755f', package: '#ff9da7', crash: '#a5978b',
    artifact: 'oklch(64% 0.145 299)', data: '#8cc0de', other: '#a0a0a8',
  };

  const $ = (s) => document.querySelector(s);
  const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const store = {
    get(k, d) { try { const v = localStorage.getItem('aiclean.' + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('aiclean.' + k, JSON.stringify(v)); } catch { /* 隐私模式等情况下忽略 */ } },
  };

  function fmt(n) {
    if (!n) return '0 B';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n >= 100 ? n.toFixed(0) : n.toFixed(1)) + ' ' + u[i];
  }
  function ago(ts) {
    if (!ts) return '';
    const d = (Date.now() / 1000 - ts) / 86400;
    if (d < 1) return '今天';
    if (d < 30) return Math.floor(d) + ' 天前';
    if (d < 365) return Math.floor(d / 30) + ' 个月前';
    return (d / 365).toFixed(1) + ' 年前';
  }

  const isUInt = (n) => Number.isSafeInteger(n) && n >= 0;
  function encodeField(key, value) {
    if ((key === 'age' || key === 'index' || typeof value === 'number') && !isUInt(value)) {
      throw new Error(`${key} 必须是安全的非负整数`);
    }
    return value;
  }

  async function api(path, body, asBlob = false) {
    const payload = body == null ? undefined : JSON.stringify(body, encodeField);
    const ctrl = new AbortController();
    const audit = path.startsWith('/api/artifacts/') || path.startsWith('/api/sessions/');
    const longTask = path === '/api/preview' || audit;
    // CLI 逐个会话执行，每个会话最长 45 秒。避免前端在服务仍处理时提示重试。
    const aiTime = body?.consent_send_to_ai ? body.session_keys.length * 45000 : 0;
    const timeout = setTimeout(() => ctrl.abort(), longTask ? Math.min(120000 + aiTime, 2 ** 31 - 1) : 20000);
    try {
      const r = await fetch(path, {
        method: body == null ? 'GET' : 'POST',
        headers: { 'X-Token': TOKEN, 'Content-Type': 'application/json' },
        body: payload, signal: ctrl.signal,
      });
      if (!r.ok) {
        const { error, status, ai_consent_prompt } = await r.json().catch(() => ({}));
        if (status === 'ai_consent_required') throw new Error(ai_consent_prompt || '请先授权向所选 AI 发送脱敏摘要');
        if (status === 'consent_required' || status === 'permission_required') throw new Error(error);
        if (r.status === 401 || r.status === 403) throw new Error('连接已失效，请刷新页面');
        const message = error || `请求失败（HTTP ${r.status}）`;
        throw new Error(r.status === 409 && !audit ? `${message}，请稍后重试` : message);
      }
      return asBlob ? await r.blob() : await r.json();
    } catch (e) {
      if (e.name === 'AbortError') throw new Error(audit && path.endsWith('/clean') ? '请求超时，结果未知' : '请求超时，请重试');
      if (e instanceof TypeError) throw new Error('无法连接本地服务，请检查服务是否运行');
      if (e instanceof SyntaxError) throw new Error('服务返回的数据格式有误');
      throw e;
    } finally {
      clearTimeout(timeout);
    }
  }

  const ICON = {
    chev: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6-6 6"/></svg>',
    down: '<svg class="chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>',
    back: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 6l-6 6 6 6"/></svg>',
    warn: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>',
    info: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/></svg>',
    sun: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
    moon: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>',
  };

  // ------------------------------------------------------------ 状态
  const savedAges = store.get('ages', {}) || {};
  const S = {
    data: null, items: [], byId: {}, tools: {},
    selected: new Set(), ages: Object.fromEntries(Object.entries(savedAges).filter(([, age]) => isUInt(age))),
    query: '', onlyClean: false, facet: null, filteredClosed: new Set(),
    freed: 0, recycled: 0, retry: null,
    colorBy: store.get('colorBy', 'priority'), sizeBy: store.get('sizeBy', 'total'),
    view: store.get('view', 'block'), folded: new Set(),
    mode: 'recycle', zoom: null, focus: null, closed: new Set(['4', '5']), busy: false,
  };

  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const prioColor = (p) => `var(--p${p})`;
  const prioFill = (p) => `var(--p${p}-fill)`;
  const prioLabel = (p) => S.data?.priorities?.[p]?.label || '';
  const trashName = () => S.data?.disk?.trash_name || (S.data?.disk?.platform === 'macos' ? '废纸篓' : '回收站');
  const toolName = (k) => S.tools[k]?.name || k;
  const catName = (k) => S.data?.categories?.[k] || k;
  const ageOf = (it) => it.age_by ? (S.ages[it.id] ?? it.default_age) : 0;
  const ageLabel = (days) => AGE_LABEL[AGE_STEPS.indexOf(days)] || `${days} 天前`;
  function ageIndex(days) {
    let i = AGE_STEPS.length - 1;
    while (i > 0 && AGE_STEPS[i] > days) i--;
    return i;
  }
  const cleanable = (it) => it.selectable ? it.buckets[ageIndex(ageOf(it))] || 0 : 0;
  const requestItem = (it) => ({ id: it.id, age: ageOf(it) });
  const hasFilters = () => Boolean(S.query || S.onlyClean || S.facet);
  const inZoom = (it) => !S.zoom || it.tool === S.zoom;
  const facetLabel = (key) => ({ priority: prioLabel, tool: toolName, category: catName })[S.colorBy](key);

  function matches(it) {
    if (!inZoom(it) || (S.onlyClean && !cleanable(it))) return false;
    if (S.facet && String(it[S.colorBy]) !== S.facet) return false;
    if (!S.query) return true;
    return [it.name, it.id, toolName(it.tool), it.tool, catName(it.category), it.category, it.desc, ...it.paths]
      .some((value) => value.toLowerCase().includes(S.query));
  }

  function emptyView(cls, message) {
    const view = el('div', cls, message);
    if (hasFilters()) {
      const clear = el('button', 'link', '清除筛选');
      clear.addEventListener('click', clearFilters);
      view.append(clear);
    }
    return view;
  }

  function shade(hex, pct) {
    const n = parseInt(hex.slice(1), 16);
    const f = (c) => Math.round(pct < 0 ? c * (1 + pct) : c + (255 - c) * pct);
    return '#' + [n >> 16, (n >> 8) & 255, n & 255].map((c) => f(c).toString(16).padStart(2, '0')).join('');
  }

  function colorOf(it, idx = 0) {
    if (S.colorBy === 'tool') {
      const c = S.tools[it.tool]?.color || '#999999';
      return S.zoom ? shade(c, [0, -0.18, 0.16, -0.32, 0.3][idx % 5]) : c; // 放大单个工具时用深浅区分各块
    }
    if (S.colorBy === 'category') return CAT_COLORS[it.category] || '#999';
    return prioFill(it.priority);
  }

  const bar = (ratio, width = 16, fill = '█') => {
    const n = Math.round(Math.max(0, Math.min(1, ratio)) * width);
    return fill.repeat(n) + '░'.repeat(width - n);
  };

  // 两种地图共用分组、筛选和度量。树图保留零可清理量的行，块图只分配非零面积。
  function mapGroups() {
    const groups = new Map();
    for (const it of S.items.filter(matches)) {
      if (!groups.has(it.tool)) groups.set(it.tool, { key: it.tool, value: 0, items: [] });
      const group = groups.get(it.tool);
      const value = valueOf(it);
      group.value += value;
      group.items.push({ value, item: it });
    }
    const sorted = [...groups.values()].sort((a, b) => b.value - a.value);
    for (const g of sorted) g.items.sort((a, b) => b.value - a.value);
    return sorted;
  }

  function zoom(key) {
    S.zoom = key;
    updateFilters();
    $('#crAll').focus();
  }

  // 报告和树图使用同一份行数据，复制时重新读取勾选与时间档；不包含本机路径。
  function treeRows(groups) {
    const total = groups.reduce((s, g) => s + g.value, 0);
    const scale = S.sizeBy === 'total' ? '总占用' : '可清理';
    const rows = [{ prefix: '┌─', name: `${scale} ${fmt(total)} · ${groups.length} 组`, size: '可清理 / 总占用' }];
    groups.forEach((g, index) => {
      const last = index === groups.length - 1;
      const run = S.tools[g.key]?.running?.length ? ' [RUN]' : '';
      const closed = S.folded.has(g.key);
      const prefix = last ? '└─' : '├─';
      const ratio = total ? g.value / total : 0;
      rows.push({ prefix, group: g.key, closed, name: toolName(g.key) + run, count: g.items.length,
        meter: bar(ratio, 12), size: `${(ratio * 100).toFixed(1)}%   ${fmt(g.value)}` });
      if (closed) return;
      g.items.forEach(({ item, value }, i) => {
        rows.push({ prefix: (last ? '   ' : '│  ') + (i === g.items.length - 1 ? '└─' : '├─'),
          item, tag: `[${TAGS[item.priority]}]`, name: item.name, run,
          meter: bar(g.value ? value / g.value : 0, 12), size: `${fmt(cleanable(item))} / ${fmt(item.total)}` });
      });
    });
    return rows;
  }

  function copyTree() {
    const [root, ...rows] = treeRows(mapGroups());
    // 等宽终端中，汉字和全角标点占两列。长名称原样保留，不按界面宽度截断。
    const columns = text => Array.from(text).reduce((n, c) =>
      n + (/[\u2e80-\u9fff\uf900-\ufaff\uff01-\uff60]/u.test(c) ? 2 : 1), 0);
    const labels = rows.map(({ prefix, group, closed, item, name, count, tag, run }) => {
      if (group) return `${prefix} [${closed ? '+' : '-'}] ${name} (${count})`;
      const age = ageOf(item);
      return `${prefix} [${S.selected.has(item.id) ? 'x' : ' '}] ${tag} ${name}${run}${age ? ' · ' + ageLabel(age) : ''}`;
    });
    const width = Math.max(0, ...labels.map(columns));
    const lines = rows.map(({ meter, size }, i) =>
      `${labels[i]}${' '.repeat(width - columns(labels[i]))}  ${meter}  ${size.padStart(19)}`);
    lines.unshift(`${root.prefix} Prune · ${root.name}  |  ${root.size}`);
    copyText(lines.join('\n'), 'Prune ASCII 报告');
  }

  function mapCheck(it, ascii) {
    const b = el('button', ascii ? 'tree-check' : 'tm-check');
    b.setAttribute('aria-label', '选择清理：' + it.name);
    b.disabled = !cleanable(it);
    syncCheck(b, S.selected.has(it.id));
    b.addEventListener('click', () => toggle(it.id));
    return b;
  }

  function syncCheck(b, selected) {
    b.title = b.disabled ? '没有可清理的内容' : selected ? '移出清理' : '加入清理';
    b.setAttribute('aria-pressed', selected);
    b.textContent = selected ? (b.classList.contains('tree-check') ? '[x]' : '[✓]') : '[ ]';
  }

  function renderTree(box, groups) {
    for (const r of treeRows(groups)) {
      const row = el('div', 'tree-line');
      const branch = el('span', 'branch', r.prefix);
      branch.setAttribute('aria-hidden', 'true');
      row.append(branch);
      const size = el('span', 'tree-size', r.size);
      const meter = el('span', 'meter', r.meter);
      meter.setAttribute('aria-hidden', 'true');
      if (r.group) {
        row.classList.add('tree-group');
        const head = el('button', 'tree-head', `<span>[${r.closed ? '+' : '−'}]</span><strong>${esc(r.name)} <small>×${r.count}</small></strong>`);
        head.append(meter, size);
        head.setAttribute('aria-expanded', !r.closed);
        head.dataset.tool = r.group;
        head.addEventListener('click', () => {
          if (r.closed) S.folded.delete(r.group); else S.folded.add(r.group);
          renderTreemap();
          $(`.tree-head[data-tool="${CSS.escape(r.group)}"]`).focus({ preventScroll: true });
        });
        row.append(head);
        if (!S.zoom) {
          const expand = el('button', 'tree-zoom', '↗');
          expand.title = '放大 ' + toolName(r.group);
          expand.setAttribute('aria-label', expand.title);
          expand.addEventListener('click', () => zoom(r.group));
          row.append(expand);
        }
      } else if (r.item) {
        const it = r.item;
        row.classList.add('map-entry', 'tree-item');
        row.dataset.id = it.id;
        row.classList.toggle('sel', S.selected.has(it.id));
        row.classList.toggle('focus', S.focus === it.id);
        row.style.setProperty('--tone', colorOf(it));
        row.style.setProperty('--priority', prioColor(it.priority));
        const open = el('button', 'tree-open', `<span class="tree-tag">${r.tag}</span><span class="tree-name">${esc(it.name)}<span class="running">${r.run}</span></span>`);
        open.title = `${toolName(it.tool)} · ${it.name} · ${prioLabel(it.priority)} · ${r.size}`;
        open.setAttribute('aria-label', `${open.title}，查看详情`);
        open.append(meter, size);
        open.addEventListener('click', () => openDetail(it.id));
        row.append(mapCheck(it, true), open);
        linkHover(row, '.row');
      } else {
        row.classList.add('tree-root');
        row.append(el('span', '', r.name), size);
      }
      box.append(row);
    }
  }

  // ------------------------------------------------------------ 方块图布局（squarified）
  function squarify(nodes, x, y, w, h) {
    const out = [];
    const items = nodes.filter((n) => n.value > 0).sort((a, b) => b.value - a.value);
    const total = items.reduce((s, n) => s + n.value, 0);
    if (!total || w <= 0 || h <= 0) return out;
    const scale = (w * h) / total;
    let rest = items.map((n) => ({ node: n, area: n.value * scale }));
    const worst = (row, side) => {
      const s = row.reduce((a, r) => a + r.area, 0);
      let max = -Infinity, min = Infinity;
      for (const r of row) { max = Math.max(max, r.area); min = Math.min(min, r.area); }
      return Math.max((side * side * max) / (s * s), (s * s) / (side * side * min));
    };
    while (rest.length) {
      const side = Math.min(w, h);
      const row = [rest[0]];
      let i = 1;
      while (i < rest.length && worst([...row, rest[i]], side) <= worst(row, side)) { row.push(rest[i]); i++; }
      rest = rest.slice(i);
      const s = row.reduce((a, r) => a + r.area, 0);
      if (w >= h) {
        const rw = s / h; let cy = y;
        for (const r of row) { const rh = r.area / rw; out.push({ node: r.node, x, y: cy, w: rw, h: rh }); cy += rh; }
        x += rw; w -= rw;
      } else {
        const rh = s / w; let cx = x;
        for (const r of row) { const rw2 = r.area / rh; out.push({ node: r.node, x: cx, y, w: rw2, h: rh }); cx += rw2; }
        y += rh; h -= rh;
      }
    }
    return out;
  }

  const valueOf = (it) => (S.sizeBy === 'clean' ? cleanable(it) : it.total);

  function renderTreemap() {
    hideTip();
    $('.row.linked')?.classList.remove('linked');
    const box = $('#treemap');
    const ascii = S.view === 'ascii';
    const offset = ascii ? box.scrollTop : 0;
    stopField();
    box.classList.toggle('ascii', ascii);
    box.dataset.color = S.colorBy;
    $('#copyTree').hidden = !ascii;
    $('#coords').hidden = ascii;
    $('#hint').textContent = ascii ? '组条占全图 · 行条占组内 · 点击组名折叠'
      : S.zoom ? '点击方块查看详情 · 右上角勾选清理' : '点击组名放大 · 点击方块查看详情';
    box.replaceChildren();
    if (!S.data) return;
    const gl = mapGroups();
    $('#copyTree').disabled = !gl.length || S.busy || Boolean(S.retry);
    if (ascii && gl.length) {
      renderTree(box, gl);
      box.scrollTop = offset;
      return;
    }
    if (!gl.some((g) => g.value)) {
      const message = hasFilters() && !S.items.some(matches) ? '无匹配项'
        : S.sizeBy === 'clean' ? '当前没有可清理的内容' : '没有发现 AI 工具的数据';
      box.append(emptyView('map-empty', message));
      return;
    }
    const W = box.clientWidth, H = box.clientHeight;
    const total = gl.reduce((a, g) => a + g.value, 0);
    const GAP = W < 450 ? 2 : 3;
    for (const g of squarify(gl, 0, 0, W, H)) {
      const grp = g.node;
      const gx = g.x + GAP, gy = g.y + GAP, gw = g.w - GAP * 2, gh = g.h - GAP * 2;
      if (gw < 2 || gh < 2) continue;
      const showHead = !S.zoom && gw > 70 && gh > 46;
      const head = showHead ? 27 : 0;
      const pad = S.zoom ? 0 : GAP;
      if (!S.zoom) {
        const ge = el('div', 'tm-group');
        Object.assign(ge.style, { left: gx + 'px', top: gy + 'px', width: gw + 'px', height: gh + 'px' });
        if (showHead) {
          const t = S.tools[grp.key] || {};
          const run = t.running?.length && gw >= 155 ? '<span class="running">[RUN]</span>' : '';
          const size = gw >= (run ? 195 : 140) ? `<span class="gsize">${fmt(grp.value)}</span>` : '';
          const hd = el('button', 'tm-ghead', `<span class="dot" style="background:${t.color}"></span><span class="gname">${esc(t.name || grp.key)}</span>${size}${run}`);
          hd.title = `查看 ${t.name || grp.key} 的详细分布 · ${fmt(grp.value)}${t.running?.length ? ' · 运行中' : ''}`;
          hd.addEventListener('click', () => zoom(grp.key));
          ge.append(hd);
        }
        box.append(ge);
      }
      squarify(grp.items, gx + pad, gy + head + pad, gw - pad * 2, gh - head - pad * 2).forEach((r, idx) => {
        const it = r.node.item;
        const x = r.x + 1, y = r.y + 1, w = r.w - 2, h = r.h - 2;
        if (w < 1 || h < 1) return;
        const bg = colorOf(it, idx);
        const e = el('div', 'tm-item map-entry');
        e.classList.toggle('sel', S.selected.has(it.id));
        e.classList.toggle('focus', S.focus === it.id);
        e.classList.toggle('big', w > 180 && h > 95);
        Object.assign(e.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
        e.style.setProperty('--tone', bg);
        if (S.colorBy === 'priority') e.style.setProperty('--ink', prioColor(it.priority));
        e.dataset.priority = it.priority;
        e.dataset.id = it.id;
        const open = el('button', 'tm-open');
        open.setAttribute('aria-label', `${toolName(it.tool)} · ${it.name}，${fmt(r.node.value)}，查看详情`);
        e.append(open);
        const check = cleanable(it) > 0 && w > 34 && h > 28;
        // 窄而高的分区把勾选单独放在第一行，短分区优先给内容留宽度。
        const stacked = check && w < 154 && h >= 62;
        const nameWidth = w - (check && !stacked ? 36 : 12);
        const room = h - (stacked ? 20 : 0);
        e.classList.toggle('stacked', stacked);
        e.classList.toggle('compact', w < 126);
        if (nameWidth >= 33 && room > 24) {
          const label = w > 205 ? it.name : it.name.replace(/（.*?）/, '');
          open.append(el('span', 'tm-name', esc(label)));
          if (room >= 41 && w >= 56) open.append(el('span', 'tm-size', fmt(r.node.value)));
          if (room >= 64 && nameWidth >= 50) e.classList.add('wrap-name');
          if (room > 90 && w > 125) {
            const extra = S.sizeBy === 'total' && it.selectable && cleanable(it) < it.total && w > 170
              ? `可清 ${fmt(cleanable(it))}` : `${(r.node.value / total * 100).toFixed(1)}%`;
            open.append(el('span', 'tm-meta', `<span>${extra}</span>[${TAGS[it.priority]}]`));
          }
        }
        if (check) e.append(mapCheck(it, false));
        open.addEventListener('click', () => openDetail(it.id));
        e.addEventListener('mousemove', (ev) => showTip(ev, it));
        e.addEventListener('mouseleave', hideTip);
        linkHover(e, '.row');
        box.append(e);
      });
    }
  }

  function showTip(ev, it) {
    const tip = $('#tip');
    const c = cleanable(it);
    if (tip.hidden) tip.innerHTML = `<div class="tip-title">${esc(it.name)}</div>
      <div class="muted">${esc(toolName(it.tool))} · ${esc(catName(it.category))}</div>
      <div class="tip-row"><span>总占用</span><b>${fmt(it.total)}</b></div>
      ${it.selectable ? `<div class="tip-row"><span>可清理${ageOf(it) ? '（' + ageLabel(ageOf(it)) + '）' : ''}</span><b>${fmt(c)}</b></div>` : ''}
      <div class="tip-row"><span>建议</span><b style="display:inline-flex;align-items:center;gap:5px"><span class="dot" style="background:${prioFill(it.priority)}"></span>${prioLabel(it.priority)}</b></div>`;
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let x = ev.clientX + 14, y = ev.clientY + 14;
    if (x + tw > innerWidth - 8) x = ev.clientX - tw - 14;
    if (y + th > innerHeight - 8) y = ev.clientY - th - 14;
    tip.style.left = Math.max(8, x) + 'px';
    tip.style.top = Math.max(8, y) + 'px';
  }
  const hideTip = () => { $('#tip').hidden = true; };

  // ------------------------------------------------------------ 其他区域
  function linkHover(node, other) {
    const peer = () => $(`${other}[data-id="${CSS.escape(node.dataset.id)}"]`);
    node.addEventListener('mouseenter', () => peer()?.classList.add('linked'));
    node.addEventListener('mouseleave', () => peer()?.classList.remove('linked'));
  }

  function renderLegend() {
    const lg = $('#legend');
    lg.replaceChildren();
    const keys = S.colorBy === 'priority' ? Object.keys(S.data.priorities)
      : Object.keys(S.colorBy === 'tool' ? S.tools : S.data.categories);
    const scope = S.items.filter(inZoom);
    for (const key of keys) {
      const items = scope.filter((it) => String(it[S.colorBy]) === key);
      if (!items.length && S.facet !== key) continue;
      const color = S.colorBy === 'priority' ? prioFill(key)
        : S.colorBy === 'tool' ? S.tools[key].color : CAT_COLORS[key];
      const b = el('button', '', `<i class="sw" style="background:${color}"></i>${esc(facetLabel(key))}`);
      if (S.colorBy === 'priority') {
        b.title = S.data.priorities[key].desc;
        b.append(el('span', 'muted', fmt(items.reduce((sum, it) => sum + it.total, 0))));
      }
      b.dataset.facet = key;
      b.setAttribute('aria-pressed', S.facet === key);
      b.addEventListener('click', () => {
        S.facet = S.facet === key ? null : key;
        updateFilters();
        $(`#legend [data-facet="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
      });
      lg.append(b);
    }
    const cr = $('#crumbs');
    if (S.zoom) {
      cr.innerHTML = `<button id="crAll">全部</button><span class="sep">/</span><span>${esc(toolName(S.zoom))}</span>`;
      $('#crAll').addEventListener('click', exitZoom);
    } else cr.innerHTML = '<span>空间分布</span>';
  }

  let scrambleFrame;
  function renderStats() {
    // 统计只汇总当前范围，待清理量始终包括筛选外的勾选项。
    const visible = S.items.filter(matches);
    const sum = (items, measure) => items.reduce((a, i) => a + measure(i), 0);
    const staged = selectedItems();
    const scope = hasFilters() || S.zoom ? '匹配占用' : '总占用';
    const stats = [['01/TOTAL', sum(visible, i => i.total), `${scope} · ${visible.length} 项`, 'var(--text)']];
    ['02/SAFE', '03/ADVISED', '04/CAUTIOUS'].forEach((label, index) => {
      const p = index + 1;
      const items = visible.filter(i => i.priority === p && cleanable(i));
      stats.push([label, sum(items, cleanable), `${prioLabel(p)} · ${items.length} 项`, prioColor(p), prioFill(p)]);
    });
    stats.push(['05/STAGED', sum(staged, cleanable), `已选 ${staged.length} 项 · 待清理`, 'var(--primary)']);
    const strip = $('#stats');
    const animate = [];
    cancelAnimationFrame(scrambleFrame);
    stats.forEach(([label, bytes, caption, ink, fill = ink], i) => {
      let cell = strip.children[i];
      if (!cell) {
        cell = el('div', 'stat', `<div class="stat-label">${label}</div>
          <div class="stat-num" role="img"><b></b> <span></span></div><div class="stat-sub"></div>`);
        cell.style.setProperty('--ink', ink);
        cell.style.setProperty('--fill', fill);
        strip.append(cell);
      }
      const num = cell.querySelector('.stat-num');
      const digit = num.querySelector('b');
      const value = fmt(bytes);
      const [n, unit] = value.split(' ');
      if (cell.dataset.bytes !== String(bytes) || digit.textContent !== n) {
        cell.dataset.bytes = bytes;
        num.setAttribute('aria-label', value);
        num.querySelector('span').textContent = unit;
        animate.push([digit, n]);
      }
      cell.querySelector('.stat-sub').textContent = caption;
    });
    strip.firstChild.title = `扫描用时 ${S.data.elapsed} 秒`;
    const session = [];
    if (S.freed) session.push(`已释放 ${fmt(S.freed)}`);
    if (S.recycled) session.push(`待清空${trashName()} ${fmt(S.recycled)}`);
    if (session.length) strip.lastChild.lastChild.textContent = session.join(' · ');

    const start = performance.now();
    function scramble(now) {
      const t = motion.matches || document.hidden ? 1 : (now - start) / 180;
      for (const [digit, n] of animate) {
        digit.textContent = n.replace(/\d/g, (c, i) =>
          t >= (i + 1) / n.length ? c : '0123456789·#'[Math.floor(Math.random() * 12)]);
      }
      if (t < 1 && animate.length) scrambleFrame = requestAnimationFrame(scramble);
    }
    scramble(start);

    const d = S.data.disk;
    $('#system').textContent = d?.platform ? `[SYS:${d.platform.toUpperCase()}]` : '';
    $('#disk').hidden = !d?.total;
    if (d?.total) {
      $('#diskFree').textContent = `剩余 ${fmt(d.free)} / ${fmt(d.total)}`;
      $('#diskScale').textContent = `[${bar(d.used / d.total)}]`;
      $('#disk').title = `${d.drive} · 已用 ${fmt(d.used)}，其中 AI 相关约 ${fmt(sum(S.items, i => i.total))}`;
    }
  }

  function renderList() {
    const list = $('#list');
    list.replaceChildren();
    const visible = S.items.filter(matches);
    const closed = hasFilters() ? S.filteredClosed : S.closed;
    $('#filters').hidden = !hasFilters();
    const summary = [`${visible.length} 项匹配`];
    if (S.facet) summary.push(facetLabel(S.facet));
    if (S.onlyClean) summary.push('仅看可清理');
    $('#matches').textContent = summary.join(' · ');
    if (!visible.length) {
      list.append(emptyView('list-empty', hasFilters() ? '无匹配项' : '未发现相关数据'));
      return;
    }
    for (const [p, priority] of Object.entries(S.data.priorities)) {
      const items = visible.filter((i) => String(i.priority) === p);
      if (!items.length) continue;
      const selectable = p <= '3';
      items.sort((a, b) => cleanable(b) - cleanable(a) || b.total - a.total);
      const grp = el('div', 'grp' + (closed.has(p) ? ' closed' : ''));
      const sum = items.reduce((a, i) => a + (selectable ? cleanable(i) : i.total), 0);
      const head = el('button', 'grp-head', `${ICON.down}<span class="dot" style="background:${prioFill(p)}"></span>${esc(priority.label)}<span class="gsum">${selectable ? '可清理 ' : ''}${fmt(sum)}</span>`);
      head.setAttribute('aria-expanded', !closed.has(p));
      head.addEventListener('click', () => {
        if (closed.has(p)) closed.delete(p); else closed.add(p);
        head.setAttribute('aria-expanded', !grp.classList.toggle('closed'));
      });
      grp.append(head, el('div', 'grp-desc', esc(priority.desc)));
      for (const it of items) {
        const c = cleanable(it);
        const row = el('div', 'row');
        row.dataset.id = it.id;
        const t = S.tools[it.tool] || {};
        const age = ageOf(it);
        const size = it.selectable
          ? `${fmt(c)}${c < it.total ? `<small>共 ${fmt(it.total)}${age ? ' · ' + ageLabel(age) : ''}</small>` : ''}`
          : `${fmt(it.total)}<small>仅查看</small>`;
        row.innerHTML = `<input type="checkbox" ${S.selected.has(it.id) ? 'checked' : ''} ${c ? '' : 'disabled'} aria-label="选择清理：${esc(it.name)}">
          <button class="row-open">
            <span class="row-label"><span class="row-name">${esc(it.name)}</span><span class="row-sub"><i class="tdot" style="background:${t.color}"></i>${esc(t.name || it.tool)} · ${esc(catName(it.category))}${t.running?.length ? ' · <span class="running">运行中</span>' : ''}</span></span>
            <span class="row-size">${size}</span><span class="go">${ICON.chev}</span>
          </button>`;
        row.querySelector('input').addEventListener('change', () => toggle(it.id));
        row.querySelector('button').addEventListener('click', () => openDetail(it.id, true));
        linkHover(row, '.map-entry');
        grp.append(row);
      }
      list.append(grp);
    }
  }

  // 两处预览都绑定到对应的 DOM 容器；换档、返回或关闭弹窗后，旧请求不能覆盖新结果。
  async function preview(container, body, limit = 10) {
    container.textContent = '正在核对待清理的文件和目录…';
    try {
      const plan = await api('/api/preview', body);
      if (!container.isConnected) return;
      const samples = plan.items.flatMap((it) => it.samples).sort((a, b) => b.size - a.size).slice(0, limit);
      container.innerHTML = `<strong><span>共 ${plan.count.toLocaleString()} 个文件/目录</span> <span>预计释放 ${fmt(plan.size)}</span> <span>安全拦截 ${plan.blocked}</span></strong>`;
      if (samples.length) {
        const list = el('ol', 'samples');
        for (const x of samples) list.append(el('li', '', `<code>${esc(x.path)}</code><span>${fmt(x.size)}</span>`));
        container.append(el('div', 'muted', `按体积排序 · 前 ${samples.length} 条`), list);
      }
    } catch (e) {
      container.textContent = `暂时无法预览：${e.message}`;
    }
  }

  function showProcesses(host, items) {
    const running = [...new Set(items.map((it) => it.tool))].map((k) => S.tools[k]).filter((t) => t?.running?.length);
    host.replaceChildren();
    if (!running.length) return;
    const names = running.map((t) => items.length === 1 ? `${t.name}（${t.running.join('、')}）` : t.name);
    const note = el('div', 'd-note', `${ICON.warn}<div>${esc(names.join('、'))} 正在运行，建议退出后再清理，以免跳过占用中的文件。
      <button class="link">重新检测</button></div>`);
    const button = note.querySelector('button');
    button.addEventListener('click', async () => {
      button.disabled = true;
      button.textContent = '检测中…';
      const data = S.data;
      try {
        const { tools } = await api('/api/processes', {});
        if (S.data !== data) return;
        setTools(tools);
        renderTreemap();
        renderList();
        if (S.focus) showProcesses($('#detailProcesses'), [S.byId[S.focus]]);
        const dialogHost = $('dialog[open] .processes');
        if (dialogHost) showProcesses(dialogHost, selectedItems());
        toast('进程状态已更新', 'success');
      } catch (e) {
        toast(e.message, 'error');
      } finally {
        button.disabled = false;
        button.textContent = '重新检测';
      }
    });
    host.append(note);
  }

  async function copyText(text, label = '路径') {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const field = el('textarea', 'copy-field');
      const prev = document.activeElement;
      field.value = text;
      field.readOnly = true;
      document.body.append(field);
      try {
        field.select();
        if (!document.execCommand('copy')) throw new Error();
      } catch {
        return toast('复制失败，请手动选择内容复制', 'error');
      } finally {
        field.remove();
        prev?.focus({ preventScroll: true });
      }
    }
    toast(label + '已复制', 'success');
  }

  function ageChart(it) {
    if (!it.selectable || !it.age_by) return '';
    const age = ageOf(it);
    const index = ageIndex(age);
    const max = Math.max(...it.buckets, 1);
    const options = AGE_STEPS.includes(age) ? AGE_STEPS : [...AGE_STEPS, age].sort((a, b) => a - b);
    const bars = it.buckets.map((b, i) => {
      const step = AGE_STEPS[i];
      const percent = it.total ? (100 * b / it.total).toFixed(1) : 0;
      const title = `清理 ≥ ${step} 天前：${fmt(b)}（占本项 ${percent}%）`;
      return `<button data-age="${step}" class="${i === index ? 'on' : ''}" aria-pressed="${i === index}" title="${title}" aria-label="${title}">
        <span aria-hidden="true">${b ? '█\n'.repeat(Math.max(1, Math.round(8 * b / max))).trim() : '·'}</span><small>${AGE_SHORT[i]}</small>
      </button>`;
    });
    return `<div class="age-box">
      <div class="age-head"><b>时间筛选</b>${age !== it.default_age ? '<button id="resetAge" class="link">恢复默认</button>' : ''}</div>
      <label>只清理 <select class="input" id="ageSel">${options.map((s) => `<option value="${s}" ${s === age ? 'selected' : ''}>${ageLabel(s)}</option>`).join('')}</select> ${it.age_by === 'entry' ? '没有再使用过的内容' : '没有再修改过的文件'}</label>
      <div class="age-caption">当前档及更早 · 可清理 ${fmt(cleanable(it))}${age !== AGE_STEPS[index] ? `（按 ${ageLabel(AGE_STEPS[index])} 档估算）` : ''}</div>
      <div class="age-bars">${bars.join('')}</div>
    </div>`;
  }

  function renderDetail() {
    const v = $('#viewDetail');
    const it = S.byId[S.focus];
    if (!it) { v.hidden = true; v.replaceChildren(); $('#viewList').hidden = false; return; }
    $('#viewList').hidden = true;
    v.hidden = false;
    const t = S.tools[it.tool] || {};
    const c = cleanable(it);
    const sel = S.selected.has(it.id);
    const pathRows = it.paths.map((p, i) => `<div class="path"><span>${esc(p)}</span><button data-copy="${i}">复制</button><button data-reveal="${i}">打开</button></div>`);
    const expandLabel = `展开全部 ${it.paths.length} 个位置`;
    const note = it.note ? `<div class="d-note info">${ICON.info}<div>${esc(it.note)}</div></div>` : '';
    const top = it.top?.length ? `<div class="d-sec"><h4>${it.mode === 'old_versions' ? '各版本' : '占用最大的内容'}</h4><table class="top">${it.top.map((x) => `<tr class="${x.cleanable || it.mode === 'keep' ? '' : 'keep'}"><td title="${esc(x.name)}">${esc(x.name)}</td><td>${x.cleanable || it.mode === 'keep' ? ago(x.mtime) : (it.mode === 'old_versions' ? '保留（最新）' : '保留')}</td><td>${fmt(x.size)}</td></tr>`).join('')}</table></div>` : '';
    v.innerHTML = `<button class="d-back" id="dBack">${ICON.back}清理建议</button>
      <div class="d-body">
        <div class="d-tool"><span class="dot" style="background:${t.color}"></span>${esc(t.name || it.tool)}</div>
        <div class="d-name">${esc(it.name)}</div>
        <div class="badges"><span><i class="dot" style="background:${prioFill(it.priority)}"></i>${prioLabel(it.priority)}</span><span><i class="dot" style="background:${CAT_COLORS[it.category]}"></i>${esc(catName(it.category))}</span><span class="muted">${it.files.toLocaleString()} 个文件 · 最近 ${ago(it.newest)}</span></div>
        <div class="d-nums"><div class="d-num"><div class="l">总占用</div><div class="v">${fmt(it.total)}</div></div>
          <div class="d-num"><div class="l">${it.selectable ? '可清理' : '清理状态'}</div><div class="v">${it.selectable ? fmt(c) : '仅查看'}</div></div></div>
        <div id="detailProcesses"></div>
        <div class="d-sec"><h4>这是什么</h4><p>${esc(it.desc)}</p></div>
        <div class="d-sec"><h4>清理后</h4><p>${esc(it.impact)}</p></div>
        ${note}${ageChart(it)}
        ${c > 0 ? '<div class="d-sec"><button class="btn btn-sm" id="dPreview">预览待清理明细</button><div class="preview" id="detailPreview" role="status"></div></div>' : ''}
        ${top}
        <div class="d-sec"><h4>位置</h4><div class="paths">
          ${pathRows.slice(0, PATH_LIMIT).join('')}
          ${pathRows.length > PATH_LIMIT ? `
            <button class="link" id="dPaths" aria-expanded="false" aria-controls="extraPaths">${expandLabel}</button>
            <div class="paths" id="extraPaths" hidden>${pathRows.slice(PATH_LIMIT).join('')}</div>` : ''}
        </div></div>
        <div class="d-actions">${it.selectable
          ? `<button class="btn ${sel ? '' : 'btn-primary'}" id="dToggle" ${c > 0 || sel ? '' : 'disabled'}>${sel ? '移出清理' : c > 0 ? `加入清理 · ${fmt(c)}` : '当前没有可清理的内容'}</button>`
          : `<button class="btn" disabled>${it.priority === 5 ? '未识别，不提供清理' : '建议保留，不提供清理'}</button>`}</div>
      </div>`;
    showProcesses($('#detailProcesses'), [it]);
    $('#dBack').addEventListener('click', closeDetail);
    $('#dToggle')?.addEventListener('click', () => toggle(it.id));
    $('#dPreview')?.addEventListener('click', async (e) => {
      const button = e.currentTarget;
      button.disabled = true;
      const target = $('#detailPreview');
      await preview(target, requestItem(it));
      if (target.isConnected) target.scrollIntoView({ block: 'nearest' });
      button.disabled = false;
    });

    const setAge = (days, focus) => {
      if (!isUInt(days)) return toast('请选择有效的天数', 'error');
      if (days === it.default_age) delete S.ages[it.id];
      else S.ages[it.id] = days;
      store.set('ages', S.ages);
      if (!cleanable(it)) S.selected.delete(it.id);
      renderAll();
      $(focus)?.focus({ preventScroll: true });
    };
    $('#ageSel')?.addEventListener('change', (e) => setAge(Number(e.target.value), '#ageSel'));
    $('#resetAge')?.addEventListener('click', () => setAge(it.default_age, '#ageSel'));
    v.querySelectorAll('[data-age]').forEach((b) => {
      b.addEventListener('click', () => setAge(Number(b.dataset.age), `[data-age="${b.dataset.age}"]`));
    });
    $('#dPaths')?.addEventListener('click', (e) => {
      const extra = $('#extraPaths');
      extra.hidden = !extra.hidden;
      e.currentTarget.setAttribute('aria-expanded', !extra.hidden);
      e.currentTarget.textContent = extra.hidden ? expandLabel : '收起';
    });
    v.querySelectorAll('[data-copy]').forEach((b) => {
      b.addEventListener('click', () => copyText(it.paths[Number(b.dataset.copy)]));
    });
    v.querySelectorAll('[data-reveal]').forEach((b) => {
      b.addEventListener('click', async () => {
        try {
          const result = await api('/api/reveal', { id: it.id, index: Number(b.dataset.reveal) });
          if (!result.ok) toast('无法打开该位置', 'error');
        } catch (e) { toast(e.message, 'error'); }
      });
    });
  }

  function renderFoot() {
    const sel = selectedItems();
    const size = sel.reduce((a, i) => a + cleanable(i), 0);
    const hidden = sel.filter((i) => !matches(i)).length;
    $('#selCount').textContent = sel.length ? `已选 ${sel.length} 项${hidden ? `（含筛选外 ${hidden} 项）` : ''}` : '未选择';
    if (S.data) $('#segMode [data-v="recycle"]').textContent = '移到' + trashName();
    $('#btnScan').disabled = S.busy;
    $('#btnArtifacts').disabled = S.busy;
    $('#copyTree').disabled = S.busy || Boolean(S.retry) || !$('.tree-group');
    $('#btnExport').disabled = !S.data || S.busy;
    $('#selSize').textContent = fmt(size);
    const b = $('#btnClean');
    b.disabled = !sel.length || !size || S.busy || Boolean(S.retry);
    b.className = 'btn btn-lg ' + (S.mode === 'delete' ? 'btn-danger-solid' : 'btn-primary');
    b.textContent = S.mode === 'delete' ? '永久删除' : '开始清理';
  }

  function renderAll() {
    if (!S.data) return;
    renderStats();
    renderLegend();
    renderTreemap();
    renderList();
    renderDetail();
    renderFoot();
  }

  // ------------------------------------------------------------ 交互
  function toggle(id) {
    const it = S.byId[id];
    if (!it || !cleanable(it)) return;
    if (S.selected.has(id)) S.selected.delete(id); else S.selected.add(id);
    const selected = S.selected.has(id);
    const key = `[data-id="${CSS.escape(id)}"]`;
    const cb = $(`.row${key} input`);
    if (cb) cb.checked = selected;
    const tile = $(`.map-entry${key}`);
    tile?.classList.toggle('sel', selected);
    const check = tile?.querySelector('.tm-check, .tree-check');
    if (check) syncCheck(check, selected);
    if (id === S.focus) {
      $('#dToggle').classList.toggle('btn-primary', !selected);
      $('#dToggle').textContent = selected ? '移出清理' : `加入清理 · ${fmt(cleanable(it))}`;
    }
    renderStats();
    renderFoot();
  }

  function openDetail(id, fromList = false) {
    hideTip();
    S.focus = id;
    S.fromList = fromList;
    document.querySelectorAll('.linked, .map-entry.focus').forEach((e) => e.classList.remove('linked', 'focus'));
    $(`.map-entry[data-id="${CSS.escape(id)}"]`)?.classList.add('focus');
    renderDetail();
    $('#viewDetail').scrollTop = 0;
    $('#dBack').focus();
  }

  function closeDetail() {
    const origin = S.fromList ? '.row' : '.map-entry';
    const source = $(`${origin}[data-id="${CSS.escape(S.focus)}"] :is(.row-open, .tree-open, .tm-open)`);
    S.focus = null;
    $('#viewDetail').replaceChildren();
    renderDetail();
    $('.map-entry.focus')?.classList.remove('focus');
    (source || $('#search')).focus();
  }

  function quickSelect(level) {
    S.selected.clear();
    if (level) {
      for (const it of S.items) {
        if (matches(it) && it.priority <= level && cleanable(it) > 0) S.selected.add(it.id);
      }
    }
    renderAll();
  }

  function updateFilters() {
    const search = $('#search').value;
    S.query = search.trim().toLowerCase();
    S.onlyClean = $('#onlyClean').checked;
    $('#clearSearch').hidden = !search;
    $('#searchHint').hidden = Boolean(search);
    S.filteredClosed.clear();
    S.folded.clear();
    $('#treemap').scrollTop = 0;
    S.focus = null;
    renderAll();
    $('#list').scrollTop = 0;
  }

  function clearFilters() {
    $('#search').value = '';
    $('#onlyClean').checked = false;
    S.facet = null;
    updateFilters();
    $('#search').focus();
  }

  function exitZoom() {
    S.zoom = null;
    updateFilters();
    $('#segView .active').focus();
  }

  function bindSeg(id, key) {
    const buttons = [...document.querySelectorAll(`#${id} button`)];
    function sync() {
      for (const b of buttons) {
        const active = b.dataset.v === S[key];
        b.setAttribute('role', 'tab');
        b.setAttribute('aria-selected', active);
        b.tabIndex = active ? 0 : -1;
        b.classList.toggle('active', active);
      }
    }
    if (!buttons.some((b) => b.dataset.v === S[key])) S[key] = buttons[0].dataset.v;
    sync();
    buttons.forEach((b, i) => {
      b.addEventListener('keydown', (e) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
        e.preventDefault();
        const n = buttons.length;
        const next = e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 : (i + (e.key === 'ArrowLeft' ? -1 : 1) + n) % n;
        buttons[next].focus();
        buttons[next].click();
      });
      b.addEventListener('click', () => {
        if (S[key] === b.dataset.v) return;
        S[key] = b.dataset.v;
        sync();
        if (key === 'mode') {
          $('#segMode').classList.toggle('seg-danger', S.mode === 'delete');
          renderFoot();
          return;
        }
        store.set(key, S[key]);
        if (!S.data) return;
        if (key === 'colorBy') {
          S.facet = null;
          renderStats();
          renderLegend();
          renderList();
          renderFoot();
        }
        renderTreemap();
      });
    });
  }

  function toast(msg, type = '') {
    const t = el('div', 'toast' + (type ? ' toast-' + type : ''), esc(msg));
    ($('.modal-overlay[open] .toast-host') || $('#toasts')).append(t);
    requestAnimationFrame(() => t.classList.add('show'));
    setTimeout(() => { t.classList.remove('show'); setTimeout(() => t.remove(), 400); }, 2800);
  }

  function modal(html, titleId = 'dialogTitle') {
    hideTip();
    setExportMenu(false);
    // close 事件异步触发，极快的清理可能在它之前就需要显示结果。
    document.querySelectorAll('.modal-overlay:not([open])').forEach(node => node.remove());
    const dialog = el('dialog', 'modal-overlay', `<div class="modal confirm">${html}</div><div class="toast-host" role="status"></div>`);
    dialog.querySelector('.c-title').id = titleId;
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', titleId);
    document.body.append(dialog);
    dialog.addEventListener('close', () => dialog.remove(), { once: true });
    dialog.addEventListener('cancel', (e) => { if (dialog.hasAttribute('aria-busy')) e.preventDefault(); });
    dialog.addEventListener('click', (e) => { if (e.target === dialog && !dialog.hasAttribute('aria-busy')) dialog.close(); });
    dialog.querySelector('[data-x]').addEventListener('click', () => dialog.close());
    dialog.showModal();
    return dialog;
  }

  // ------------------------------------------------------------ 产物审计
  function auditBusy(dialog, busy) {
    if (busy) dialog.setAttribute('aria-busy', 'true');
    else dialog.removeAttribute('aria-busy');
    dialog.querySelector('[data-x]').disabled = busy;
    dialog.querySelectorAll('[role=tab]').forEach(b => { b.setAttribute('aria-disabled', String(busy)); });
  }

  function openArtifacts() {
    const dialog = modal($('#artifactTemplate').innerHTML, 'artifactTitle');
    dialog.querySelector('.modal').classList.add('audit');
    const tabs = [...dialog.querySelectorAll('[role=tab]')];
    const sessions = attachSessionAudit(dialog);
    tabs.forEach(tab => {
      tab.addEventListener('keydown', e => {
        if (dialog.hasAttribute('aria-busy')) return;
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
        e.preventDefault();
        const next = e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[1] : tabs.find(t => t !== tab);
        next.focus();
        next.click();
      });
      tab.addEventListener('click', () => {
        if (dialog.hasAttribute('aria-busy')) return;
        for (const t of tabs) {
          t.classList.toggle('active', t === tab);
          t.setAttribute('aria-selected', String(t === tab));
          t.tabIndex = t === tab ? 0 : -1;
          document.getElementById(t.getAttribute('aria-controls')).hidden = t !== tab;
        }
        const showSessions = tab === $('#sessionsTab');
        $('#artifactSelection').hidden = $('#artifactReview').hidden = showSessions;
        $('#sessionSelection').hidden = $('#sessionClean').hidden = !showSessions;
        if (showSessions) sessions();
      });
    });
    const form = $('#artifactForm');
    const status = $('#artifactStatus');
    const results = dialog.querySelector('.audit-results');
    const body = results.querySelector('tbody');
    const all = $('#artifactAll');
    const review = $('#artifactReview');
    const tags = { old_version: 'OLD', backup: 'BAK', intermediate: 'MID' };
    const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' });
    let scope, items = [], boxes = [];

    const chosen = () => items.filter((_, n) => boxes[n].checked);
    const total = (rows) => fmt(rows.reduce((n, i) => n + i.size_bytes, 0));
    function sync() {
      const selected = chosen();
      review.disabled = !selected.length;
      all.checked = selected.length > 0 && selected.length === items.length;
      all.indeterminate = selected.length > 0 && !all.checked;
      $('#artifactSelection').textContent = selected.length ? `已选 ${selected.length} 项 · ${total(selected)}` : '未选择';
    }

    function reset(message) {
      scope = null;
      items = [];
      boxes = [];
      body.replaceChildren();
      results.hidden = true;
      status.textContent = message;
      sync();
    }

    // 路径、阈值或分类发生变化时立即作废旧选择，不用新表单重放旧扫描。
    form.addEventListener('input', () => reset('条件已修改，请扫描后选择。'));
    all.addEventListener('change', () => {
      for (const box of boxes) box.checked = all.checked;
      sync();
    });
    body.addEventListener('change', sync);
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fields = new FormData(form);
      const kinds = fields.getAll('kind');
      if (!kinds.length) return reset('请至少选择一种分类。');
      const query = { directory: fields.get('directory'), min_age_days: Number(fields.get('age')), kinds };
      reset('正在只读扫描…');
      auditBusy(dialog, true);
      form.querySelector('fieldset').disabled = true;
      try {
        const data = await api('/api/artifacts/scan', { ...query, limit: 0 });
        scope = { ...query, directory: data.root };
        items = data.items;
        status.textContent = `${data.root} · 命中 ${data.summary.total_items} 项 / ${data.summary.total_human}`;
        body.innerHTML = items.map(i => `<tr>
          <td><input type="checkbox" aria-label="选择 ${esc(i.rel_path)}"></td>
          <td><bdi>${esc(i.rel_path)}${i.is_dir ? '/' : ''}</bdi></td>
          <td class="audit-tag ${esc(i.kind)}" title="${esc(i.kind_label)}">[${tags[i.kind]}]</td>
          <td>${esc(i.superseded_by ? '→ ' + i.superseded_by : i.reason)}</td>
          <td>${date.format(i.mtime * 1000)}</td><td>${fmt(i.size_bytes)}</td>
        </tr>`).join('');
        boxes = [...body.querySelectorAll('input')];
        results.hidden = !items.length;
      } catch (error) {
        reset(error.message);
      } finally {
        auditBusy(dialog, false);
        form.querySelector('fieldset').disabled = false;
      }
    });

    review.addEventListener('click', () => {
      const selected = chosen();
      if (!scope || !selected.length) return;
      const payload = { ...scope, mode: 'recycle', rel_paths: selected.map(i => i.rel_path),
        fingerprints: Object.fromEntries(selected.map(i => [i.rel_path, i.fingerprint])) };
      const confirm = modal(`<div class="c-title"><span class="c-icon">[!]</span>将 ${selected.length} 项移入${esc(trashName())}？</div>
        <div class="modal-body">
          <code>${esc(scope.directory)}</code>
          <div class="c-items">${selected.map(i => `<div class="c-item"><span class="n">${esc(i.rel_path)}${i.is_dir ? '/（整目录）' : ''}</span><span class="s">${fmt(i.size_bytes)}</span></div>`).join('')}</div>
          <div class="c-warn">预计回收 ${total(selected)}，清空${esc(trashName())}后才释放空间。请先退出相关软件，确认这些文件无需保留。</div>
        </div>
        <div class="modal-footer"><button class="btn" data-x autofocus>返回核对</button><button class="btn btn-primary" data-ok>确认移入${esc(trashName())}</button></div>`);
      confirm.querySelector('[data-ok]').addEventListener('click', async () => {
        confirm.setAttribute('aria-busy', 'true');
        confirm.querySelector('[data-x]').disabled = true;
        const ok = confirm.querySelector('[data-ok]');
        ok.disabled = true;
        ok.textContent = '正在复核并回收…';
        try {
          const r = await api('/api/artifacts/clean', payload);
          if (r.message) return reset(r.message);
          S.recycled += r.trashed_bytes;
          if (S.data) renderStats();
          reset(`已移入${r.trash_name} ${r.trashed_human} · 已释放 ${r.freed_human} · 失败 ${r.failed} 项 · 拦截 ${r.blocked} 项。`
            + `清空${r.trash_name}后才释放空间。${r.next_actions.join(' ')}`);
          const errors = r.items.filter(i => i.failed || i.blocked);
          if (errors.length) {
            const details = el('div', 'c-errs');
            details.textContent = errors.map(i => `[${i.failed ? '失败' : '拦截'}] ${i.rel_path}`).join('\n');
            status.append(details);
          }
        } catch (error) {
          reset(error.message + '。请重新扫描核对，不会自动重试。');
        } finally {
          confirm.close();
          form.elements.directory.focus();
        }
      });
    });
  }

  function sessionScore(row) {
    const level = { low: '低·可清', medium: '中·核对', high: '高·保留' }[row.importance];
    if (!level || !row.scoring_source) return '';
    const ai = row.ai_review;
    const source = row.scoring_source === 'ai'
      ? `<bdi class="ai-source">[AI·${esc(ai.model || ai.provider)}]</bdi>`
      : '<span class="muted tabular">[规则]</span>';
    return `<b class="level-${esc(row.importance)}">[${level}]</b> ${source}`;
  }

  function sessionDetail(row) {
    const d = row.digest;
    const ai = row.ai_review;
    const files = entries => entries.map(i =>
      `<li><bdi>${esc(i.rel_path || i.name)}${i.is_dir ? '/' : ''}</bdi><span>${fmt(i.size_bytes)}</span></li>`
    ).join('') || '<li>无</li>';
    const excerpts = d ? `<div class="session-digest">
      <b>对话摘要</b> · ${esc(d.turns)} 轮 · 调用工具 ${esc(d.tool_calls)} 次 · 脱敏 ${esc(d.redacted_count)} 处${d.truncated ? ' · 已抽样或截断' : ''}
      <dl>${[['首条需求', d.first_request], ['最近需求', d.last_request], ['最近回复', d.last_reply]]
        .map(([label, text]) => `<dt>${label}</dt><dd><bdi>${esc(text || '—')}</bdi></dd>`).join('')}</dl>
    </div>` : '';
    return `<div class="session-detail">
      <bdi class="tabular">${esc(row.key)}</bdi> · 聊天记录 ${fmt(row.transcript_bytes)}
      ${row.last_active ? ' · 最近活动 ' + ago(row.last_active) : ''}
      ${sessionScore(row)}
      ${row.grant_hint ? `<div class="c-warn">${esc(row.permission_reason)} ${esc(row.grant_hint)}</div>` : ''}
      ${row.note ? `<div>${esc(row.note)}</div>` : ''}
      ${ai?.summary ? `<div class="ai-summary"><b>AI 语义摘要</b> · <bdi>${esc(ai.summary)}</bdi></div>` : ''}
      ${ai?.status === 'error' ? `<div class="muted">AI 评审未完成，已回退到规则初筛：${esc(ai.error)}</div>` : ''}
      ${excerpts}
      <div class="session-files">
        <div>最终成果 · 保留<ul>${files(row.deliverables)}</ul></div>
        <div>中间产物<ul>${files(row.intermediates)}</ul></div>
      </div>
    </div>`;
  }

  function attachSessionAI(dialog, sync, busy) {
    const provider = $('#sessionAiProvider'), config = $('#sessionAiConfig');
    const model = $('#sessionAiModel'), base = $('#sessionAiBaseUrl'), key = $('#sessionAiKey');
    const consent = $('#sessionAiConsent'), status = $('#sessionAiStatus');
    const custom = provider.querySelector('[value=api]');
    let backends = [], recommended = null;
    // 扫描后锁定展示的推荐引擎，不随可用性变化静默切换目标。
    const target = () => provider.value === 'auto' && recommended ? recommended : provider.value;

    function reset() {
      consent.checked = false;
      key.value = '';
    }

    function configure() {
      reset();
      const auto = provider.value === 'auto';
      const id = target(), item = backends.find(b => b.id === id);
      config.hidden = id === 'none';
      base.parentElement.hidden = auto || item?.kind === 'cli';
      key.parentElement.hidden = $('#sessionAiKeyHint').hidden = auto || !(id === 'api' || item?.env_key);
      base.placeholder = item?.base_url || 'PRUNE_AI_BASE_URL';
      model.placeholder = item?.default_model || (id === 'api' ? 'PRUNE_AI_MODEL' : '使用默认模型');
      $('#sessionAiModels').replaceChildren(...(item?.models || []).map(m => new Option(m, m)));
      const address = item?.command_path || item?.base_url;
      $('#sessionAiTarget').textContent = auto && !item
        ? '按可用性选择本机模型、外部 API 或 CLI。可先扫描以确认目标。'
        : [auto && `本次使用 ${item.label}`, (auto || !base.value) && address,
          item?.kind === 'cli' && '本机命令可能调用外部服务'].filter(Boolean).join(' · ');
      sync();
    }
    provider.addEventListener('change', () => {
      model.value = base.value = '';
      configure();
    });
    $('#sessionScanAi').addEventListener('click', async () => {
      busy(true);
      reset();
      status.textContent = '正在检查可用 AI…';
      try {
        const data = await api('/api/sessions/ai-backends');
        backends = data.backends.filter(b => b.id !== 'ollama_cli');
        const selected = provider.value;
        if (selected === 'auto' && recommended !== data.recommended) model.value = '';
        recommended = data.recommended;
        const choices = backends.filter(b => b.id !== 'api').map(b => {
          const type = b.kind === 'cli' ? 'CLI' : b.locality === 'local' ? '本地' : 'API';
          return new Option(`[${type}] ${b.label} · ${b.available ? '可用' : '未就绪'}`, b.id);
        });
        provider.replaceChildren(provider.options[0], provider.options[1], ...choices, custom);
        provider.value = selected;
        const best = backends.find(b => b.id === recommended);
        status.textContent = `可用 ${backends.filter(b => b.available).length} 个` + (best ? ` · 推荐 ${best.label}` : '');
        configure();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        busy(false);
      }
    });
    base.addEventListener('input', configure);
    consent.addEventListener('change', sync);
    function revoke() {
      consent.checked = false;
      sync();
    }
    key.addEventListener('input', revoke);
    model.addEventListener('input', revoke);
    dialog.addEventListener('close', reset, { once: true });
    $('#directoryTab').addEventListener('click', reset);
    return {
      reset,
      revoke,
      allowed: () => provider.value === 'none' || consent.checked,
      options() {
        if (provider.value === 'none' || !consent.checked) return {};
        const options = { ai_provider: target(), consent_send_to_ai: true };
        const item = backends.find(b => b.id === options.ai_provider);
        const chosenModel = model.value.trim() || item?.default_model;
        const chosenBase = base.value.trim() || item?.base_url;
        if (chosenModel) options.ai_model = chosenModel;
        if (chosenBase && item?.kind !== 'cli') options.ai_base_url = chosenBase;
        if (!key.parentElement.hidden && key.value) options.ai_api_key = key.value;
        return options;
      },
    };
  }

  // 授权只对一次请求有效，不把摘要、选择或授权状态写入持久存储。
  function attachSessionAudit(dialog) {
    const tool = $('#sessionTool'), order = $('#sessionOrder'), refresh = $('#sessionRefresh');
    const review = $('#sessionReview'), clean = $('#sessionClean');
    const list = $('#sessionList'), status = $('#sessionStatus');
    const ai = attachSessionAI(dialog, sync, busy);
    const denied = i => i.access === 'permission_required' || i.review_status === 'permission_required';
    const total = rows => fmt(rows.reduce((sum, i) => sum + i.intermediate_bytes, 0));
    const picked = new Set();
    let rows = [], visible = [], loaded = false;
    const selected = () => visible.filter(i => picked.has(i.key));
    const targets = () => picked.size ? selected() : visible.filter(i => !denied(i));

    function sync() {
      const chosen = selected();
      const scope = targets();
      $('#sessionScope').textContent = `${chosen.length ? '仅勾选' : '当前筛选可访问'} ${scope.length} 个会话`;
      $('#sessionSelection').textContent = chosen.length ? `已选 ${chosen.length} 个 · 中间产物 ${total(chosen)}` : '未选择';
      review.disabled = !scope.length || !ai.allowed();
      clean.disabled = !chosen.some(i => i.intermediates.length);
    }

    function busy(value) {
      auditBusy(dialog, value);
      tool.disabled = order.disabled = refresh.disabled = review.disabled = clean.disabled = value;
      list.disabled = $('#sessionEngine').disabled = value;
      if (!value) sync();
    }

    function render() {
      const opened = new Set(visible.filter((_, n) => list.children[n].querySelector('details').open).map(i => i.key));
      visible = rows.filter(i => !tool.value || tool.value === i.tool_name)
        .sort((a, b) => b[order.value] - a[order.value] || b.total_bytes - a.total_bytes);
      $('#sessionCount').textContent = loaded ? `${visible.length} 个会话 · 中间产物 ${total(visible)}` : '';
      const fragment = document.createDocumentFragment();
      for (const i of visible) {
        const flags = [
          i.is_own_session && '[OWN]',
          denied(i) ? '[无系统权限]' : (i.transcript_consent_required && !i.digest && '[需授权]'),
        ].filter(Boolean).join(' ');
        const node = el('div', 'session-row', `
          <input type="checkbox" aria-label="选择 ${esc(i.key)}">
          <details>
            <summary>
              <span><b>${esc(i.tool_name)}</b> <span class="audit-tag">${flags}</span>
                ${denied(i) ? '' : sessionScore(i)}
                <bdi class="session-id">${esc([i.project, i.session_id].filter(Boolean).join(' / ') || i.permission_reason || i.key)}</bdi>
              </span>
              <span class="session-size"><b>中间 ${fmt(i.intermediate_bytes)}</b> / 总计 ${fmt(i.total_bytes)}</span>
              ${i.reasons?.length ? `<span class="session-reasons">${esc(i.reasons.join('；'))}</span>` : ''}
            </summary>
          </details>`);
        const box = node.querySelector('input');
        box.checked = picked.has(i.key);
        box.disabled = denied(i);
        box.addEventListener('change', () => {
          if (box.checked) picked.add(i.key);
          else picked.delete(i.key);
          ai.revoke();
        });
        const details = node.querySelector('details');
        details.addEventListener('toggle', () => {
          if (details.open && details.childElementCount === 1) details.insertAdjacentHTML('beforeend', sessionDetail(i));
        });
        details.open = opened.has(i.key);
        fragment.append(node);
      }
      list.replaceChildren(fragment);
      sync();
    }

    async function load(read = false) {
      // 始终发送界面上授权的准确键集，不因服务端新增会话而扩大读取范围。
      const keys = targets().map(i => i.key);
      if (read && (!keys.length || !ai.allowed())) return;
      busy(true);
      status.textContent = read ? '正在只读解析并脱敏…' : '正在读取文件元数据…';
      try {
        if (read) {
          const options = ai.options();
          ai.reset();
          if (options.ai_provider) status.textContent = '正在脱敏并进行 AI 语义评审…';
          const data = await api('/api/sessions/review', { session_keys: keys, consent_read_transcripts: true, limit: 0, ...options });
          const updates = new Map(data.sessions.map(i => [i.key, i]));
          rows = rows.map(i => {
            const next = updates.get(i.key);
            if (next && (denied(next) || next.fingerprint !== i.fingerprint)) picked.delete(i.key);
            return next || i;
          });
          const stats = data.summary.ai_review;
          status.textContent = `已评估 ${updates.size} 个会话。`
            + (stats ? `AI 成功 ${stats.succeeded} 个，回退 ${stats.failed} 个。` : '')
            + '展开查看脱敏摘要与文件明细，评分仅供核对。';
        } else {
          ai.reset();
          const data = await api('/api/sessions/list', { limit: 0 });
          rows = data.sessions;
          loaded = true;
          picked.clear();
          const before = tool.value;
          const names = [...new Set(rows.map(i => i.tool_name))].sort();
          tool.replaceChildren(new Option('全部工具', ''), ...names.map(name => new Option(name, name)));
          if (names.includes(before)) tool.value = before;
          status.textContent = rows.length ? '列表未读取聊天正文。可勾选会话缩小授权范围，展开查看明细。' : '未发现会话。';
        }
        render();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        busy(false);
      }
    }

    tool.addEventListener('change', () => { ai.revoke(); picked.clear(); render(); });
    order.addEventListener('change', render);
    refresh.addEventListener('click', () => load());
    review.addEventListener('click', () => load(true));
    clean.addEventListener('click', () => {
      const chosen = selected().filter(i => i.intermediates.length);
      if (!chosen.length) return;
      const payload = {
        session_keys: chosen.map(i => i.key), scope: 'intermediates', mode: 'recycle',
        fingerprints: Object.fromEntries(chosen.map(i => [i.key, i.fingerprint])),
      };
      const confirm = modal(`<div class="c-title">仅回收 ${chosen.length} 个会话的中间产物？</div>
        <div class="modal-body">
          <div class="c-items">${chosen.map(i => `<div class="c-item"><bdi class="n">${esc(i.key)}</bdi><span class="s">${fmt(i.intermediate_bytes)}</span></div>`).join('')}</div>
          <div class="c-warn">预计移入${esc(trashName())} ${total(chosen)}。保留聊天记录和最终成果。请先退出对应软件，确认临时草稿和回退快照不再需要。</div>
        </div>
        <div class="modal-footer"><button class="btn" data-x autofocus>返回核对</button><button class="btn btn-primary" data-ok>确认回收</button></div>`);
      confirm.querySelector('[data-ok]').addEventListener('click', async () => {
        confirm.setAttribute('aria-busy', 'true');
        confirm.querySelectorAll('button').forEach(b => { b.disabled = true; });
        confirm.querySelector('[data-ok]').textContent = '正在复核并回收…';
        let receipt;
        try {
          const r = await api('/api/sessions/clean', payload);
          S.recycled += r.trashed_bytes;
          if (S.data) renderStats();
          receipt = `已移入${r.trash_name} ${r.trashed_human} · 已释放 ${r.freed_human} · 失败 ${r.failed} 项 · 拦截 ${r.blocked} 项。`
            + `清空${r.trash_name}后才释放空间。${r.next_actions.join(' ')}`;
          for (const i of r.permission_required_items || []) receipt += ` ${i.key}：${i.grant_hint}`;
        } catch (error) {
          receipt = error.message + '。不会自动重试。';
        } finally {
          ai.reset();
          picked.clear();
          rows = [];
          loaded = false;
          render();
          status.textContent = receipt + ' 请刷新列表核对。';
          confirm.close();
          refresh.focus();
        }
      });
    });
    sync();
    return () => { if (!loaded) load(); else sync(); };
  }

  function selectedItems() {
    return [...S.selected].map((id) => S.byId[id]).filter((i) => i && cleanable(i) > 0);
  }

  function confirmClean() {
    const sel = selectedItems();
    if (!sel.length || S.busy) return;
    const size = sel.reduce((a, i) => a + cleanable(i), 0);
    const mode = S.mode;
    const del = mode === 'delete';
    const action = del ? '永久删除' : `移到${esc(trashName())}`;
    const cautious = sel.filter((i) => i.priority === 3);
    const items = sel.map(requestItem);
    const dialog = modal(`<div class="c-title"><span class="c-icon ${del ? 'danger' : ''}">${del ? '[DEL]' : '[!]'}</span>${action} ${sel.length} 项？</div>
      <div class="modal-body">
        <div class="muted">按扫描结果估算 ${fmt(size)}</div>
        <div class="c-items">${sel.map((i) => `<div class="c-item"><span class="dot" style="background:${prioFill(i.priority)}"></span><span class="n">${esc(toolName(i.tool))} · ${esc(i.name)}${ageOf(i) ? `（${ageLabel(ageOf(i))}）` : ''}</span><span class="s">${fmt(cleanable(i))}</span></div>`).join('')}</div>
        <div class="preview" role="status"></div>
        <div class="processes"></div>
        ${cautious.length ? `<div class="c-warn">包含 <b>${cautious.length} 项谨慎清理</b>的内容（${cautious.map((i) => esc(i.name)).join('、')}），删除后无法找回或需要重新下载。</div>` : ''}
        <div class="c-warn">${del ? '永久删除后无法撤销，请确认上述内容不再需要。' : `清空${esc(trashName())}后才会真正释放这部分磁盘空间。`}</div>
      </div>
      <div class="modal-footer"><button class="btn" data-x autofocus>取消</button><button class="btn ${del ? 'btn-danger-solid' : 'btn-primary'}" data-ok>${action}</button></div>`);
    showProcesses(dialog.querySelector('.processes'), sel);
    const ok = dialog.querySelector('[data-ok]');
    ok.disabled = true;
    preview(dialog.querySelector('.preview'), { items }, 3).then(() => { ok.disabled = false; });
    ok.addEventListener('click', async () => {
      dialog.setAttribute('aria-busy', 'true');
      dialog.querySelector('[data-x]').disabled = true;
      ok.disabled = true;
      try {
        const r = await api('/api/clean', { mode, items });
        if (!r.ok) return toast('预览、扫描或清理尚未结束，请稍后重试', 'error');
        dialog.close();
        await waitIdle({ cleaned: true });
      } catch (e) {
        // 响应丢失时无法判断服务端是否已经执行；关闭确认，仅读取最新状态。
        dialog.close();
        toast(e.message + '，请核对最新扫描结果', 'error');
        await waitIdle();
      } finally {
        dialog.removeAttribute('aria-busy');
        dialog.querySelector('[data-x]').disabled = false;
        ok.disabled = false;
      }
    });
  }

  function showReport(rep) {
    for (const x of rep.items) if (!x.failed) S.selected.delete(x.id);
    // 移到回收位置的文件仍占用磁盘，不计入已释放。
    if (rep.mode === 'delete') S.freed += rep.freed;
    else S.recycled += rep.freed;
    renderAll();
    const failed = rep.items.filter((x) => x.failed);
    const blocked = rep.items.reduce((sum, x) => sum + x.blocked, 0);
    modal(`<div class="c-title"><span class="c-icon ${failed.length || blocked ? '' : 'ok'}">${failed.length || blocked ? '[!]' : '[OK]'}</span>${rep.mode === 'delete' ? '已释放' : `已移到${esc(trashName())}`} ${fmt(rep.freed)}</div>
      <div class="modal-body">
        <div class="c-items">${rep.items.map((x) => `<div class="c-item"><span class="n">${esc(x.name)}${x.failed ? `<div class="e">${x.failed} 个文件被占用或无权限，已跳过</div>` : ''}</span><span class="s">${fmt(x.freed)}</span></div>`).join('')}</div>
        ${blocked ? `<div class="c-warn">安全拦截 ${blocked} 项，未清理。</div>` : ''}
        ${failed.length ? `<div class="c-warn">部分文件没有删除，通常是对应软件正在运行。退出软件后可以再清理一次。</div><div class="c-errs">${esc(failed.flatMap((x) => x.errors).slice(0, 12).join('\n'))}</div>` : ''}
        ${rep.mode !== 'delete' ? `<div class="c-warn">清空${esc(trashName())}后才会真正释放这部分磁盘空间。</div>` : ''}
      </div>
      <div class="modal-footer"><button class="btn btn-primary" data-x>完成</button></div>`);
  }

  // ------------------------------------------------------------ 扫描与轮询
  function setTools(tools) {
    S.data.tools = tools;
    S.tools = Object.fromEntries(tools.map((t) => [t.key, t]));
  }

  function loadResult(data, first) {
    if (!data.items) throw new Error('暂时没有扫描结果，请重新扫描');
    S.data = data;
    S.items = data.items;
    S.byId = Object.fromEntries(data.items.map((i) => [i.id, i]));
    setTools(data.tools);
    for (const id of S.selected) if (!S.byId[id] || !cleanable(S.byId[id])) S.selected.delete(id);
    if (S.focus && !S.byId[S.focus]) S.focus = null;
    if (S.zoom && !S.items.some(inZoom)) S.zoom = null;
    if (first) for (const it of S.items) if (it.priority === 1 && cleanable(it) > 0) S.selected.add(it.id);
  }

  let scanFrame;
  function wave(now) {
    cancelAnimationFrame(scanFrame);
    if (motion.matches || document.hidden || !S.busy || S.retry) {
      $('#wave').textContent = '░▒▓█▓▒░';
      return;
    }
    const offset = Math.floor(now / 24) % 28;
    $('#wave').textContent = '░'.repeat(offset) + '▒▓█▓▒' + '░'.repeat(27 - offset);
    scanFrame = requestAnimationFrame(wave);
  }

  function progress(cleaning, { total = 0, done = 0, current = '' } = {}) {
    const ratio = total ? done / total : 0;
    // 服务端只提供任务名称。已有结果能唯一定位工具时才补全工具名。
    const known = S.items.filter(it => it.name === current);
    const task = known.length === 1 ? toolName(known[0].tool) + ' / ' + current : current;
    $('#ovTitle').textContent = cleaning ? '正在清理…' : 'Prune 正在扫描本机 AI 工具…';
    $('#ovBar').textContent = `[${bar(ratio, 20, '▓')}] ${Math.round(ratio * 100)}%`;
    $('#ovSub').textContent = `> ${cleaning ? 'CLEAN' : 'SCAN'} :: ${task || '准备中'} (${done}/${total})`;
  }

  async function poll() {
    for (;;) {
      const st = await api('/api/status');
      if (!st.busy) return st;
      const cleaning = st.clean.phase === 'cleaning';
      progress(cleaning, cleaning ? st.clean : st.scan);
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
  }

  async function waitIdle({ first = false, rescan = false, cleaned = false } = {}) {
    if (S.busy) return;
    S.busy = true;
    S.retry = null;
    renderFoot();
    const ov = $('#overlay');
    $('#treemap').inert = true;
    ov.hidden = false;
    ov.classList.remove('error');
    $('#btnRetry').hidden = true;
    hideTip();
    stopField();
    progress(cleaned);
    wave(performance.now());
    try {
      // 首次打开复用五分钟内的结果；清理后的重试只读取状态，绝不重新提交清理。
      if (first && !rescan) {
        await poll();
        const cached = await api('/api/result');
        if (cached.items && Date.now() / 1000 - cached.scanned_at < 300) {
          loadResult(cached, true);
          renderAll();
          ov.hidden = true;
          return;
        }
        rescan = true;
      }
      if (rescan) {
        const r = await api('/api/scan', {});
        if (!r.ok) throw new Error('已有任务正在运行，请稍后重试');
        rescan = false;
      }
      const st = await poll();
      loadResult(await api('/api/result'), first);
      if (cleaned && st.clean.report) showReport(st.clean.report);
      else renderAll();
      ov.hidden = true;
    } catch (e) {
      S.retry = () => waitIdle({ first, rescan, cleaned });
      ov.classList.add('error');
      $('#ovTitle').textContent = '[ERR] 无法更新扫描结果';
      $('#ovSub').textContent = e.message;
      $('#btnRetry').hidden = false;
      $('#btnRetry').focus();
    } finally {
      cancelAnimationFrame(scanFrame);
      S.busy = false;
      $('#treemap').inert = !ov.hidden;
      renderFoot();
    }
  }

  // ------------------------------------------------------------ 导出
  function setExportMenu(open) {
    const menu = $('#exportMenu');
    menu.hidden = !open;
    $('#btnExport').setAttribute('aria-expanded', open);
    if (open) menu.querySelector('button').focus();
  }

  async function exportReport(format) {
    setExportMenu(false);
    $('#btnExport').focus();
    try {
      const blob = await api(`/api/export?format=${format}`, null, true);
      const link = el('a');
      link.href = URL.createObjectURL(blob);
      link.download = `prune-report.${format}`;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (e) { toast(e.message, 'error'); }
  }

  function bindExport() {
    const menu = $('#exportMenu');
    const button = $('#btnExport');
    button.addEventListener('click', () => setExportMenu(menu.hidden));
    const options = [...menu.querySelectorAll('button')];
    options.forEach((b) => b.addEventListener('click', () => exportReport(b.dataset.format)));
    menu.addEventListener('keydown', (e) => {
      if (!['ArrowDown', 'ArrowUp'].includes(e.key)) return;
      e.preventDefault();
      const n = options.length;
      options[(options.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : n - 1)) % n].focus();
    });
    function dismiss(e) {
      if (!menu.hidden && !e.target.closest('.export')) setExportMenu(false);
    }
    document.addEventListener('click', dismiss);
    document.addEventListener('focusin', dismiss);
  }

  // ------------------------------------------------------------ 主题与事件
  function applyTheme(theme) {
    // 配色只切换 CSS 变量，保留列表、详情、预览及树图滚动位置。
    document.documentElement.dataset.theme = theme;
    $('#btnTheme').innerHTML = theme === 'dark' ? ICON.sun : ICON.moon;
    store.set('theme', theme);
  }

  // 只刷新指针周围的字符格；移出、停稳、隐藏、切换视图均释放动画帧。
  const field = $('#field');
  const ctx = field.getContext('2d');
  let fieldFrame, lastMove, pointerX, pointerY;
  function stopField() {
    cancelAnimationFrame(fieldFrame);
    fieldFrame = null;
    ctx?.clearRect(0, 0, field.width, field.height);
    $('#coords').textContent = 'XY ———,———';
  }
  function drawField(now) {
    const t = Math.max(0, (now - lastMove) / 600);
    ctx.clearRect(0, 0, field.width, field.height);
    if (t >= 1) { fieldFrame = null; return; }
    const x0 = Math.round(pointerX / 14) * 14;
    const y0 = Math.round(pointerY / 14) * 14;
    for (let x = x0 - 112; x <= x0 + 112; x += 14) {
      for (let y = y0 - 112; y <= y0 + 112; y += 14) {
        const d = Math.hypot(x - pointerX, y - pointerY);
        if (d > 112) continue;
        ctx.globalAlpha = (1 - d / 112) * (1 - t) * .8;
        ctx.fillText('·:+*'[Math.floor(d / 14 + 8 * (1 - t)) % 4], x, y);
      }
    }
    fieldFrame = requestAnimationFrame(drawField);
  }
  function bindField() {
    const wrap = $('.map-wrap');
    wrap.addEventListener('pointermove', e => {
      if (!ctx || motion.matches || S.view !== 'block' || !$('#overlay').hidden || document.hidden) return;
      const rect = wrap.getBoundingClientRect();
      pointerX = Math.round(e.clientX - rect.left);
      pointerY = Math.round(e.clientY - rect.top);
      lastMove = performance.now();
      $('#coords').textContent = 'XY ' + [pointerX, pointerY].map(n => String(n).padStart(3, '0')).join(',');
      if (fieldFrame == null) {
        field.width = wrap.clientWidth;
        field.height = wrap.clientHeight;
        ctx.font = '12px monospace';
        ctx.fillStyle = css('--primary');
        fieldFrame = requestAnimationFrame(drawField);
      }
    });
    wrap.addEventListener('pointerleave', stopField);
    const reset = () => { stopField(); wave(performance.now()); };
    motion.addEventListener('change', reset);
    document.addEventListener('visibilitychange', reset);
  }

  function bind() {
    $('#btnScan').addEventListener('click', () => waitIdle({ rescan: true, first: !S.data }));
    $('#btnArtifacts').addEventListener('click', openArtifacts);
    $('#btnRetry').addEventListener('click', () => S.retry?.());
    $('#btnTheme').addEventListener('click', () => applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
    $('#btnClean').addEventListener('click', confirmClean);
    $('#search').addEventListener('input', updateFilters);
    $('#onlyClean').addEventListener('change', updateFilters);
    $('#clearSearch').addEventListener('click', () => {
      $('#search').value = '';
      updateFilters();
      $('#search').focus();
    });
    $('#clearFilters').addEventListener('click', clearFilters);
    bindField();
    bindSeg('segView', 'view');
    $('#copyTree').addEventListener('click', copyTree);
    bindSeg('segColor', 'colorBy');
    bindSeg('segSize', 'sizeBy');
    bindSeg('segMode', 'mode');
    bindExport();
    document.querySelectorAll('[data-quick]').forEach((b) => b.addEventListener('click', () => quickSelect(Number(b.dataset.quick))));
    document.addEventListener('keydown', (e) => {
      if (e.isComposing || $('dialog[open]')) return; // 原生对话框优先处理 Esc
      if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !e.target.matches('input, textarea, select')) {
        e.preventDefault();
        setExportMenu(false);
        if (S.focus) closeDetail();
        $('#search').focus();
        $('#search').select();
      }
      if (e.key !== 'Escape') return;
      e.preventDefault();
      if (!$('#exportMenu').hidden) {
        setExportMenu(false);
        $('#btnExport').focus();
      } else if (S.focus) closeDetail();
      else if (hasFilters() || $('#search').value) clearFilters();
      else if (S.zoom) exitZoom();
    });
    let timer;
    new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (S.view === 'block') renderTreemap();
      }, 60);
    }).observe($('#treemap'));
  }

  applyTheme(store.get('theme') === 'light' ? 'light' : 'dark');
  bind();
  waitIdle({ first: true });
})();
