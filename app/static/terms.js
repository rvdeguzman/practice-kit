'use strict';

window.practice ||= {};
window.practice.terms = (() => {
  const skip = 'a, code, pre, input, textarea, select, script, style, [contenteditable], .katex, .term-trigger, .term-popover';
  const compiled = new WeakMap();
  let popup;
  let active;
  let closeTimer;

  const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  function patterns(terms) {
    if (!compiled.has(terms)) {
      const words = new Map();
      for (const term of terms) for (const word of term.words) words.set(word.toLocaleLowerCase(), term);
      const phrases = [...words.keys()].sort((a, b) => b.length - a.length);
      compiled.set(terms, {
        words,
        regex: phrases.length ? new RegExp(`(?<![\\p{L}\\p{N}_])(?:${phrases.map(escape).join('|')})(?![\\p{L}\\p{N}_])`, 'giu') : null,
      });
    }
    return compiled.get(terms);
  }

  // A bare letter is a symbol, not a letter inside a TeX command or a different symbol.
  function containsTex(text, pattern) {
    let index = text.indexOf(pattern);
    while (index !== -1) {
      const before = text[index - 1] || '';
      const after = text[index + pattern.length] || '';
      if ((!/^[A-Za-z]/.test(pattern) || !/[A-Za-z\\]/.test(before))
          && (!/[A-Za-z]$/.test(pattern) || !/[A-Za-z_]/.test(after))) return true;
      index = text.indexOf(pattern, index + 1);
    }
    return false;
  }

  function close() {
    clearTimeout(closeTimer);
    if (!active) return;
    active.setAttribute('aria-expanded', 'false');
    active.removeAttribute('aria-controls');
    active = null;
    popup.hidden = true;
  }

  function position() {
    if (!active?.isConnected) return close();
    const anchor = active.getBoundingClientRect();
    const gap = 8;
    const { offsetLeft, offsetTop, width, height } = window.visualViewport;
    popup.style.maxWidth = `${width - 2 * gap}px`;
    popup.style.maxHeight = `${Math.min(540, height - 2 * gap)}px`;
    const box = popup.getBoundingClientRect();
    const right = offsetLeft + width - gap;
    const bottom = offsetTop + height - gap;
    popup.style.left = `${Math.max(offsetLeft + gap, Math.min(anchor.left, right - box.width))}px`;
    const below = anchor.bottom + gap;
    popup.style.top = `${Math.max(offsetTop + gap, below + box.height <= bottom ? below : anchor.top - box.height - gap)}px`;
  }

  function ensurePopup() {
    if (popup) return;
    popup = document.createElement('aside');
    popup.id = 'term-popover';
    popup.className = 'term-popover';
    popup.setAttribute('role', 'dialog');
    popup.setAttribute('aria-label', 'Term reference');
    popup.hidden = true;
    document.body.append(popup);
    popup.addEventListener('pointerenter', () => clearTimeout(closeTimer));
    popup.addEventListener('pointerleave', deferClose);
    popup.addEventListener('focusout', (event) => {
      if (!popup.contains(event.relatedTarget) && event.relatedTarget !== active) close();
    });
    document.addEventListener('pointerdown', (event) => {
      if (active && !active.contains(event.target) && !popup.contains(event.target)) close();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && active) {
        event.preventDefault();
        event.stopImmediatePropagation();
        close();
      }
    }, true);
    window.addEventListener('resize', close);
    document.addEventListener('scroll', (event) => {
      if (active && !popup.contains(event.target)) close();
    }, true);
  }

  function deferClose() {
    if (!active) return;
    clearTimeout(closeTimer);
    closeTimer = setTimeout(() => {
      if (!active?.matches(':focus') && !popup.contains(document.activeElement)) close();
    }, 160);
  }

  function show(trigger, terms, render) {
    ensurePopup();
    clearTimeout(closeTimer);
    if (active === trigger) return;
    close();
    active = trigger;
    const dismiss = document.createElement('button');
    dismiss.type = 'button';
    dismiss.className = 'term-close';
    dismiss.textContent = 'Close';
    dismiss.addEventListener('click', () => {
      const previous = active;
      previous?.focus();
      close();
    });
    popup.replaceChildren(dismiss);
    for (const term of terms) {
      const entry = document.createElement('section');
      const title = document.createElement('h3');
      const meaning = document.createElement('div');
      const how = document.createElement('div');
      const source = document.createElement('p');
      const method = document.createElement('h4');
      method.textContent = 'How to use it';
      source.className = 'term-source';
      source.textContent = term.source;
      entry.append(title, meaning);
      if (term.figure) {
        const example = document.createElement('h4');
        example.textContent = 'Example';
        entry.append(example, window.practice.figure(term.figure));
      }
      entry.append(method, how, source);
      popup.append(entry);
      render(title, `${term.name}${term.symbol ? ` · $${term.symbol}$` : ''}`, { inline: true });
      render(meaning, term.meaning);
      render(how, term.how);
    }
    trigger.setAttribute('aria-expanded', 'true');
    trigger.setAttribute('aria-controls', popup.id);
    popup.hidden = false;
    popup.scrollTop = 0;
    position();
  }

  function bind(trigger, terms, render) {
    trigger.classList.add('term-trigger');
    trigger.tabIndex = 0;
    trigger.setAttribute('role', 'button');
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-label', `Explain ${terms.map((term) => term.name).join(', ')}`);
    trigger.addEventListener('pointerenter', (event) => {
      if (event.pointerType !== 'touch') show(trigger, terms, render);
    });
    trigger.addEventListener('pointerleave', deferClose);
    trigger.addEventListener('focus', () => show(trigger, terms, render));
    trigger.addEventListener('blur', (event) => {
      if (!popup?.contains(event.relatedTarget)) close();
    });
    trigger.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      show(trigger, terms, render);
    });
    trigger.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        event.stopPropagation();
        show(trigger, terms, render);
      }
    });
  }

  function decorate(element, terms, render) {
    if (!terms.length || element.closest('.term-popover, #composer, [contenteditable]')) return;
    const { words, regex } = patterns(terms);
    const seen = new Set([...element.querySelectorAll('[data-term]')].map((node) => node.dataset.term));
    if (regex) {
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT, {
        acceptNode: (node) => node.parentElement.closest(skip) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
      });
      const nodes = [];
      while (walker.nextNode()) nodes.push(walker.currentNode);
      for (const node of nodes) {
        const fragment = document.createDocumentFragment();
        let end = 0;
        for (const match of node.textContent.matchAll(regex)) {
          const term = words.get(match[0].toLocaleLowerCase());
          if (!term || seen.has(term.id)) continue;
          seen.add(term.id);
          fragment.append(document.createTextNode(node.textContent.slice(end, match.index)));
          const trigger = document.createElement('span');
          trigger.dataset.term = term.id;
          trigger.textContent = match[0];
          bind(trigger, [term], render);
          fragment.append(trigger);
          end = match.index + match[0].length;
        }
        if (end) {
          fragment.append(document.createTextNode(node.textContent.slice(end)));
          node.replaceWith(fragment);
        }
      }
    }
    for (const math of element.querySelectorAll('.katex:not(.term-trigger)')) {
      if (math.closest('a, code, pre, [contenteditable], .term-trigger, .term-popover')) continue;
      const tex = math.querySelector('annotation[encoding="application/x-tex"]')?.textContent || '';
      const matches = terms.filter((term) => term.tex.some((pattern) => containsTex(tex, pattern)));
      if (matches.length) {
        math.classList.add('term-math');
        bind(math, matches, render);
      }
    }
  }

  return { decorate };
})();
