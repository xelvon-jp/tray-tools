// html_pptx.js — html_pptx.py が、表示した HTML のページの中で動かす。見た目(位置・色・文字)を読み取って返す。
// ページは一時的な写しなので、読み取りのために表示を書き換えてよい。
(() => {
  const H = {};
  const num = v => parseFloat(v) || 0;
  const RASTER = new Set(['IMG', 'SVG', 'CANVAS', 'VIDEO', 'IFRAME', 'OBJECT', 'EMBED', 'PICTURE', 'METER', 'PROGRESS',
    'INPUT', 'SELECT', 'TEXTAREA', 'MATH']);
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'LINK', 'META', 'TITLE', 'HEAD']);
  const tag = el => el.tagName.toUpperCase();
  let slides = [], extra = [], shownDisplay = 'block', nextId = 1, origin = {x: 0, y: 0}, items = [];

  // 色 → [r, g, b, a]。canvas を通すので、hsl や oklch も同じ形になる
  const pen = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  pen.canvas.width = pen.canvas.height = 1;
  const colors = {};
  function color(css) {
    if (!css || css === 'transparent') return [0, 0, 0, 0];
    if (colors[css]) return colors[css];
    const m = css.match(/^rgba?\(\s*([\d.]+)[, ]+([\d.]+)[, ]+([\d.]+)(?:[,/ ]+([\d.]+%?))?\s*\)$/);
    let c;
    if (m) {
      const a = m[4] === undefined ? 1 : m[4].endsWith('%') ? num(m[4]) / 100 : num(m[4]);
      c = [Math.round(m[1]), Math.round(m[2]), Math.round(m[3]), a];
    } else {
      pen.clearRect(0, 0, 1, 1);
      pen.fillStyle = 'rgba(0,0,0,0)';
      pen.fillStyle = css;
      pen.fillRect(0, 0, 1, 1);
      const d = pen.getImageData(0, 0, 1, 1).data;
      c = [d[0], d[1], d[2], d[3] / 255];
    }
    return colors[css] = c;
  }
  const fade = (c, o) => [c[0], c[1], c[2], c[3] * o];

  // かっこの中のカンマでは切らない
  function split(s) {
    const out = [];
    let depth = 0, cur = '';
    for (const ch of s) {
      if (ch === '(') depth++;
      if (ch === ')') depth--;
      if (ch === ',' && !depth) { out.push(cur.trim()); cur = ''; } else cur += ch;
    }
    if (cur.trim()) out.push(cur.trim());
    return out;
  }

  function gradient(img, w, h) {
    const m = img.match(/^linear-gradient\((.*)\)$/);
    if (!m || split(img).length > 1) return null;
    const parts = split(m[1]);
    let angle = 180;
    if (/^-?[\d.]+(deg|rad|turn)/.test(parts[0])) {
      const v = num(parts[0]);
      angle = parts[0].includes('rad') ? v * 180 / Math.PI : parts[0].includes('turn') ? v * 360 : v;
      parts.shift();
    } else if (parts[0].startsWith('to ')) {
      const t = parts.shift(), diag = Math.atan2(h, w) * 180 / Math.PI;
      const L = t.includes('left'), R = t.includes('right'), T = t.includes('top'), B = t.includes('bottom');
      angle = T && R ? diag : B && R ? 180 - diag : B && L ? 180 + diag : T && L ? 360 - diag : T ? 0 : R ? 90 : L ? 270 : 180;
    }
    const stops = parts.map(p => {
      const q = p.match(/^(.*?)(?:\s+(-?[\d.]+)%)?$/);
      return {c: color(q[1].trim()), p: q[2] === undefined ? null : num(q[2]), bad: /px/.test(q[1])};
    });
    if (stops.length < 2 || stops.some(s => s.bad)) return null;
    if (stops[0].p === null) stops[0].p = 0;
    if (stops[stops.length - 1].p === null) stops[stops.length - 1].p = 100;
    for (let i = 1; i < stops.length; i++) {
      if (stops[i].p !== null) continue;
      let j = i;
      while (stops[j].p === null) j++;
      const from = stops[i - 1].p, step = (stops[j].p - from) / (j - i + 1);
      for (let k = i; k < j; k++) stops[k].p = from + step * (k - i + 1);
    }
    return {angle, stops: stops.map(s => [Math.max(0, Math.min(100, s.p)), s.c])};
  }

  const rectOf = r => ({x: r.left + scrollX - origin.x, y: r.top + scrollY - origin.y, w: r.width, h: r.height});

  function opacityOf(el) {
    let o = 1;
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) o *= num(getComputedStyle(e).opacity);
    return o;
  }

  // 重なりの順。z-index を外側から並べたもの
  function layer(el) {
    const z = [];
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.zIndex !== 'auto' && (cs.position !== 'static' || /flex|grid/.test(getComputedStyle(e.parentElement || e).display)))
        z.unshift(num(cs.zIndex));
      else if (cs.position !== 'static') z.unshift(0);
    }
    return z;
  }

  const owners = new Map();
  const own = el => { if (!owners.has(el)) owners.set(el, owners.size + 1); return owners.get(el); };
  const add = (el, item) => { item.z = layer(el); item.own = own(el); items.push(item); return item; };

  function raster(el, whole) {
    if (!el.dataset.hpId) el.dataset.hpId = nextId++;
    const r = rectOf(el.getBoundingClientRect());
    if (r.w < 1 || r.h < 1) return;
    add(el, {t: 'img', id: el.dataset.hpId, whole, ...r, alt: el.getAttribute('alt') || el.getAttribute('aria-label') || ''});
  }

  function boxOf(el, cs, rect) {
    const {w, h} = rect;
    if (w < 0.5 || h < 0.5) return;
    const o = opacityOf(el);
    const bg = fade(color(cs.backgroundColor), o);
    const sides = ['Top', 'Right', 'Bottom', 'Left'].map(s => {
      const width = cs['border' + s + 'Style'] === 'none' ? 0 : num(cs['border' + s + 'Width']);
      return {width, color: fade(color(cs['border' + s + 'Color']), o), style: cs['border' + s + 'Style']};
    });
    const seen = s => s.width > 0 && s.color[3] > 0.01;
    const img = cs.backgroundImage;
    const grad = img !== 'none' ? gradient(img, w, h) : null;
    const clipText = (cs.backgroundClip || cs.webkitBackgroundClip || '') === 'text';
    const triangle = el.clientWidth === 0 && el.clientHeight === 0 && sides.some(seen);
    if (!clipText && ((img !== 'none' && !grad) || cs.clipPath !== 'none' || triangle)) {
      raster(el, false);
      return;
    }
    const radius = ['TopLeft', 'TopRight', 'BottomRight', 'BottomLeft'].map(c => {
      const v = cs['border' + c + 'Radius'].split(' ')[0];
      return Math.min(v.endsWith('%') ? num(v) / 100 * Math.min(w, h) : num(v), Math.min(w, h) / 2);
    });
    let shadow = null;
    if (cs.boxShadow !== 'none') {
      const s = split(cs.boxShadow).find(v => !v.includes('inset'));
      const m = s && s.match(/^(.*?\)|\S+)\s+(-?[\d.]+)px\s+(-?[\d.]+)px\s+([\d.]+)px/);
      if (m) shadow = {c: fade(color(m[1]), o), dx: num(m[2]), dy: num(m[3]), blur: num(m[4])};
      if (shadow && shadow.c[3] < 0.01) shadow = null;
    }
    const same = seen(sides[0]) && sides.every(s => s.width === sides[0].width && s.color.join() === sides[0].color.join());
    const filled = !clipText && (bg[3] > 0.01 || grad);
    if (filled || same)
      add(el, {t: 'box', ...rect, fill: clipText ? null : bg, grad: clipText ? null : grad, opacity: o, radius, shadow,
        line: same ? sides[0] : null});
    if (!same) sides.forEach((s, i) => {
      if (!seen(s)) return;
      const r = {x: rect.x, y: rect.y, w, h};
      if (i === 0 || i === 2) { if (i === 2) r.y += h - s.width; r.h = s.width; } else { if (i === 1) r.x += w - s.width; r.w = s.width; }
      add(el, {t: 'box', ...r, fill: s.color, radius: [0, 0, 0, 0], opacity: 1, side: 1});
    });
  }

  const hidden = (el, cs) => cs.display === 'none' || cs.visibility === 'hidden' || num(cs.opacity) < 0.02;
  const isInline = cs => cs.display === 'inline' || cs.display === 'contents';
  const isIcon = (el, cs) => /material (icons|symbols)|font ?awesome|bootstrap-icons/i.test(cs.fontFamily)
    || (el.textContent.trim().length <= 2 && /[\ue000-\uf8ff]/.test(el.textContent));

  // 文字だけでできた、行の中の要素か
  function plainInline(node) {
    if (node.nodeType === 3) return true;
    if (node.nodeType !== 1) return true;
    if (SKIP.has(tag(node))) return true;
    if (tag(node) === 'BR') return true;
    if (RASTER.has(tag(node))) return false;
    const cs = getComputedStyle(node);
    if (cs.display === 'none') return true;
    if (!isInline(cs) || cs.position === 'absolute' || cs.position === 'fixed' || cs.float !== 'none' || isIcon(node, cs)) return false;
    return [...node.childNodes].every(plainInline);
  }

  function runStyle(el) {
    const cs = getComputedStyle(el);
    let c = fade(color(cs.color), opacityOf(el));
    const fill = cs.webkitTextFillColor;
    if (fill && fill !== cs.color) c = fade(color(fill), opacityOf(el));
    if (c[3] < 0.05) {        // 文字をグラデーションで塗る書き方。最初の色で代える
      for (let e = el; e; e = e.parentElement) {
        const g = getComputedStyle(e), clip = g.backgroundClip || g.webkitBackgroundClip;
        if (clip === 'text') {
          const grad = gradient(g.backgroundImage, 100, 100);
          if (grad) c = grad.stops[0][1];
          break;
        }
      }
    }
    let line = '';
    for (let e = el; e && isInline(getComputedStyle(e)); e = e.parentElement) line += getComputedStyle(e).textDecorationLine + ' ';
    line += cs.textDecorationLine;
    const a = el.closest('a[href]');
    return {c, size: num(cs.fontSize), b: num(cs.fontWeight) >= 600, i: cs.fontStyle !== 'normal', u: line.includes('underline'),
      s: line.includes('line-through'), font: cs.fontFamily, sp: num(cs.letterSpacing), tf: cs.textTransform,
      href: a && /^(https?|mailto):/.test(a.href) ? a.href : '', va: cs.verticalAlign, ws: cs.whiteSpace};
  }

  function spaceWidth(st) {
    pen.font = `${st.b ? 'bold ' : ''}${st.size}px ${st.font}`;
    return pen.measureText(' ').width || st.size * 0.27;
  }

  // ノードの並び → 段落([{runs}])。空白のまとめ方は、画面と同じにする
  function paragraphs(nodes) {
    const paras = [{runs: []}];
    let space = true;                         // 直前が空白(行頭も)なら、次の空白は出さない
    const breakLine = () => { trimEnd(); paras.push({runs: []}); space = true; };
    const trimEnd = () => {
      const runs = paras[paras.length - 1].runs;
      while (runs.length) {
        const last = runs[runs.length - 1];
        if (!last.pre) last.text = last.text.replace(/[ \t\n]+$/, '');
        if (last.text) break;
        runs.pop();
      }
    };
    const visit = n => {
      if (n.nodeType === 3) {
        const st = runStyle(n.parentElement), pre = /^(pre|break-spaces)/.test(st.ws);
        const put = s => { if (s) paras[paras.length - 1].runs.push({...st, text: s, pre}); };
        const change = s => st.tf === 'uppercase' ? s.toUpperCase() : st.tf === 'lowercase' ? s.toLowerCase()
          : st.tf === 'capitalize' ? s.replace(/(^|\s)\S/g, x => x.toUpperCase()) : s;
        if (pre) {
          n.data.split('\n').forEach((s, i) => { if (i) breakLine(); put(change(s)); });
          return;
        }
        let s = n.data.replace(/[ \t\r\n\f]+/g, ' ');
        if (space) s = s.replace(/^ /, '');
        if (s) { space = s.endsWith(' '); put(change(s)); }
      } else if (n.nodeType === 1 && !SKIP.has(tag(n))) {
        if (tag(n) === 'BR') return breakLine();
        if (hidden(n, getComputedStyle(n))) return;
        const g = getComputedStyle(n), gap = side => {          // 行の中の余白は、同じ幅の空白にする
          const px = num(g['margin' + side]) + num(g['padding' + side]), st = runStyle(n);
          if (px > st.size * 0.15) paras[paras.length - 1].runs.push({...st, text: ' ', pre: true, u: false, s: false, href: '', sp: px - spaceWidth(st)});
        };
        gap('Left');
        n.childNodes.forEach(visit);
        gap('Right');
      }
    };
    nodes.forEach(visit);
    trimEnd();
    while (paras.length > 1 && !paras[paras.length - 1].runs.length) paras.pop();
    return paras;
  }

  // 画面での行(上下の中心が近い矩形をまとめる)
  function linesOf(nodes) {
    const rects = [];
    const visit = n => {
      if (n.nodeType === 3) {
        if (!n.data.trim()) return;
        const range = document.createRange();
        range.selectNodeContents(n);
        for (const r of range.getClientRects()) if (r.width > 0.3 && r.height > 0.3) rects.push(rectOf(r));
      } else if (n.nodeType === 1 && !SKIP.has(tag(n))) n.childNodes.forEach(visit);
    };
    nodes.forEach(visit);
    const lines = [];
    for (const r of rects) {
      const mid = r.y + r.h / 2, hit = lines.find(l => mid > l.y && mid < l.y + l.h);
      if (hit) {
        const right = Math.max(hit.x + hit.w, r.x + r.w), bottom = Math.max(hit.y + hit.h, r.y + r.h);
        hit.x = Math.min(hit.x, r.x); hit.y = Math.min(hit.y, r.y); hit.w = right - hit.x; hit.h = bottom - hit.y;
      } else lines.push({...r});
    }
    return lines.sort((a, b) => a.y - b.y);
  }

  function lineHeight(el, lines) {
    const cs = getComputedStyle(el);
    if (lines.length > 1) return (lines[lines.length - 1].y - lines[0].y) / (lines.length - 1);
    return cs.lineHeight === 'normal' ? num(cs.fontSize) * 1.3 : num(cs.lineHeight);
  }

  const alignOf = cs => {
    const a = cs.textAlign, rtl = cs.direction === 'rtl';
    return /center/.test(a) ? 'center' : a === 'right' || (a === 'end' && !rtl) ? 'right' : a === 'justify' ? 'justify' : 'left';
  };

  function contentBox(el, cs) {
    const r = rectOf(el.getBoundingClientRect());
    const l = num(cs.borderLeftWidth) + num(cs.paddingLeft), t = num(cs.borderTopWidth) + num(cs.paddingTop);
    return {x: r.x + l, y: r.y + t, w: r.w - l - num(cs.borderRightWidth) - num(cs.paddingRight),
      h: r.h - t - num(cs.borderBottomWidth) - num(cs.paddingBottom)};
  }

  function inlineBoxes(nodes) {              // 行の中の、背景つきの文字(マーカーやコード)
    for (const n of nodes) {
      if (n.nodeType !== 1 || SKIP.has(tag(n))) continue;
      const cs = getComputedStyle(n);
      if (color(cs.backgroundColor)[3] > 0.01 || num(cs.borderBottomWidth) || cs.backgroundImage !== 'none')
        for (const r of n.getClientRects()) boxOf(n, cs, rectOf(r));
      inlineBoxes(n.childNodes);
    }
  }

  function textOf(nodes, el) {
    const lines = linesOf(nodes);
    if (!lines.length) return;
    const paras = paragraphs(nodes);
    if (!paras.some(p => p.runs.length)) return;
    const holder = isInline(getComputedStyle(el)) ? el.parentElement : el;
    const cs = getComputedStyle(holder), box = contentBox(holder, cs);
    inlineBoxes(nodes);
    const lh = lineHeight(el, lines), x = Math.min(...lines.map(l => l.x)), right = Math.max(...lines.map(l => l.x + l.w));
    const align = alignOf(cs), flex = /flex|grid/.test(cs.display);
    const top = lines[0].y + lines[0].h / 2 - lh / 2;
    // 揃えの基準になる幅。中央・右揃えは入れ物の幅、左揃えは文字の左端から
    let left = align === 'left' || align === 'justify' ? x : Math.min(box.x, x);
    let end = Math.max(box.x + box.w, right);
    if (flex || end - left > 4000) { left = x; end = right; }
    if (cs.writingMode !== 'horizontal-tb') return raster(el, true);
    const head = el.closest('h1,h2,h3');
    add(el, {t: 'text', x: left, y: top, w: end - left, h: lines.length * lh, lines: lines.length, lh, align, paras,
      solo: nodes.length === el.childNodes.length, head: head ? num(head.tagName[1]) : 0, inkw: right - x, inkx: x});
  }

  // 箇条書き。中身が文字だけなら、1つの枠の箇条書きにまとめる
  function listOf(el) {
    const paras = [];
    const visit = (list, level) => {
      for (const li of list.children) {
        if (tag(li) !== 'LI') return false;
        const cs = getComputedStyle(li);
        if (cs.display !== 'list-item' || cs.listStyleType === 'none' || cs.listStyleImage !== 'none' || li.querySelector(':scope > [data-hp-pseudo]')) return false;
        if (color(cs.backgroundColor)[3] > 0.01 || cs.backgroundImage !== 'none' || num(cs.borderBottomWidth) || num(cs.borderTopWidth) || num(cs.borderLeftWidth)) return false;
        let nodes = [...li.childNodes].filter(n => n.nodeType !== 3 || n.data.trim() || true);
        const nested = nodes.filter(n => n.nodeType === 1 && /^(UL|OL)$/.test(tag(n)));
        nodes = nodes.filter(n => !nested.includes(n));
        const only = nodes.filter(n => n.nodeType === 1);
        if (only.length === 1 && tag(only[0]) === 'P' && nodes.every(n => n === only[0] || n.nodeType !== 3 || !n.data.trim())) nodes = [...only[0].childNodes];
        if (!nodes.every(plainInline)) return false;
        const lines = linesOf(nodes);
        if (lines.length) {
          const lh = lineHeight(li, lines), ps = paragraphs(nodes);
          const runs = [];
          ps.forEach((p, i) => { if (i) runs.push({br: 1}); runs.push(...p.runs); });
          paras.push({runs, level, lh, n: lines.length, y: lines[0].y + lines[0].h / 2 - lh / 2, x: Math.min(...lines.map(l => l.x)),
            right: contentBox(li, cs).x + contentBox(li, cs).w, bullet: cs.listStyleType, start: tag(list) === 'OL' ? list.start || 1 : 0,
            size: num(cs.fontSize), li});
        }
        for (const sub of nested) if (!visit(sub, level + 1)) return false;
      }
      return true;
    };
    if (!visit(el, 0) || !paras.length) return false;
    if (paras.some((p, i) => i && p.y < paras[i - 1].y + 1)) return false;        // 段組みの箇条書き
    const hang = p => p.size * (p.start ? 1.6 : 1.15);
    const left = Math.min(...paras.map(p => p.x - hang(p))), right = Math.max(...paras.map(p => p.right));
    const last = paras[paras.length - 1];
    paras.forEach((p, i) => {
      const q = paras[i - 1];
      p.before = q ? Math.max(0, p.y - (q.y + q.n * q.lh)) : 0;
      p.margin = p.x - left;
      p.hang = hang(p);
      inlineBoxes([...p.li.childNodes].filter(n => n.nodeType === 1 && !/^(UL|OL|P)$/.test(tag(n))));
      delete p.li;
    });
    add(el, {t: 'text', list: 1, x: left, y: paras[0].y, w: right - left, h: last.y + last.n * last.lh - paras[0].y,
      lines: paras.reduce((a, p) => a + p.n, 0), lh: paras[0].lh, align: 'left', paras, head: 0, inkw: right - left});
    return true;
  }

  function tableOf(el) {
    const rows = [...el.rows].filter(r => getComputedStyle(r).display !== 'none' && r.cells.length);
    if (!rows.length || el.querySelector('table')) return false;
    const grid = [], cells = [], xs = new Set();
    rows.forEach((row, r) => {
      grid[r] = grid[r] || [];
      let c = 0;
      for (const td of row.cells) {
        while (grid[r][c]) c++;
        const cs = getComputedStyle(td), rs = Math.min(td.rowSpan || 1, rows.length - r), span = td.colSpan || 1;
        for (let a = 0; a < rs; a++) for (let b = 0; b < span; b++) (grid[r + a] = grid[r + a] || [])[c + b] = 1;
        let fill = [0, 0, 0, 0];
        for (let e = td; e && el.contains(e); e = e.parentElement) {
          const g = getComputedStyle(e), k = gradient(g.backgroundImage, 100, 100);
          fill = k ? k.stops[0][1] : color(g.backgroundColor);
          if (fill[3] > 0.01) { fill = fade(fill, opacityOf(e)); break; }
        }
        const rect = rectOf(td.getBoundingClientRect());
        const blocks = [];
        const collect = n => {                                   // ブロックごとに段落を分ける
          let group = [];
          const flush = () => { if (group.length) { const p = paragraphs(group).filter(q => q.runs.length); blocks.push(...p); group = []; } };
          for (const k of n.childNodes) {
            if (plainInline(k)) { group.push(k); continue; }
            flush();
            if (RASTER.has(tag(k)) || isIcon(k, getComputedStyle(k))) { raster(k, true); continue; }
            if (hidden(k, getComputedStyle(k))) continue;
            collect(k);
          }
          flush();
        };
        collect(td);
        const edge = s => ({w: cs['border' + s + 'Style'] === 'none' ? 0 : num(cs['border' + s + 'Width']), c: color(cs['border' + s + 'Color'])});
        const under = getComputedStyle(row);
        const bottom = edge('Bottom');
        if (!bottom.w && under.borderBottomStyle !== 'none' && num(under.borderBottomWidth)) { bottom.w = num(under.borderBottomWidth); bottom.c = color(under.borderBottomColor); }
        cells.push({r, c, rs, cs: span, fill, paras: blocks, align: alignOf(cs), valign: cs.verticalAlign, x: rect.x, right: rect.x + rect.w,
          pad: ['Top', 'Right', 'Bottom', 'Left'].map(s => num(cs['padding' + s])), lh: cs.lineHeight === 'normal' ? 0 : num(cs.lineHeight),
          edges: [edge('Top'), edge('Right'), bottom, edge('Left')]});
        c += span;
      }
    });
    const n = Math.max(...grid.map(g => g.length));
    const widths = Array(n).fill(0);
    cells.filter(c => c.cs === 1).forEach(c => widths[c.c] = Math.max(widths[c.c], c.right - c.x));
    const box = rectOf(el.getBoundingClientRect());
    const missing = widths.filter(w => !w).length;
    if (missing) { const rest = Math.max(0, box.w - widths.reduce((a, b) => a + b, 0)) / missing; widths.forEach((w, i) => { if (!w) widths[i] = rest || 10; }); }
    const heights = rows.map(r => r.getBoundingClientRect().height);
    const first = rectOf(rows[0].getBoundingClientRect());
    if (el.caption) walk(el.caption);
    add(el, {t: 'table', x: first.x, y: first.y, w: widths.reduce((a, b) => a + b, 0), h: heights.reduce((a, b) => a + b, 0), widths, heights, cells});
    return true;
  }

  function chartOf(el) {                      // Chart.js の棒・折れ線・円は、数字を取り出して編集できるグラフにする
    try {
      const ch = window.Chart && window.Chart.getChart && window.Chart.getChart(el);
      if (!ch) return false;
      const type = ch.config.type;
      if (!['bar', 'line', 'pie', 'doughnut'].includes(type)) return false;
      const labels = (ch.data.labels || []).map(l => Array.isArray(l) ? l.join(' ') : String(l));
      const sets = ch.data.datasets.map(d => ({name: String(d.label || ''), type: d.type || type,
        data: d.data.map(v => v !== null && typeof v === 'object' ? NaN : v === null ? null : Number(v)),
        colors: [].concat(d.backgroundColor || d.borderColor || []).map(c => typeof c === 'string' ? color(c) : null),
        line: typeof d.borderColor === 'string' ? color(d.borderColor) : null}));
      if (!labels.length || !sets.length || sets.some(s => s.type !== type || s.data.some(v => Number.isNaN(v)))) return false;
      const o = ch.options || {}, title = o.plugins && o.plugins.title;
      const legend = o.plugins && o.plugins.legend;
      const scales = o.scales || {}, stacked = Object.keys(scales).some(k => scales[k] && scales[k].stacked);
      const num1 = v => typeof v === 'number' ? v : null;
      const axis = o.indexAxis === 'y' ? scales.x : scales.y;
      add(el, {t: 'chart', ...rectOf(el.getBoundingClientRect()), kind: type, horizontal: o.indexAxis === 'y', stacked, labels, sets,
        title: title && title.display ? [].concat(title.text || '').join(' ') : '', legend: !legend || legend.display !== false,
        min: axis ? num1(axis.min) : null, max: axis ? num1(axis.max) : null});
      return true;
    } catch (e) { return false; }
  }

  function walk(el) {
    if (SKIP.has(tag(el))) return;
    const cs = getComputedStyle(el);
    if (hidden(el, cs)) return;
    if (tag(el) === 'CANVAS' && chartOf(el)) return;
    if (RASTER.has(tag(el)) || (isIcon(el, cs) && el.textContent.trim())) {
      raster(el, true);
      return;
    }
    const m = cs.transform.match(/^matrix\(([^)]+)\)$/);
    if (cs.transform !== 'none' && (!m || Math.abs(num(m[1].split(',')[1])) > 0.01)) { raster(el, true); return; }     // 傾いた要素
    if (!isInline(cs)) boxOf(el, cs, rectOf(el.getBoundingClientRect()));
    if (tag(el) === 'TABLE' && tableOf(el)) return;
    if (/^(UL|OL)$/.test(tag(el)) && listOf(el)) return;
    if (tag(el) === 'LI' && cs.display === 'list-item' && cs.listStyleType !== 'none') markerOf(el, cs);
    let group = [];
    const flush = () => { if (group.length) textOf(group, el); group = []; };
    for (const n of el.childNodes) {
      if (plainInline(n)) { group.push(n); continue; }
      flush();
      if (n.nodeType === 1) walk(n);
    }
    flush();
  }

  function markerOf(li, cs) {                 // まとめられない箇条書きの、行頭の印
    const lines = linesOf([li]);
    if (!lines.length) return;
    const size = num(cs.fontSize), l = lines[0], list = li.parentElement;
    const mark = tag(list) === 'OL' ? ((list.start || 1) + [...list.children].indexOf(li)) + '.' : '•';
    const st = runStyle(li);
    add(li, {t: 'text', x: l.x - size * 1.5, y: l.y + l.h / 2 - size * 0.7, w: size * 1.2, h: size * 1.4, lines: 1, lh: size * 1.4,
      align: 'right', paras: [{runs: [{...st, text: mark}]}], head: 0, inkw: size, inkx: l.x - size * 1.3});
  }

  // ::before / ::after は位置を読めないので、本物の要素に置き換える
  function pseudo(root) {
    const all = [...root.querySelectorAll('*')].filter(e => !SKIP.has(tag(e)) && !e.closest('svg') && !RASTER.has(tag(e)) && !e.dataset.hpPseudo);
    const jobs = [];
    for (const el of all) for (const which of ['::before', '::after']) {
      const cs = getComputedStyle(el, which);
      if (!cs.content || cs.content === 'none' || cs.content === 'normal' || cs.display === 'none') continue;
      const m = cs.content.match(/^"((?:[^"\\]|\\.)*)"/);
      if (!m && !cs.content.startsWith('counter')) continue;
      let css = '';
      for (const p of cs) if (p !== 'content') css += p + ':' + cs.getPropertyValue(p) + ';';
      jobs.push([el, which, css, m ? m[1].replace(/\\(.)/g, '$1') : null]);
    }
    const count = new Map();
    for (const [el, which, css, text] of jobs) {
      const s = document.createElement('span');
      s.dataset.hpPseudo = '1';
      s.style.cssText = css;
      if (text === null) {                    // counter() は読めないので、同じ親の中で数える
        const n = (count.get(el.parentElement) || 0) + 1;
        count.set(el.parentElement, n);
        s.textContent = String(n);
      } else s.textContent = text;
      el.classList.add(which === '::before' ? 'hp-nb' : 'hp-na');
      which === '::before' ? el.prepend(s) : el.append(s);
    }
  }

  const visibleSize = el => { const r = el.getBoundingClientRect(), cs = getComputedStyle(el); return r.width > 5 && r.height > 5 && cs.visibility !== 'hidden' && num(cs.opacity) > 0.05; };
  const outer = list => list.filter(e => !list.some(o => o !== e && o.contains(e)));

  function findSlides() {
    let list = [...document.querySelectorAll('.reveal .slides > section')];
    if (list.length) return list;
    const named = [...document.querySelectorAll('div,section,article,li,main')].filter(e =>
      [...e.classList].some(c => /^((ppt|deck|swiper|page)-?)?slide([-_]?\d+)?$|^(page|sheet)([-_]?\d+)?$|^carousel-item$/i.test(c)));
    list = outer(named).filter(e => !visibleSize(e) || e.getBoundingClientRect().width > innerWidth * 0.35);
    if (list.length) return list;
    list = outer([...document.querySelectorAll('section,article')]);
    if (list.length > 1 && list.every(e => { const r = e.getBoundingClientRect(); return !visibleSize(e) || (r.width > innerWidth * 0.5 && r.height > innerHeight * 0.75); })) return list;
    return [];
  }

  H.prepare = () => {
    const st = document.createElement('style');
    st.textContent = '*,*::before,*::after{transition:none!important;caret-color:transparent!important}'
      + '.hp-nb::before,.hp-na::after{content:none!important;display:none!important}html{scroll-behavior:auto!important}::-webkit-scrollbar{display:none}'
      + 'html[data-hp-shot] *{visibility:hidden!important}html[data-hp-shot] [data-hp-on],html[data-hp-shot] [data-hp-on="whole"] *{visibility:visible!important}'
      + 'html[data-hp-shot="w"]{background:#fff!important}html[data-hp-shot="b"]{background:#000!important}';
    document.head.append(st);
    document.querySelectorAll('details').forEach(d => d.open = true);
    slides = findSlides();
    const shown = slides.filter(visibleSize), off = slides.filter(s => !shown.includes(s));
    if (shown.length && off.length) {         // 「表示中」を表すクラス(active など)を見つける
      extra = [...shown[0].classList].filter(c => /active|current|show|visible|present|selected|^on$|^open$/i.test(c) && off.every(o => !o.classList.contains(c)));
      shownDisplay = getComputedStyle(shown[0]).display;
    } else if (shown.length) shownDisplay = '';
    return JSON.stringify({slides: slides.length, title: document.title || ''});
  };

  function settle() {
    for (const a of document.getAnimations()) { try { a.finish(); } catch (e) { a.cancel(); } }
  }

  H.show = i => {
    if (!slides.length) return;
    slides.forEach((s, j) => {
      if (j !== i) { s.style.setProperty('display', 'none', 'important'); s.classList.remove(...extra); return; }
      s.style.removeProperty('display');
      s.classList.add(...extra);
      s.removeAttribute('hidden');
      if (getComputedStyle(s).display === 'none') s.style.setProperty('display', shownDisplay || 'block', 'important');
      s.style.visibility = 'visible';          // important を付けると、shot で隠せなくなる
      for (const [k, v] of [['opacity', '1'], ['transform', 'none']]) s.style.setProperty(k, v, 'important');
      for (let e = s.parentElement; e; e = e.parentElement) {
        if (getComputedStyle(e).transform !== 'none') e.style.setProperty('transform', 'none', 'important');
        if (getComputedStyle(e).display === 'none') e.style.setProperty('display', 'block', 'important');
      }
    });
    settle();
  };

  function reveal(root) {                     // 後から現れる演出で、まだ透明な文字を出す
    for (const e of root.querySelectorAll('*')) {
      const cs = getComputedStyle(e);
      if (num(cs.opacity) < 0.05 && cs.display !== 'none' && !/absolute|fixed/.test(cs.position) && (e.textContent.trim() || e.querySelector('img,svg,canvas'))) {
        e.style.setProperty('opacity', '1', 'important');
        e.style.visibility = 'visible';
        e.style.setProperty('transform', 'none', 'important');
      }
    }
  }

  H.extract = i => {
    const root = slides.length ? slides[i] : document.body;
    settle();
    reveal(root);
    pseudo(root);
    items = [];
    scrollTo(0, 0);
    origin = {x: 0, y: 0};
    const r = rectOf(root.getBoundingClientRect());
    const doc = !slides.length;
    const w = doc ? innerWidth : r.w, h = doc ? Math.max(document.documentElement.scrollHeight, r.y + r.h) : Math.max(r.h, 1);
    origin = doc ? {x: 0, y: 0} : {x: r.x, y: r.y};
    let bg = null;
    for (let e = root; e; e = e.parentElement) {
      const cs = getComputedStyle(e), c = color(cs.backgroundColor), g = cs.backgroundImage !== 'none' ? gradient(cs.backgroundImage, w, h) : null;
      if (cs.backgroundImage !== 'none' && !g && e === root) break;            // 画像の背景は、下の walk が画像として置く
      if (c[3] > 0.01 || g) { bg = {fill: c, grad: g}; if (e === root) { root.style.setProperty('background', 'none', 'important'); root.style.setProperty('box-shadow', 'none', 'important'); } break; }
    }
    walk(root);
    if (!doc) root.style.setProperty('background', '');
    const out = {doc, w, h, bg, items, label: (root.querySelector && (root.querySelector('h1,h2,h3') || {}).textContent || '').trim()};
    return JSON.stringify(out);
  };

  H.shot = (id, whole, tone) => {             // 1つの要素だけを見せる。戻り値は画面の中の位置
    const root = document.documentElement;
    document.querySelectorAll('[data-hp-on]').forEach(e => e.removeAttribute('data-hp-on'));
    if (!id) { delete root.dataset.hpShot; return ''; }
    const el = document.querySelector(`[data-hp-id="${id}"]`);
    el.dataset.hpOn = whole ? 'whole' : 'self';
    root.dataset.hpShot = tone;
    el.scrollIntoView({block: 'center', inline: 'center'});
    const r = el.getBoundingClientRect();
    return JSON.stringify({x: r.left, y: r.top, w: r.width, h: r.height});
  };
  H.move = (id, dx, dy) => {                  // 画面より大きい要素を、ずらしながら撮る
    const el = document.querySelector(`[data-hp-id="${id}"]`), a = el.getBoundingClientRect();
    scrollBy(a.left + dx, a.top + dy);
    const r = el.getBoundingClientRect();
    return JSON.stringify({x: r.left, y: r.top, w: r.width, h: r.height});
  };
  window.__hp = H;
})();
