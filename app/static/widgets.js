'use strict';

(() => {
  const practice = window.practice = Object.assign(window.practice ?? {}, { widgets: Object.create(null), explorers: [] });
  const NS = 'http://www.w3.org/2000/svg';
  function svg(tag, attrs = {}, ...children) {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs)) if (value != null) node.setAttribute(key, value);
    node.append(...children.flat().map((child) => typeof child === 'string' ? document.createTextNode(child) : child));
    return node;
  }
  function scale(min, max, start, end) {
    const map = (value) => start + (value - min) * (end - start) / (max - min);
    map.invert = (pixel) => min + (pixel - start) * (max - min) / (end - start);
    return map;
  }
  function snap(value, min, max, step = 1) {
    return Number(Math.max(min, Math.min(max, min + Math.round((value - min) / step) * step)).toPrecision(12));
  }
  function ticks(min, max, values) {
    if (Array.isArray(values)) return values;
    const count = typeof values === 'number' ? Math.max(1, Math.min(20, values)) : 5;
    return Array.from({ length: count + 1 }, (_, i) => Number((min + (max - min) * i / count).toPrecision(8)));
  }
  function axis(root, spec = {}) {
    const left = 58, right = 600, top = 28, bottom = spec.bottom ?? 254;
    const x = scale(spec.x_min ?? 0, spec.x_max ?? 10, left, right);
    const y = scale(spec.y_min ?? 0, spec.y_max ?? 10, bottom, top);
    const layer = svg('g', { class: 'widget-axis', 'aria-hidden': 'true' });
    layer.append(svg('line', { x1: left, x2: right, y1: bottom, y2: bottom }));
    for (const value of ticks(spec.x_min ?? 0, spec.x_max ?? 10, spec.x_ticks)) {
      layer.append(svg('line', { x1: x(value), x2: x(value), y1: bottom, y2: bottom + 6 }),
        svg('text', { x: x(value), y: bottom + 23, 'text-anchor': 'middle' }, String(value)));
    }
    if (spec.y_axis !== false) {
      layer.append(svg('line', { x1: left, x2: left, y1: top, y2: bottom }));
      for (const value of ticks(spec.y_min ?? 0, spec.y_max ?? 10, spec.y_ticks)) {
        layer.append(svg('line', { class: 'widget-gridline', x1: left, x2: right, y1: y(value), y2: y(value) }),
          svg('text', { x: left - 10, y: y(value) + 4, 'text-anchor': 'end' }, String(value)));
      }
    }
    if (spec.x_label) layer.append(svg('text', { x: (left + right) / 2, y: bottom + 49, 'text-anchor': 'middle' }, spec.x_label));
    if (spec.y_label) layer.append(svg('text', { transform: `translate(15 ${(top + bottom) / 2}) rotate(-90)`, 'text-anchor': 'middle' }, spec.y_label));
    root.append(layer);
    return { x, y, left, right, top, bottom };
  }
  // Pointer capture keeps dragging smooth even when a finger leaves the visible handle.
  function drag(node, { root, scale: map, orientation = 'y', min, max, step = 1, get, set, label }) {
    node.setAttribute('tabindex', '0');
    node.setAttribute('role', 'slider');
    node.setAttribute('aria-label', label);
    node.setAttribute('aria-valuemin', min);
    node.setAttribute('aria-valuemax', max);
    node.setAttribute('aria-orientation', orientation === 'x' ? 'horizontal' : 'vertical');
    let pointer = null;
    const update = (event) => {
      const matrix = root.getScreenCTM();
      if (!matrix) return;
      const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
      set(snap(map.invert(orientation === 'x' ? point.x : point.y), min, max, step));
    };
    node.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      pointer = event.pointerId;
      node.setPointerCapture(pointer);
      node.focus();
      update(event);
    });
    node.addEventListener('pointermove', (event) => { if (pointer === event.pointerId) update(event); });
    const end = () => { pointer = null; };
    node.addEventListener('pointerup', end);
    node.addEventListener('pointercancel', end);
    node.addEventListener('lostpointercapture', end);
    node.addEventListener('keydown', (event) => {
      let value;
      if (['ArrowRight', 'ArrowUp'].includes(event.key)) value = get() + step;
      else if (['ArrowLeft', 'ArrowDown'].includes(event.key)) value = get() - step;
      else if (event.key === 'Home') value = min;
      else if (event.key === 'End') value = max;
      else return;
      event.preventDefault();
      set(snap(value, min, max, step));
    });
  }
  Object.assign(practice, { svg, scale, snap, axis, drag });

  practice.figures = Object.create(null);
  practice.figure = (spec) => {
    const draw = practice.figures[spec.type];
    if (!draw) return practice.h('p', {}, spec.alt);
    const chart = draw(spec);
    chart.classList.add('practice-figure');
    chart.setAttribute('role', 'img');
    chart.setAttribute('aria-label', spec.alt);
    return chart;
  };

  practice.widgets.table = (spec) => {
    const { h } = practice;
    const body = h('tbody');
    let rows = [];
    const table = h('table', { class: 'widget-table' }, h('thead', {}, h('tr', {},
      spec.row_labels ? h('th', { scope: 'col' }, 'Row') : null,
      spec.columns.map((column) => h('th', { scope: 'col' }, column)),
      spec.add_rows ? h('th', { scope: 'col' }, '') : null)), body);
    const element = h('div', { class: 'answer-widget table-widget' });
    const paint = () => {
      body.replaceChildren(...rows.map((row, i) => h('tr', {},
        spec.row_labels ? h('th', { scope: 'row' }, spec.row_labels[i] ?? String(i + 1)) : null,
        row.map((input) => h('td', {}, input)),
        spec.add_rows ? h('td', {}, h('button', {
          type: 'button', class: 'ghost', 'aria-label': `Remove row ${i + 1}`, disabled: row.some((input) => input.readOnly),
          onclick: () => { rows.splice(i, 1); paint(); },
        }, '−')) : null)));
      rows.forEach((row, i) => row.forEach((input, j) => { input.setAttribute('aria-label', `${spec.row_labels?.[i] ?? `Row ${i + 1}`}, ${spec.columns[j]}`); }));
    };
    const makeRow = (given = []) => spec.columns.map((_, j) => h('input', {
      type: 'text', inputMode: 'decimal', autocomplete: 'off', spellcheck: false,
      value: given[j] ?? '', readOnly: given[j] != null,
      oninput: (event) => { event.target.classList.remove('widget-wrong'); event.target.removeAttribute('aria-invalid'); },
    }));
    const reset = () => {
      rows = Array.from({ length: spec.rows }, (_, i) => makeRow(spec.given[i]));
      paint();
    };
    element.append(h('div', { class: 'widget-table-scroll' }, table));
    if (spec.add_rows) element.append(h('button', { type: 'button', onclick: () => { rows.push(makeRow()); paint(); } }, 'Add row'));
    reset();
    return {
      element, reset,
      read: () => rows.length ? '[' + rows.map((row) => '[' + row.map((input) => input.value.trim()).join(',') + ']').join(',') + ']' : '[]',
      mark: (marks) => rows.flat().forEach((input, i) => {
        input.classList.toggle('widget-wrong', marks.includes(i));
        input.setAttribute('aria-invalid', String(marks.includes(i)));
      }),
    };
  };

  // Each graphical answer has the same accessible numeric controls and owns one values array.
  function graphical(spec, field, type) {
    const { h } = practice;
    const horizontal = type === 'numberline';
    const min = horizontal ? spec.min : (type === 'bars' ? spec.min ?? 0 : spec.y_min ?? 0);
    const max = horizontal ? spec.max : (type === 'bars' ? spec.max : spec.y_max);
    const step = spec.step ?? 1;
    const handles = (type === 'bars' ? spec.labels.map((label, i) => ({ label, initial: spec.initial?.[i] })) : spec.handles)
      .map((handle, i) => ({ ...handle, label: handle.label ?? `Handle ${i + 1}` }));
    const initial = handles.map((handle, i) => snap(handle.initial ??
      (horizontal ? min + (max - min) * (i + 1) / (handles.length + 1) : min), min, max, step));
    const values = [...initial];
    const height = horizontal ? Math.max(180, 90 + handles.length * 32) : 320;
    const root = svg('svg', { viewBox: `0 0 640 ${height}`, class: 'widget-graph', role: 'group', 'aria-label': field.label });
    const element = h('div', { class: 'answer-widget' }, root);
    const axes = axis(root, horizontal ? {
      x_min: min, x_max: max, x_ticks: spec.ticks, y_axis: false, bottom: height - 56, x_label: spec.axis_label,
    } : {
      ...spec, x_min: type === 'bars' ? 0 : spec.x_min ?? 0,
      x_max: type === 'bars' ? handles.length : spec.x_max,
      x_ticks: type === 'bars' ? [] : spec.x_ticks,
      y_min: min, y_max: max,
    });
    const drawing = svg('g', { class: 'widget-drawing', 'aria-hidden': 'true' });
    root.append(drawing);
    if (type === 'plot') for (const [x, y] of spec.points ?? []) drawing.append(svg('circle', { class: 'widget-point', cx: axes.x(x), cy: axes.y(y), r: 4 }));
    let connector;
    if (horizontal && spec.draw === 'boxplot') {
      connector = svg('path', { class: 'widget-boxplot' });
      drawing.append(connector);
    } else if (type === 'plot' && spec.connect === 'line') {
      const clipId = `widget-clip-${++graphical.nextId}`;
      root.append(svg('defs', {}, svg('clipPath', { id: clipId }, svg('rect', {
        x: axes.left, y: axes.top, width: axes.right - axes.left, height: axes.bottom - axes.top,
      }))));
      connector = svg('line', { class: 'widget-connector', 'clip-path': `url(#${clipId})` });
      drawing.append(connector);
    }
    const controls = h('div', { class: 'widget-values' });
    let toggle;
    if (type === 'bars' && spec.gaps == null) {
      toggle = h('input', { type: 'checkbox', onchange: () => paint() });
      controls.append(h('label', { class: 'widget-toggle' }, toggle, ' Bars touch (no gaps)'));
    }
    const nodes = [], inputs = [], shapes = [], labels = [];
    const paint = () => {
      values.forEach((value, i) => {
        const x = horizontal ? axes.x(value) : type === 'bars' ? axes.x(i + 0.5) : axes.x(handles[i].x);
        const y = horizontal ? 36 + i * 32 : axes.y(value);
        nodes[i].setAttribute('transform', `translate(${x} ${y})`);
        nodes[i].setAttribute('aria-valuenow', value);
        nodes[i].setAttribute('aria-valuetext', `${handles[i].label}: ${value}`);
        inputs[i].value = value;
        labels[i].textContent = `${handles[i].label}: ${value}`;
        labels[i].setAttribute('text-anchor', x > (axes.left + axes.right) / 2 ? 'end' : 'start');
        labels[i].setAttribute('x', x > (axes.left + axes.right) / 2 ? -14 : 14);
        if (horizontal) {
          shapes[i].setAttribute('d', `M ${x} ${y + 8} V ${axes.bottom}`);
        } else if (type === 'bars') {
          const width = (axes.right - axes.left) / handles.length * (toggle?.checked || spec.gaps === false ? 1 : 0.72);
          const baseline = axes.y(Math.max(min, Math.min(max, 0)));
          for (const [key, val] of Object.entries({ x: x - width / 2, y: Math.min(y, baseline), width, height: Math.abs(baseline - y) })) shapes[i].setAttribute(key, val);
        }
      });
      if (horizontal && connector && values.length === 5) {
        const [a, b, c, d, e] = values.map(axes.x), y = axes.bottom - 14;
        connector.setAttribute('d', `M ${a} ${y - 10} V ${y + 10} M ${a} ${y} H ${b} M ${b} ${y - 10} H ${d} V ${y + 10} H ${b} Z M ${c} ${y - 10} V ${y + 10} M ${d} ${y} H ${e} M ${e} ${y - 10} V ${y + 10}`);
      }
      if (!horizontal && connector && values.length === 2) {
        const slope = (values[1] - values[0]) / (handles[1].x - handles[0].x);
        const yAt = (x) => axes.y(values[0] + slope * (x - handles[0].x));
        connector.setAttribute('x1', axes.left); connector.setAttribute('x2', axes.right);
        connector.setAttribute('y1', yAt(spec.x_min ?? 0)); connector.setAttribute('y2', yAt(spec.x_max));
      }
    };
    handles.forEach((handle, i) => {
      const label = handle.label;
      const node = svg('g', { class: 'widget-handle' }, svg('circle', { class: 'widget-hit', r: 22 }), svg('circle', { class: 'widget-knob', r: 8 }));
      const caption = svg('text', { x: 14, y: -10, class: 'widget-caption' });
      node.append(caption);
      labels.push(caption);
      nodes.push(node);
      const set = (value) => {
        values[i] = value;
        node.classList.remove('widget-wrong'); node.setAttribute('aria-invalid', 'false');
        if (type === 'bars') shapes[i].classList.remove('widget-wrong');
        inputs[i].classList.remove('widget-wrong'); inputs[i].setAttribute('aria-invalid', 'false');
        paint();
        element.dispatchEvent(new Event('input', { bubbles: true }));
      };
      const input = h('input', { type: 'number', min, max, step, value: values[i], 'aria-label': label,
        onchange: () => {
          if (input.value !== '' && Number.isFinite(input.valueAsNumber)) set(snap(input.valueAsNumber, min, max, step));
          else paint();
        },
      });
      inputs.push(input);
      controls.append(h('label', {}, h('span', {}, label), input));
      drag(node, { root, scale: horizontal ? axes.x : axes.y, orientation: horizontal ? 'x' : 'y', min, max, step, label, get: () => values[i], set });
      if (horizontal) {
        const line = svg('path', { class: 'widget-guide' });
        shapes.push(line); drawing.append(line);
      } else if (type === 'bars') {
        const bar = svg('rect', { class: 'widget-bar' });
        shapes.push(bar); drawing.append(bar);
        drawing.append(svg('text', { x: axes.x(i + 0.5), y: axes.bottom + 23, 'text-anchor': 'middle', class: 'widget-category' }, label));
      }
      root.append(node);
    });
    element.append(h('p', { class: 'hint' }, 'Drag the handles, use arrow keys, or enter values below.'), controls);
    paint();
    return {
      element,
      read: () => '(' + values.join(',') + ')',
      reset: () => {
        if (toggle) toggle.checked = false;
        values.splice(0, values.length, ...initial);
        paint();
      },
      mark: (marks) => nodes.forEach((node, i) => {
        for (const target of [node, inputs[i], ...(type === 'bars' ? [shapes[i]] : [])]) {
          target.classList.toggle('widget-wrong', marks.includes(i));
          target.setAttribute('aria-invalid', String(marks.includes(i)));
        }
      }),
    };
  }
  graphical.nextId = 0;
  for (const type of ['numberline', 'bars', 'plot']) practice.widgets[type] = (spec, field) => graphical(spec, field, type);
})();
