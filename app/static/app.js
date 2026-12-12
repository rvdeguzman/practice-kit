'use strict';

const $ = (selector, root = document) => root.querySelector(selector);

const STATUS = {
  'never': { label: 'new', title: 'Not attempted yet' },
  'passed-independent': { label: 'passed', title: 'Passed with no help' },
  'passed-helped': { label: 'passed, helped', title: 'Passed after help: redo it cold in 3 days' },
  'failed': { label: 'failed', title: 'Failed: redo it in 3 days' },
  'due-redo': { label: 'redo due', title: 'Due for a cold redo' },
};
const CANNED = { hint: 'Hint, please.', review: 'Where did I go wrong?', define: 'Cheat-sheet definitions for this question, please.' };

const state = {
  view: 'drill', // the explorer view in the sidebar
  catalog: { course: {}, topics: [], recommended: [], bank: [], skills: {}, sections: {}, playlists: [], resources: null },
  drillRecord: {}, // topic key -> {attempts, passes, independent, last}, from /api/stats
  docs: new Map(), // resource id -> doc, from catalog.resources
  chat: null, // id of the question the tutor is bound to: the last question tab that had focus
  chatReady: Promise.resolve(), // settles once the bound question's history is painted
  stream: null, // AbortController while the tutor is replying
  model: { current: null, pending: false },
};

// ---------------------------------------------------------------------------------------
// DOM, network
// ---------------------------------------------------------------------------------------

function h(tag, props = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value == null) continue;
    if (key === 'class') element.className = value;
    else if (key.startsWith('on')) element.addEventListener(key.slice(2), value);
    else if (key in element) element[key] = value;
    else element.setAttribute(key, value);
  }
  fill(element, ...children);
  return element;
}

// Replace an element's children; nested arrays are flattened and null entries skipped.
function fill(element, ...children) {
  element.replaceChildren(...children.flat().filter((child) => child != null));
}

let toastTimer = 0;
function toast(message) {
  const box = $('#toast');
  box.textContent = message;
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, 6000);
}

function request(path, body, signal) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  return fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
}

async function failure(response) {
  const data = await response.json().catch(() => ({}));
  return new Error(data.error || `The server answered ${response.status}.`);
}

async function api(path, body) {
  const response = await request(path, body);
  if (!response.ok) throw await failure(response);
  return response.json();
}

// POST (or GET without a body) answering with server-sent events: `delta`*, then an outcome.
// Resolves to { event: 'done' | 'stopped' | 'idle', data }; `error` is thrown.
async function stream(path, body, onDelta, signal) {
  const response = await request(path, body, signal);
  if (!response.ok) throw await failure(response);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    for (let cut = buffer.indexOf('\n\n'); cut >= 0; cut = buffer.indexOf('\n\n')) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      let event = '';
      let data = '';
      for (const line of block.split('\n')) {
        if (line.startsWith('event: ')) event = line.slice(7);
        else if (line.startsWith('data: ')) data += line.slice(6);
      }
      if (event === 'delta') onDelta(JSON.parse(data).text);
      else if (event === 'error') throw new Error(JSON.parse(data).message);
      else if (event) return { event, data: JSON.parse(data) };
    }
  }
  throw new Error('The connection closed before the reply finished.');
}

// ---------------------------------------------------------------------------------------
// Markdown + math
// ---------------------------------------------------------------------------------------

const MATH = /\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?!\s)(?:\\[\s\S]|[^$\\\n])+?(?<!\s)\$/g;
const DELIMITERS = [
  { left: '$$', right: '$$', display: true },
  { left: '\\[', right: '\\]', display: true },
  { left: '\\(', right: '\\)', display: false },
  { left: '$', right: '$', display: false },
];
const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const escapeHtml = (text) => text.replace(/[&<>"']/g, (char) => ESCAPES[char]);

// Raw HTML in tutor or student text is shown as text, never interpreted.
marked.use({ gfm: true, renderer: { html: (html) => escapeHtml(html) } });

// Markdown would eat the backslashes and underscores inside math, so math is lifted out
// before marked runs and put back (escaped) for KaTeX auto-render.
function renderMarkdown(element, text, { inline = false, breaks = false, terms = true } = {}) {
  const math = [];
  const guarded = text.replace(MATH, (match) => `\uE000${math.push(match) - 1}\uE001`);
  const html = inline ? marked.parseInline(guarded) : marked.parse(guarded, { breaks });
  element.innerHTML = html.replace(/\uE000(\d+)\uE001/g, (_, index) => escapeHtml(math[Number(index)]));
  for (const image of element.querySelectorAll('img')) image.remove();
  for (const link of element.querySelectorAll('a')) {
    if (/^https?:/i.test(link.getAttribute('href') || '')) {
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
    } else {
      link.removeAttribute('href');
    }
  }
  renderMathInElement(element, { delimiters: DELIMITERS, throwOnError: false });
  if (terms) window.practice.terms.decorate(element, state.catalog.glossary, renderMarkdown);
}

Object.assign(window.practice, { h, renderMarkdown });

// ---------------------------------------------------------------------------------------
// Photos
// ---------------------------------------------------------------------------------------

// Phone photos are far larger than the tutor needs: redraw as a JPEG at most 2000px on a side.
async function imageToDataUrl(file) {
  let bitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    throw new Error('This browser cannot read that image. Save it as JPEG or PNG and try again.');
  }
  const scale = Math.min(1, 2000 / Math.max(bitmap.width, bitmap.height));
  const canvas = h('canvas', { width: Math.round(bitmap.width * scale), height: Math.round(bitmap.height * scale) });
  const context = canvas.getContext('2d');
  context.fillStyle = '#fff';
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL('image/jpeg', 0.85);
}

// One optional photo: a button, a thumbnail with a remove control, and a paste handler.
function makeAttachment(thumb) {
  let dataUrl = null;
  const clear = () => {
    dataUrl = null;
    thumb.replaceChildren();
  };
  const add = async (file) => {
    try {
      dataUrl = await imageToDataUrl(file);
    } catch (error) {
      toast(error.message);
      return;
    }
    thumb.replaceChildren(
      h('img', { src: dataUrl, alt: 'Attached photo' }),
      h('button', { type: 'button', class: 'remove', title: 'Remove the photo', onclick: clear }, '×'),
    );
  };
  const input = h('input', {
    type: 'file',
    accept: 'image/*',
    hidden: true,
    onchange: () => {
      if (input.files[0]) add(input.files[0]);
      input.value = '';
    },
  });
  const button = h('button', { type: 'button', class: 'ghost', onclick: () => input.click() }, 'Attach photo');
  const onPaste = (event) => {
    const file = [...event.clipboardData.files].find((candidate) => candidate.type.startsWith('image/'));
    if (file) {
      event.preventDefault();
      add(file);
    }
  };
  return { controls: [button, input], onPaste, clear, get value() { return dataUrl; } };
}

// ---------------------------------------------------------------------------------------
// Documents: everything a tab can show, named by a URI that is also the page's #hash
//   drill/<topic>-<seed>   a generated problem       bank/<id>   a proof-bank question
//   res/<resource id>      a rendered resource: res/sheet, res/sheet/7, res/slides/14
// ---------------------------------------------------------------------------------------

const DRAG = 'text/x-practice-uri'; // drag payload: the URI of a tab or explorer item
const splitUri = (uri) => {
  const cut = uri.indexOf('/');
  return [uri.slice(0, cut), uri.slice(cut + 1)];
};
const bankUri = (id) => `bank/${id}`;
const drillUri = (id) => `drill/${id}`;
const resUri = (id) => `res/${id}`;
const resUrl = (file) => `/res/${file}?v=${state.catalog.resources.version}`;
const patternName = (pattern) => `${pattern} ${state.catalog.skills[pattern] || ''}`.trim();
const shortLabel = (label) => label.split(' · ').slice(1).join(' · ') || label;

function badge(status) {
  return h('span', { class: `badge ${status}`, title: STATUS[status].title }, STATUS[status].label);
}

// The URI a saved question id opens.  Drill ids are `<topic>-<seed>`, so a saved drill reopens
// the same problem.  A bank item since dropped from the manifest cannot be opened.
function savedQuestion(qid, bank) {
  const item = bank.get(qid);
  if (item) return { title: item.label, meta: item.kind, status: item.status, uri: bankUri(qid) };
  const cut = qid.lastIndexOf('-');
  const topic = state.catalog.topics.find((candidate) => candidate.key === qid.slice(0, cut));
  const seed = qid.slice(cut + 1);
  if (topic && /^\d+$/.test(seed)) return { title: `${topic.title} #${seed}`, meta: topic.kind, status: 'never', uri: drillUri(qid) };
  return { title: qid, meta: 'no longer in the bank', status: 'never', uri: null };
}

const bankById = () => new Map(state.catalog.bank.map((item) => [item.id, item]));

// ---------------------------------------------------------------------------------------
// Explorer: Drill, Proofs, Saved and Resources, one at a time in the sidebar
// ---------------------------------------------------------------------------------------

const NAV_TITLES = { drill: 'Drill', quiz: 'Quiz', puzzle: 'Proof puzzles', bank: 'Proofs', lists: 'Saved', res: 'Resources' };

function setView(view) {
  state.view = view;
  for (const button of document.querySelectorAll('#activity button[data-view]')) button.classList.toggle('active', button.dataset.view === view);
  for (const name of Object.keys(NAV_TITLES)) $(`#nav-${name}`).hidden = name !== view;
  $('#nav-title').textContent = NAV_TITLES[view];
}

// One explorer entry for a document: click previews it, double-click keeps it, drag drops it
// into a pane (or beside one).
function docItem(uri, props, ...children) {
  return h('button', {
    type: 'button',
    class: uri === activeUri() ? 'item active' : 'item',
    draggable: true,
    onclick: () => openDoc(uri, { list: props.list ?? null }),
    ondblclick: () => openDoc(uri, { preview: false, list: props.list ?? null }),
    ondragstart: (event) => {
      event.dataTransfer.setData(DRAG, uri);
      event.dataTransfer.effectAllowed = 'copyMove';
    },
    ...props,
    list: undefined,
  }, ...children);
}

// Drill explorer: the recommended topics first, each with its reason and your record, then
// every topic.  A group the student folded stays folded across re-renders.
function renderTopics() {
  const active = activeView();
  const current = active?.kind === 'drill' ? active.topic : null;
  const topics = state.catalog.topics.filter((topic) => topic.kind === 'drill');
  const { recommended } = state.catalog;
  const byKey = new Map(topics.map((topic) => [topic.key, topic]));
  const topicItem = (topic, ...extra) =>
    h('li', {},
      h('button', {
        type: 'button',
        class: topic.key === current ? 'item active' : 'item',
        title: `New ${topic.title} problem (double-click keeps the tab)`,
        onclick: () => openDrill(topic.key),
        ondblclick: () => pin(activeUri()),
      },
        h('span', { class: 'tag' }, topic.pattern),
        h('span', { class: 'title' }, topic.title),
        ...extra));
  const record = (key) => {
    const { attempts = 0, independent = 0 } = state.drillRecord[key] ?? {};
    return h('span', { class: 'meta', title: `${independent} cold of ${attempts} tries` }, attempts ? `${independent}/${attempts} cold` : 'new');
  };
  const list = $('#drill-list');
  const folded = new Set([...list.querySelectorAll('details:not([open])')].map((group) => group.dataset.group));
  const group = (name, meta, items) =>
    h('details', { open: !folded.has(name), 'data-group': name },
      h('summary', {}, name, h('span', { class: 'meta' }, meta)),
      h('ul', { class: 'list' }, items));
  const picks = recommended.map(({ key, why }) => ({ topic: byKey.get(key), why })).filter(({ topic }) => topic);
  const coldPassed = picks.filter(({ topic }) => state.drillRecord[topic.key]?.independent).length;
  const grouped = new Map();
  for (const topic of topics) {
    if (!topic.group) continue;
    if (!grouped.has(topic.group)) grouped.set(topic.group, []);
    grouped.get(topic.group).push(topic);
  }
  fill(list,
    topics.length
      ? [
        picks.length ? group('Recommended', `${coldPassed}/${picks.length} cold-passed`,
          picks.map(({ topic, why }) => topicItem(topic, record(topic.key), h('span', { class: 'why' }, why)))) : null,
        ...[...grouped].map(([name, members]) => group(name, String(members.length),
          members.map((topic) => topicItem(topic, record(topic.key), h('span', { class: 'meta' }, topic.lectures))))),
        group('All topics', String(topics.length),
          topics.map((topic) => topicItem(topic, h('span', { class: 'meta' }, topic.lectures)))),
      ]
      : h('p', { class: 'note' }, 'Build drill topics in course/drills/ to start practicing.'),
  );
}

function renderQuiz() {
  const scopes = quizScopes(state.catalog);
  fill($('#quiz-list'), scopes.length
    ? h('ul', { class: 'list' }, scopes.map((scope) => {
      const record = quizTopics(state.catalog, scope).reduce((total, topic) => {
        const { attempts = 0, passes = 0 } = state.drillRecord[topic.key] ?? {};
        return { attempts: total.attempts + attempts, passes: total.passes + passes };
      }, { attempts: 0, passes: 0 });
      return h('li', {}, docItem(`quiz/${scope}`, {},
        h('span', { class: 'title' }, quizScopeName(state.catalog, scope)),
        h('span', { class: 'meta', title: `${record.passes} right of ${record.attempts} attempts` },
          record.attempts ? `${Math.round(100 * record.passes / record.attempts)}% · ${record.attempts}` : 'new')));
    }))
    : h('p', { class: 'note' }, 'Build quiz topics in course/drills/ to start quizzing.'));
}

// Proof puzzles: the two shuffled streams, then each proof by assignment with Arrange (the row)
// and Pick (☰).  `lectures` holds the source, e.g. "A1 Q2(b)" or "Midterm Q2".
function renderPuzzles() {
  const topics = puzzleTopics();
  // Done = passed at least once: ✓ cold (right on the first try, no help) beats ✓ helped;
  // tried without a pass is ✗.  The tooltip keeps the counts.
  const status = (key) => {
    const { attempts = 0, passes = 0, independent = 0 } = state.drillRecord[key] ?? {};
    const title = `${passes} right, ${independent} cold, of ${attempts} tries`;
    if (independent) return { cls: 'passed-independent', label: '✓ cold', done: true, title };
    if (passes) return { cls: 'passed-helped', label: '✓ helped', done: true, title };
    if (attempts) return { cls: 'failed', label: '✗ not yet', done: false, title };
    return { cls: '', label: '', done: false, title: 'not tried' };
  };
  const badgeFor = (key) => {
    const { cls, label, title } = status(key);
    return label ? h('span', { class: `badge ${cls}`, title }, label) : h('span', { class: 'meta' }, 'new');
  };
  const doneCount = (keys) => h('span', { class: 'meta' }, `${keys.filter((key) => status(key).done).length}/${keys.length} done`);
  const arrange = topics.filter((topic) => puzzleMode(topic.key) === 'arrange')
    .sort((a, b) => a.lectures.localeCompare(b.lectures, undefined, { numeric: true }) || a.title.localeCompare(b.title));
  const groups = new Map();
  for (const topic of arrange) {
    const name = topic.lectures.split(' ')[0];
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(topic);
  }
  const list = $('#puzzle-list');
  const folded = new Set([...list.querySelectorAll('details:not([open])')].map((group) => group.dataset.group));
  fill(list, topics.length
    ? [
      h('ul', { class: 'list' }, Object.entries(PUZZLE_MODES).map(([mode, name]) =>
        h('li', {}, docItem(`puzzle/${mode}`, { title: `${name}: a random proof each time` },
          h('span', { class: 'title' }, `${name} · all`),
          doneCount(topics.filter((topic) => puzzleMode(topic.key) === mode).map((topic) => topic.key)))))),
      ...[...groups].map(([name, items]) => h('details', { open: !folded.has(name), 'data-group': name },
        h('summary', {}, name, doneCount(items.map((topic) => topic.key))),
        h('ul', { class: 'list' }, items.map((topic) => {
          const pick = `pick-${topic.key.slice('arrange-'.length)}`;
          return h('li', { class: 'puzzle-row' },
            docItem(`puzzle/${topic.key}`, { title: `Arrange: ${topic.title}` },
              h('span', { class: 'title' }, topic.title),
              h('span', { class: 'meta' }, topic.lectures.split(' ').slice(1).join(' ')),
              badgeFor(topic.key)),
            docItem(`puzzle/${pick}`, {
              title: `Pick the correct proof: ${topic.title} (${status(pick).label || 'new'})`,
              class: `item pick${status(pick).done ? ' done' : ''}`,
              'aria-label': `Pick: ${topic.title}`,
            }, status(pick).done ? '☰✓' : '☰'));
        })))),
    ]
    : h('p', { class: 'note' }, 'No proof puzzles are registered.'));
}

function renderFilters() {
  const patterns = [...new Set(state.catalog.bank.flatMap((item) => item.patterns))].sort();
  const pattern = $('#filter-pattern');
  const status = $('#filter-status');
  const chosen = [pattern.value, status.value];
  pattern.replaceChildren(
    h('option', { value: '' }, 'All patterns'),
    ...patterns.map((id) => h('option', { value: id }, patternName(id))),
  );
  status.replaceChildren(
    h('option', { value: '' }, 'Any status'),
    ...Object.entries(STATUS).map(([value, { label }]) => h('option', { value }, label)),
  );
  [pattern.value, status.value] = chosen;
}

function renderBank() {
  const pattern = $('#filter-pattern').value;
  const status = $('#filter-status').value;
  const active = activeUri();
  const starred = new Set(state.catalog.playlists.find((playlist) => playlist.starred)?.items);
  const groups = new Map();
  for (const item of state.catalog.bank) {
    if ((pattern && !item.patterns.includes(pattern)) || (status && item.status !== status)) continue;
    if (!groups.has(item.group)) groups.set(item.group, []);
    groups.get(item.group).push(item);
  }
  const list = $('#bank-list');
  const wasOpen = new Set([...list.querySelectorAll('details[open]')].map((group) => group.dataset.group));
  const names = [...groups.keys()].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  fill(list,
    names.map((name) => {
      const items = groups.get(name);
      const passed = items.filter((item) => item.status.startsWith('passed')).length;
      const open = Boolean(pattern || status) || wasOpen.has(name) || items.some((item) => bankUri(item.id) === active);
      return h('details', { open, 'data-group': name },
        h('summary', {}, name, h('span', { class: 'meta' }, `${passed}/${items.length} passed`)),
        h('ul', { class: 'list' },
          items.map((item) =>
            h('li', {},
              docItem(bankUri(item.id), { title: `${item.label} · ${item.patterns.map(patternName).join(', ')}` },
                h('span', { class: 'title' }, shortLabel(item.label)),
                starred.has(item.id) ? h('span', { class: 'star-mark', title: 'Starred' }, '★') : null,
                h('span', { class: 'meta' }, item.kind),
                item.status === 'never' ? null : badge(item.status))))));
    }),
    names.length ? null : h('p', { class: 'note' },
      state.catalog.bank.length ? 'Nothing matches these filters.' : 'Add problems under course/bank/, then run `make bank`.'),
  );
}

function renderResources() {
  const container = $('#res-list');
  const folders = (state.catalog.resources?.folders ?? []).filter((folder) => folder.docs.length);
  const closed = new Set([...container.querySelectorAll('details:not([open])')].map((folder) => folder.dataset.folder));
  fill(container,
    folders.map((folder) => h('details', { open: !closed.has(folder.name), 'data-folder': folder.name },
      h('summary', {}, folder.name, h('span', { class: 'meta' }, String(folder.docs.length))),
      h('ul', { class: 'list' }, folder.docs.map((doc) => h('li', {},
        docItem(resUri(doc.id), { title: `${doc.title}${doc.detail ? ` · ${doc.detail}` : ''}` },
          h('span', { class: 'icon' }, resIcon(doc.id)),
          h('span', { class: 'title' }, doc.title),
          h('span', { class: 'meta' }, doc.detail))))))),
    practice.explorers.length ? h('details', { open: !closed.has('Explore'), 'data-folder': 'Explore' },
      h('summary', {}, 'Explore', h('span', { class: 'meta' }, String(practice.explorers.length))),
      h('ul', { class: 'list' }, practice.explorers.map((explorer) => h('li', {},
        docItem(`explore/${explorer.id}`, {}, h('span', { class: 'icon' }, '◇'), h('span', { class: 'title' }, explorer.title)))))) : null,
    folders.length || practice.explorers.length ? null : h('p', { class: 'note' }, 'Build course/cheatsheet.typ or add reading material under course/slides/, then run `make bank`.'),
  );
}

// Apply a list change; every list endpoint answers with all the lists.  Returns the answer, or null.
async function editLists(path, body) {
  let result;
  try {
    result = await api(path, body);
  } catch (error) {
    toast(error.message);
    return null;
  }
  state.catalog.playlists = result.playlists;
  for (const view of views.values()) {
    if (view.list != null && !result.playlists.some((playlist) => playlist.id === view.list)) view.list = null;
    view.refresh?.();
  }
  renderLists();
  renderBank();
  return result;
}

const saveTo = (playlistId, qid, saved) => editLists('/api/playlists/save', { playlist: playlistId, id: qid, saved });

// A new list; with `qid`, the question it was made from goes in it.
async function newList(qid) {
  const name = prompt('Name the new list:')?.trim();
  if (!name) return;
  const result = await editLists('/api/playlists/create', { name });
  if (result && qid) await saveTo(result.created, qid, true);
}

function renameList(playlist) {
  const name = prompt('Rename the list:', playlist.name)?.trim();
  if (name && name !== playlist.name) editLists('/api/playlists/rename', { playlist: playlist.id, name });
}

function deleteList(playlist) {
  if (confirm(`Delete the list "${playlist.name}"? Its questions stay in Drill and Proofs.`)) {
    editLists('/api/playlists/delete', { playlist: playlist.id });
  }
}

function renderLists() {
  const container = $('#lists');
  const wasOpen = new Set([...container.querySelectorAll('details[open]')].map((list) => Number(list.dataset.list)));
  const firstPaint = !container.childElementCount;
  const bank = bankById();
  const active = activeView();
  fill(container, state.catalog.playlists.map((playlist) => {
    const open = wasOpen.has(playlist.id) || (firstPaint && playlist.starred)
      || (playlist.id === active?.list && playlist.items.includes(active.qid));
    return h('details', { open, 'data-list': playlist.id },
      h('summary', {}, playlist.starred ? `★ ${playlist.name}` : playlist.name,
        h('span', { class: 'meta' }, String(playlist.items.length))),
      playlist.starred ? null : h('div', { class: 'actions list-actions' },
        h('button', { type: 'button', class: 'ghost', onclick: () => renameList(playlist) }, 'Rename'),
        h('button', { type: 'button', class: 'ghost', onclick: () => deleteList(playlist) }, 'Delete')),
      playlist.items.length
        ? h('ul', { class: 'list' }, playlist.items.map((qid) => {
          const saved = savedQuestion(qid, bank);
          const content = [
            h('span', { class: 'title' }, saved.title),
            h('span', { class: 'meta' }, saved.meta),
            saved.status === 'never' ? null : badge(saved.status),
          ];
          return h('li', { class: 'saved' },
            saved.uri
              ? docItem(saved.uri, { title: saved.title, list: playlist.id }, content)
              : h('button', { type: 'button', class: 'item', disabled: true, title: saved.title }, content),
            h('button', {
              type: 'button',
              class: 'ghost unsave',
              title: `Remove from ${playlist.name}`,
              'aria-label': `Remove ${saved.title} from ${playlist.name}`,
              onclick: () => saveTo(playlist.id, qid, false),
            }, '×'));
        }))
        : h('p', { class: 'note' }, playlist.starred
          ? 'Star a question (☆ beside its title) to keep it here.'
          : 'Add questions from the Lists menu beside a question\'s title.'));
  }));
}

function renderExplorer() {
  renderTopics();
  renderQuiz();
  renderPuzzles();
  renderBank();
  renderLists();
  renderResources();
}

const loadedPlugins = new Map();
function loadPlugin(src) {
  if (!loadedPlugins.has(src)) loadedPlugins.set(src, new Promise((resolve, reject) => {
    const script = h('script', { src, onload: resolve, onerror: () => reject(new Error(`Could not load ${src}`)) });
    document.head.append(script);
  }));
  return loadedPlugins.get(src);
}

async function loadCatalog() {
  state.catalog = await api('/api/catalog');
  const course = state.catalog.course;
  for (const src of state.catalog.plugins) await loadPlugin(src);
  const title = [course.code || course.name || 'Course', course.exam, 'practice'].filter(Boolean).join(' ');
  document.title = title;
  $('#course-title').textContent = title;
  state.docs = new Map((state.catalog.resources?.folders ?? []).flatMap((folder) => folder.docs.map((doc) => [doc.id, doc])));
  state.tutor = state.catalog.tutor_enabled;
  appRoot.classList.toggle('tutor-off', !state.tutor);
  renderFilters();
  renderExplorer();
  for (const view of views.values()) view.refresh?.();
}

async function loadStats() {
  const { patterns, topics } = await api('/api/stats');
  state.drillRecord = topics;
  renderTopics();
  renderQuiz();
  renderPuzzles();
  $('#stats-body').replaceChildren(
    ...patterns.map((row) =>
      h('tr', { class: row.attempts ? '' : 'idle' },
        h('td', { title: row.title }, h('span', { class: 'tag' }, row.pattern), ` ${row.title}`),
        h('td', {}, String(row.attempts)),
        h('td', {}, String(row.passes)),
        h('td', {}, String(row.independent)),
        h('td', {}, row.last ? new Date(row.last).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : ''))),
  );
}

const refresh = () => Promise.all([loadCatalog(), loadStats()]).catch((error) => toast(error.message));

// ---------------------------------------------------------------------------------------
// Tutor chat: bound to the last question tab that had focus, whatever pane it is in
// ---------------------------------------------------------------------------------------

const messages = $('#messages');
const chatInput = $('#chat-input');
const chatAttachment = makeAttachment($('#chat-thumb'));
const modelSelect = $('#tutor-model');
const modelStatus = $('#model-status');

const modelKey = (model) => JSON.stringify([model.provider, model.modelId ?? model.id]);

async function loadModels() {
  state.model.pending = true;
  setBusy();
  modelStatus.textContent = 'Loading models…';
  try {
    const data = await api(`/api/tutor/models?q=${encodeURIComponent($('#model-query').value.trim())}`);
    state.model.current = data.current;
    const groups = new Map();
    for (const model of data.models) {
      if (!groups.has(model.provider)) groups.set(model.provider, h('optgroup', { label: model.provider }));
      groups.get(model.provider).append(h('option', { value: modelKey(model) }, `${model.name} · ${model.id}`));
    }
    if (data.current && !data.models.some((model) => modelKey(model) === modelKey(data.current))) {
      groups.set('current', h('optgroup', { label: 'Current' },
        h('option', { value: modelKey(data.current) }, `${data.current.provider}/${data.current.modelId}`)));
    }
    fill(modelSelect, ...groups.values());
    if (data.current) modelSelect.value = modelKey(data.current);
    modelStatus.textContent = data.total > data.models.length
      ? `Showing ${data.models.length} of ${data.total} ${data.tutor} models. Search to narrow. Applies to all questions.`
      : `${data.total} matching ${data.tutor} models. Applies to all questions.`;
  } catch (error) {
    modelStatus.textContent = error.message;
    if (!state.model.current) fill(modelSelect, h('option', { value: '' }, 'Models unavailable'));
  } finally {
    state.model.pending = false;
    setBusy();
  }
}

async function changeModel() {
  const previous = state.model.current;
  const [provider, modelId] = JSON.parse(modelSelect.value);
  state.model.pending = true;
  setBusy();
  modelStatus.textContent = 'Switching model…';
  try {
    state.model.current = await api('/api/tutor/model', { provider, modelId });
    modelSelect.value = modelKey(state.model.current);
    modelStatus.textContent = 'Applies to all questions.';
  } catch (error) {
    if (previous) modelSelect.value = modelKey(previous);
    modelStatus.textContent = error.message;
  } finally {
    state.model.pending = false;
    setBusy();
  }
}

function nearBottom() {
  return messages.scrollHeight - messages.scrollTop - messages.clientHeight < 80;
}

async function showStoredImage(image, name) {
  const response = await request(`/api/image?name=${encodeURIComponent(name)}`);
  if (!response.ok) return;
  const stick = nearBottom();
  image.onload = () => {
    URL.revokeObjectURL(image.src);
    if (stick) messages.scrollTop = messages.scrollHeight; // the photo's height arrives late
  };
  image.src = URL.createObjectURL(await response.blob());
}

// `image` is a data URL (just attached) or the name of a stored photo.
function addMessage(role, text, image) {
  const body = h('div', { class: 'body' });
  const element = h('div', { class: `message ${role}` }, body);
  if (image) {
    const photo = h('img', { class: 'photo', alt: 'Photo of work' });
    if (image.startsWith('data:')) photo.src = image;
    else showStoredImage(photo, image);
    element.prepend(photo);
  }
  const set = (value) => {
    const stick = nearBottom();
    renderMarkdown(body, value, { breaks: true });
    linkSections(body);
    if (stick) messages.scrollTop = messages.scrollHeight;
  };
  messages.append(element);
  set(text);
  messages.scrollTop = messages.scrollHeight;
  return { element, set };
}

// What the tutor header and status bar call the bound question.
function chatTitle() {
  if (!state.chat) return '';
  const view = viewByQid(state.chat);
  return view ? view.title : state.chat;
}

function bindChat(qid) {
  if (!state.tutor || state.chat === qid) return;
  state.chat = qid;
  state.chatReady = loadChat();
}

async function loadChat(all = false) {
  detachReply();
  const qid = state.chat;
  $('#chat-question').textContent = chatTitle();
  messages.replaceChildren();
  if (!qid) {
    messages.append(h('p', { class: 'note' }, 'Open a problem: the tutor follows the last problem tab you worked in.'));
    return;
  }
  let history;
  try {
    history = await api(`/api/chat/history?id=${encodeURIComponent(qid)}${all ? '&all=1' : ''}`);
  } catch (error) {
    toast(error.message);
    return;
  }
  if (state.chat !== qid) return;
  if (history.earlier) {
    messages.append(
      h('button', {
        type: 'button',
        class: 'ghost earlier',
        onclick: () => {
          if (confirm('Earlier messages can include a full review of this question. Showing them counts as help on your next attempt. Show them?')) {
            state.chatReady = loadChat(true);
          }
        },
      }, `Show ${history.earlier} earlier message${history.earlier === 1 ? '' : 's'}`),
    );
  }
  for (const message of history.messages) addMessage(message.role, message.text, message.image);
  if (history.replying) followLive(qid);
}

// A reply that was already running when the chat was bound: follow it to the end, and hand a
// finished review to the question's tab.
async function followLive(qid) {
  const done = await followReply(`/api/chat/live?id=${encodeURIComponent(qid)}`);
  if (done?.attempt_id) {
    viewByQid(qid)?.showReview?.(done);
    refresh();
  }
}

function setBusy() {
  const busy = Boolean(state.stream) || state.model.pending;
  modelSelect.disabled = busy || !state.model.current;
  $('#models-refresh').disabled = busy;
  $('#chat-send').disabled = state.model.pending;
  $('#chat-send').hidden = Boolean(state.stream);
  $('#chat-stop').hidden = !state.stream;
  for (const button of document.querySelectorAll('.idle-only')) button.disabled = busy;
}

// Stop listening to the reply; the server still finishes and saves it.
function detachReply() {
  if (!state.stream) return;
  state.stream.abort();
  state.stream = null;
  setBusy();
}

async function stopReply() {
  if (!state.stream) return;
  $('#chat-stop').disabled = true;
  try {
    await api('/api/chat/stop', { id: state.chat }); // the followed stream then ends with `stopped`
  } catch (error) {
    $('#chat-stop').disabled = false;
    toast(error.message);
  }
}

// Show the student's message, then follow the tutor's reply; returns the `done` payload or null.
// Talking to the tutor about a question keeps its tab.
async function runTutor(path, body, shown) {
  await state.chatReady;
  if (state.stream || state.model.pending) return null;
  setCollapsed('chat', false); // a review or hint is useless behind a folded pane
  const view = viewByQid(state.chat);
  if (view) pin(view.uri);
  addMessage('user', shown.text, shown.image);
  return followReply(path, body);
}

// A written attempt: reviewed by the tutor, or with the tutor off, recorded for the student's own call.
async function submitAttempt(body, shown) {
  if (state.tutor) return runTutor('/api/bank/submit', body, shown);
  try {
    const { event, data } = await stream('/api/bank/submit', body, () => {});
    return event === 'done' ? data : null;
  } catch (error) {
    toast(error.message);
    return null;
  }
}

// Stream the bound question's reply into the chat, from its first word; returns the `done`
// payload, or null when it is stopped, fails, or the chat moves on (detaching, not stopping it).
async function followReply(path, body) {
  const qid = state.chat;
  const controller = new AbortController();
  state.stream = controller;
  $('#chat-stop').disabled = false;
  setBusy();
  const reply = addMessage('assistant', '');
  reply.element.classList.add('pending');
  let text = '';
  let frame = 0;
  const paint = () => {
    frame = 0;
    reply.set(text);
  };
  try {
    const { event, data } = await stream(path, body, (delta) => {
      text += delta;
      reply.element.classList.remove('pending');
      frame ||= requestAnimationFrame(paint);
    }, controller.signal);
    if (event === 'done') return data;
    if (event === 'idle') {
      // It finished between loading the history and following it, so the history has it now.
      reply.element.remove();
      if (state.chat === qid) state.chatReady = loadChat();
    } else {
      text += text ? '\n\n*(stopped)*' : '*(stopped)*';
    }
    return null;
  } catch (error) {
    if (!controller.signal.aborted) reply.element.append(h('div', { class: 'error' }, error.message));
    return null;
  } finally {
    cancelAnimationFrame(frame);
    paint();
    reply.element.classList.remove('pending');
    if (state.stream === controller) {
      state.stream = null;
      setBusy();
    }
  }
}

async function sendChat(action) {
  if (!state.chat) {
    toast('Open a problem first.');
    return;
  }
  if (state.stream || state.model.pending) return;
  const message = chatInput.value.trim();
  const image = chatAttachment.value;
  if (action === 'chat' && !message && !image) return;
  chatInput.value = '';
  chatAttachment.clear();
  await runTutor('/api/chat', { id: state.chat, message, image, action },
    { text: message || CANNED[action] || '(photo)', image });
}

// ---------------------------------------------------------------------------------------
// Question tabs: shared header, save controls, list player
// ---------------------------------------------------------------------------------------

// ‹ list · 2/5 ›: steps through the list the tab was opened from, in the same tab.
function listPlayer(view) {
  const playlist = state.catalog.playlists.find((candidate) => candidate.id === view.list);
  const index = playlist ? playlist.items.indexOf(view.qid) : -1;
  if (index < 0) return null;
  const bank = bankById();
  const neighbour = (delta) => {
    for (let at = index + delta; at >= 0 && at < playlist.items.length; at += delta) {
      const saved = savedQuestion(playlist.items[at], bank);
      if (saved.uri) return saved;
    }
    return null;
  };
  const step = (saved, label, title) => h('button', {
    type: 'button',
    class: 'ghost',
    disabled: !saved,
    title,
    onclick: () => openDoc(saved.uri, { replace: view.uri, list: view.list }),
  }, label);
  return h('span', { class: 'player' },
    step(neighbour(-1), '‹', 'Previous in this list'),
    h('span', { class: 'meta' }, `${playlist.starred ? '★ ' : ''}${playlist.name} · ${index + 1}/${playlist.items.length}`),
    step(neighbour(1), '›', 'Next in this list'));
}

// The ☆ toggle, the Lists menu and the list player beside a question's title.
function saveControls(view, menuOpen = false) {
  const qid = view.qid;
  const starred = state.catalog.playlists.find((playlist) => playlist.starred);
  const own = state.catalog.playlists.filter((playlist) => !playlist.starred);
  const on = Boolean(starred?.items.includes(qid));
  return [
    starred
      ? h('button', {
        type: 'button',
        class: on ? 'star on' : 'star',
        title: on ? 'Unstar' : 'Star: keep it under Saved',
        'aria-pressed': String(on),
        onclick: () => saveTo(starred.id, qid, !on),
      }, on ? '★' : '☆')
      : null,
    h('details', { class: 'lists-menu', open: menuOpen },
      h('summary', {}, 'Lists'),
      h('div', { class: 'menu' },
        own.map((playlist) => h('label', { class: 'choice' },
          h('input', {
            type: 'checkbox',
            checked: playlist.items.includes(qid),
            onchange: (event) => saveTo(playlist.id, qid, event.currentTarget.checked),
          }),
          playlist.name)),
        h('button', { type: 'button', class: 'ghost', onclick: () => newList(qid) }, 'New list…'))),
    listPlayer(view),
  ];
}

// The header of a question tab; `view.refresh` repaints its save controls after list changes.
function questionHeader(view, title, tags, extra) {
  const slot = h('span', { class: 'save' });
  const paintSave = () => fill(slot, saveControls(view, Boolean(slot.querySelector('.lists-menu[open]'))));
  paintSave();
  view.refresh = paintSave;
  return h('header', { class: 'question-head' },
    h('h2', {}, title),
    slot,
    h('div', { class: 'tags' }, tags.filter(Boolean).map((tag) => h('span', { class: 'tag' }, tag)), extra));
}

// ---------------------------------------------------------------------------------------
// Drill tabs
// ---------------------------------------------------------------------------------------

// A new problem of `topic` (or the given seed) in a preview tab, or in place of `replace`.
async function openDrill(topic, seed, options = {}) {
  let data;
  try {
    data = await api('/api/drill/new', seed === undefined ? { topic } : { topic, seed });
  } catch (error) {
    toast(error.message);
    return;
  }
  await openDoc(drillUri(data.id), { ...options, data });
}

function fieldRow(field, prefix) {
  const id = `${prefix}-field-${field.name}`;
  const label = h('label', { class: 'field-label', for: id });
  renderMarkdown(label, field.label, { inline: true });
  if (field.optional) label.append(h('span', { class: 'meta' }, ' (optional)'));
  const verdict = h('div', { class: 'verdict' });
  let control;
  let read;
  let clear;
  const widget = practice.widgets[field.widget?.type]?.(field.widget, field);
  if (widget) {
    control = widget.element;
    control.id = id;
    control.setAttribute('role', 'group');
    control.setAttribute('aria-label', field.label);
    read = () => widget.read();
    clear = () => widget.reset();
  } else if (field.kind === 'choice') {
    const radios = field.choices.map((choice) => h('input', { type: 'radio', name: field.name, value: choice }));
    control = h('div', { class: 'choices', id },
      radios.map((radio, index) => {
        const text = h('span');
        renderMarkdown(text, field.choices[index], { inline: true, terms: false });
        return h('label', { class: 'choice' }, radio, text);
      }));
    read = () => radios.find((radio) => radio.checked)?.value ?? '';
    clear = () => radios.forEach((radio) => { radio.checked = false; });
  } else {
    const typing = { id, placeholder: field.hint, autocomplete: 'off', autocapitalize: 'off', spellcheck: false };
    control = field.kind === 'matrix' || field.kind === 'vectors'
      ? h('textarea', {
        ...typing,
        rows: 3,
        onkeydown: (event) => {
          if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) control.form.requestSubmit();
        },
      })
      : h('input', { ...typing, type: 'text' });
    read = () => control.value;
    clear = () => { control.value = ''; };
  }
  const mark = (result) => {
    widget?.mark(result?.marks ?? []);
    verdict.className = result ? `verdict ${{ true: 'ok', false: 'bad', null: 'skipped' }[result.ok]}` : 'verdict';
    verdict.textContent = result ? `${{ true: '✓', false: '✗', null: '–' }[result.ok]} ${result.message}` : '';
  };
  const element = h('div', { class: 'field' },
    label, control, !widget && field.hint && field.kind !== 'choice' ? h('div', { class: 'hint' }, field.hint) : null, verdict);
  return { name: field.name, element, read, mark, reset: () => { clear(); mark(null); } };
}

function questionPrompt(data) {
  const prompt = h('div', { class: 'card prompt' });
  renderMarkdown(prompt, data.prompt);
  const figure = data.figure;
  if (figure?.type === 'widget' && practice.widgets[figure.widget.type]) {
    const widget = practice.widgets[figure.widget.type](figure.widget, { label: figure.alt });
    prompt.append(h('p', { class: 'hint' }, 'Sketch here if it helps. Only your choice is graded.'), widget.element);
  } else if (figure) {
    prompt.append(practice.figure(figure));
  }
  return prompt;
}

function drillView(data) {
  const topic = state.catalog.topics.find((candidate) => candidate.key === data.topic)
    || { title: data.topic, pattern: '', lectures: '' };
  const seed = data.id.slice(data.id.lastIndexOf('-') + 1);
  const element = h('div', { class: 'view question' });
  const view = { kind: 'drill', qid: data.id, topic: data.topic, title: `${topic.title} #${seed}`, icon: '∑', list: null, element, autofocus: true };
  const prompt = questionPrompt(data);
  const rows = data.fields.map((field) => fieldRow(field, data.id));
  const banner = h('div', { class: 'banner', hidden: true });
  const revealed = h('div', { class: 'card revealed', hidden: true });
  const check = h('button', { type: 'submit', class: 'primary' }, 'Check');
  const next = h('button', { type: 'button', onclick: () => openDrill(data.topic, undefined, { replace: view.uri }) }, 'Next problem');

  const submit = async (event) => {
    event.preventDefault();
    check.disabled = true;
    try {
      const verdict = await api('/api/drill/check', {
        id: data.id,
        answers: Object.fromEntries(rows.map((row) => [row.name, row.read()])),
      });
      const results = new Map(verdict.fields.map((result) => [result.name, result]));
      for (const row of rows) row.mark(results.get(row.name) ?? null);
      const helped = verdict.help_before === 'none' ? '' : ` (after help: ${verdict.help_before})`;
      banner.className = verdict.correct ? 'banner ok' : 'banner bad';
      fill(banner,
        h('strong', {}, verdict.correct ? `Correct${helped}.` : 'Not yet.'),
        verdict.correct ? null : state.tutor ? ' Fix the marked fields and check again, or ask the tutor where it went wrong.' : ' Fix the marked fields and check again.',
        verdict.parse_errors.length ? h('ul', {}, verdict.parse_errors.map((error) => h('li', {}, error))) : null,
      );
      banner.hidden = false;
      if (verdict.correct) next.focus();
      loadStats().catch(() => {});
    } catch (error) {
      toast(error.message);
    } finally {
      check.disabled = false;
    }
  };

  const reveal = async () => {
    try {
      const { answer, solution } = await api('/api/reveal', { id: data.id });
      const answerBox = h('div');
      const solutionBox = h('div');
      renderMarkdown(answerBox, answer);
      renderMarkdown(solutionBox, solution);
      const blocks = [...solutionBox.children];
      const steps = blocks.length === 1 && /^[OU]L$/.test(blocks[0].tagName) ? [...blocks[0].children] : blocks;
      revealed.replaceChildren(h('h3', {}, 'Answer'), answerBox, h('h3', {}, 'Worked solution'), solutionBox);
      revealed.hidden = false;
      if (steps.length < 2) return;
      for (const step of steps.slice(1)) step.hidden = true;
      let shown = 1;
      const counter = h('span', { class: 'meta' }, `Step 1 of ${steps.length}`);
      const show = (count) => {
        while (shown < count) steps[shown++].hidden = false;
        counter.textContent = `Step ${shown} of ${steps.length}`;
        controls.hidden = shown === steps.length;
        (controls.hidden ? steps[shown - 1] : controls).scrollIntoView({ block: 'nearest' });
      };
      const nextStep = h('button', { type: 'button', onclick: () => show(shown + 1) }, 'Next step');
      const all = h('button', { type: 'button', class: 'ghost', onclick: () => show(steps.length) }, 'Show all');
      const controls = h('div', { class: 'actions' }, nextStep, all, counter);
      revealed.append(controls);
      nextStep.focus();
    } catch (error) {
      toast(error.message);
    }
  };

  const retry = () => {
    for (const row of rows) row.reset();
    banner.hidden = true;
  };

  fill(element,
    questionHeader(view, topic.title, [patternTag(topic.pattern), topic.lectures], h('span', { class: 'meta' }, `#${data.id}`)),
    prompt,
    h('form', { class: 'answer', onsubmit: submit },
      rows.map((row) => row.element),
      banner,
      h('div', { class: 'actions' },
        check,
        h('button', { type: 'button', onclick: retry }, 'Retry same'),
        next,
        h('span', { class: 'grow' }),
        h('button', { type: 'button', class: 'ghost', onclick: reveal }, 'Reveal answer'))),
    revealed,
  );
  return view;
}

// Quiz tabs own the current card, session tally and delayed repeats; their URI stays put.
async function newQuizQuestion(scope) {
  const topics = quizTopics(state.catalog, scope);
  if (!topics.length) throw new Error(`No quiz topics for "${scope}".`);
  const topic = topics[Math.floor(Math.random() * topics.length)];
  return api('/api/drill/new', { topic: topic.key });
}

// A stream feeds a tab one question after another: { title, next() -> question, nextLabel, repeats }.
// `repeats` brings a missed question back with new numbers (a new shuffle) after 3 and 8 more.
const quizStream = (scope) => ({
  title: `Quiz · ${scope === 'all' ? 'Mixed' : quizScopeName(state.catalog, scope)}`,
  next: () => newQuizQuestion(scope),
  nextLabel: 'Next question',
  repeats: true,
});

// One multiple-choice card at a time; without a stream, Next retries the same question.
function quizView(initial, stream = null) {
  const element = h('div', { class: 'view question quiz' });
  const view = {
    kind: 'quiz', qid: initial.id, topic: initial.topic, icon: '?', list: null, element,
    title: stream ? stream.title : state.catalog.topics.find((topic) => topic.key === initial.topic).title,
  };
  const session = { answered: 0, right: 0, streak: 0, seconds: [], queue: [] };
  const tally = h('div', { class: 'quiz-tally meta', 'aria-live': 'polite' });
  const card = h('div');
  let current;
  let options;
  let buttons;
  let started;
  let answered;
  let pending = false;
  let next;
  let explanation;

  const paintTally = () => {
    const sorted = [...session.seconds].sort((a, b) => a - b);
    const middle = Math.floor(sorted.length / 2);
    const median = sorted.length ? (sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2).toFixed(1) : '—';
    tally.textContent = `${session.answered} answered · ${session.right} right · ${session.streak} streak · ${median} s median`;
  };

  const reveal = async () => {
    const targets = buttons;
    const choices = options;
    const why = explanation;
    const { answer, solution } = await api('/api/reveal', { id: current.id });
    // Quiz builders wrap the exact correct option in a single Markdown bold pair.
    targets.forEach((button, index) => {
      if (answer === `**${choices[index]}**`) {
        button.classList.add('pass');
        if (button.getAttribute('aria-pressed') !== 'true') button.append(h('span', { class: 'quiz-mark', 'aria-label': 'Correct option' }, '✓'));
      }
    });
    renderMarkdown(why, solution);
    why.hidden = false;
  };

  const submit = async (index) => {
    if (pending || answered || !options[index]) return;
    pending = true;
    buttons.forEach((button) => { button.disabled = true; });
    const seconds = (performance.now() - started) / 1000;
    try {
      const verdict = await api('/api/drill/check', { id: current.id, answers: { choice: options[index] } });
      answered = true;
      pin(view.uri);
      session.answered += 1;
      session.right += Number(verdict.correct);
      session.streak = verdict.correct ? session.streak + 1 : 0;
      session.seconds.push(seconds);
      if (stream?.repeats) {
        const delays = !verdict.correct ? [3, 8] : seconds > 15 ? [8] : [];
        for (const delay of delays) session.queue.push({ id: current.id, due: session.answered + delay });
      }
      buttons[index].classList.add(verdict.correct ? 'pass' : 'fail');
      buttons[index].setAttribute('aria-pressed', 'true');
      buttons[index].append(h('span', { class: 'quiz-mark' }, verdict.correct ? '✓' : '✗'));
      paintTally();
      next.hidden = false;
      loadStats().catch(() => {});
      try {
        await reveal();
      } catch (error) {
        toast(error.message);
        fill(explanation, h('button', {
          type: 'button',
          onclick: async () => {
            try { await reveal(); } catch (failure) { toast(failure.message); }
          },
        }, 'Retry explanation'));
        explanation.hidden = false;
      }
    } catch (error) {
      toast(error.message);
      buttons.forEach((button) => { button.disabled = false; });
    } finally {
      pending = false;
    }
  };

  const advance = async () => {
    if (pending || !answered) return;
    pending = true;
    next.disabled = true;
    try {
      const repeat = session.queue.filter((entry) => entry.due <= session.answered).sort((a, b) => a.due - b.due)[0];
      let data;
      if (!stream) data = current;
      else if (repeat) {
        const cut = repeat.id.lastIndexOf('-');
        data = await api('/api/drill/new', { topic: repeat.id.slice(0, cut), sibling_of: Number(repeat.id.slice(cut + 1)) });
        session.queue.splice(session.queue.indexOf(repeat), 1);
      } else data = await stream.next();
      show(data);
      if (activeView() === view) syncActive();
      saveWorkspace();
    } catch (error) {
      toast(error.message);
      next.disabled = false;
    } finally {
      pending = false;
    }
  };

  const show = (data) => {
    current = data;
    view.qid = data.id;
    view.topic = data.topic;
    answered = false;
    const field = data.fields[0];
    options = [...field.choices];
    if (!field.ordered) {
      for (let index = options.length - 1; index > 0; index -= 1) {
        const other = Math.floor(Math.random() * (index + 1));
        [options[index], options[other]] = [options[other], options[index]];
      }
    }
    const topic = state.catalog.topics.find((candidate) => candidate.key === data.topic);
    const prompt = questionPrompt(data);
    buttons = options.map((option, index) => {
      const label = h('span', { class: 'quiz-option-text' });
      renderMarkdown(label, option, { inline: !option.includes('\n'), terms: false });
      return h('button', {
        type: 'button', class: 'quiz-option', 'aria-pressed': 'false',
        onclick: () => submit(index),
      }, h('kbd', {}, String(index + 1)), label);
    });
    explanation = h('div', { class: 'card revealed quiz-why', hidden: true, 'aria-live': 'polite' });
    next = h('button', { type: 'button', class: 'primary', hidden: true, onclick: advance },
      stream ? `${stream.nextLabel} · Space / Enter` : 'Retry same question');
    const help = h('button', {
      type: 'button', class: 'ghost tutor-only',
      onclick: () => {
        bindChat(view.qid);
        setCollapsed('chat', false);
        chatInput.focus();
      },
    }, 'Ask tutor · ?');
    fill(card,
      questionHeader(view, topic.title, [patternTag(topic.pattern), topic.lectures], h('span', { class: 'meta' }, `#${data.id}`)),
      prompt,
      field.ordered && options.join('|') === 'True|False' ? h('p', { class: 'quiz-instruction' }, 'True or false?') : null,
      h('div', { class: 'quiz-options', role: 'group', 'aria-label': 'Choose an answer' }, buttons),
      h('div', { class: 'actions' }, next, help),
      explanation);
    started = performance.now();
    element.scrollTop = 0;
  };
  view.keydown = (event) => {
    if (event.key === '?' && state.tutor) {
      event.preventDefault();
      bindChat(view.qid);
      setCollapsed('chat', false);
      chatInput.focus();
    } else if (/^[1-4]$/.test(event.key)) {
      event.preventDefault();
      submit(Number(event.key) - 1);
    } else if (answered && (event.key === ' ' || event.key === 'Enter')) {
      event.preventDefault();
      advance();
    }
  };
  paintTally();
  fill(element, tally, card);
  show(initial);
  return view;
}

// ---------------------------------------------------------------------------------------
// Proof puzzles: Arrange (put the proof's lines in order, red herrings in the tray) and Pick
// (a quiz card whose options are whole proofs).  Topics are arrange-<id> and pick-<id>.
// ---------------------------------------------------------------------------------------

const puzzleTopics = () => state.catalog.topics.filter((topic) => topic.kind === 'puzzle');
const puzzleMode = (key) => (key.startsWith('arrange') ? 'arrange' : 'pick');
const PUZZLE_MODES = { arrange: 'Arrange the proof', pick: 'Pick the correct proof' };

// `scope` is a mode (every puzzle, random order) or one topic key (that puzzle, reshuffled).
function puzzleStream(scope) {
  const topics = puzzleTopics().filter((topic) => (scope in PUZZLE_MODES ? puzzleMode(topic.key) === scope : topic.key === scope));
  if (!topics.length) throw new Error(`No proof puzzle "${scope}".`);
  const one = !(scope in PUZZLE_MODES);
  let last = null;
  return {
    title: one ? `${puzzleMode(scope) === 'arrange' ? 'Arrange' : 'Pick'} · ${topics[0].lectures}` : `${PUZZLE_MODES[scope]} · all`,
    next: () => {
      const others = topics.length > 1 ? topics.filter((topic) => topic.key !== last) : topics;
      last = others[Math.floor(Math.random() * others.length)].key;
      return api('/api/drill/new', { topic: last });
    },
    nextLabel: one ? 'Shuffle again' : 'Next proof',
    repeats: true,
  };
}

async function openPuzzleStream(scope) {
  const stream = puzzleStream(scope);
  const data = await stream.next();
  return puzzleMode(data.topic) === 'arrange' ? arrangeView(data, stream) : quizView(data, stream);
}

// Arrange: numbered slots and a tray.  Drag a piece onto a slot, or tap a piece and then a slot
// (works on a phone).  Dropping on a filled slot swaps; tapping the tray, or double-clicking a
// placed piece, sends it back.  Check grades each slot; Next deals a new shuffle or puzzle.
function arrangeView(initial, stream = null) {
  const element = h('div', { class: 'view question puzzle' });
  const topicOf = (data) => state.catalog.topics.find((topic) => topic.key === data.topic);
  const view = {
    kind: 'puzzle', qid: initial.id, topic: initial.topic, icon: '⇅', list: null, element,
    title: stream ? stream.title : `Arrange · ${topicOf(initial).lectures}`,
  };
  const card = h('div');
  let current;
  let pieces; // tray text by index, rendered once
  let placed; // slot -> piece index or null
  let marks; // slot -> { ok, message } after a check, until something moves
  let selected = null; // piece index picked up by a tap
  let dragging = null;
  let pending = false;
  let board;
  let tray;
  let banner;
  let revealed;

  const pieceNode = (index, slot) => {
    const node = h('div', {
      class: `piece${selected === index ? ' selected' : ''}`,
      draggable: true,
      tabindex: 0,
      role: 'button',
      'aria-pressed': String(selected === index),
      ondragstart: (event) => {
        dragging = index;
        event.dataTransfer.setData('text/plain', '');
        event.dataTransfer.effectAllowed = 'move';
      },
      ondragend: () => { dragging = null; },
      onclick: (event) => {
        event.stopPropagation();
        if (slot != null && selected != null && selected !== index) place(selected, slot);
        else select(selected === index ? null : index);
      },
      ondblclick: (event) => {
        event.stopPropagation();
        if (slot != null) unplace(index);
      },
      onkeydown: (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          event.stopPropagation();
          node.click();
        }
      },
    });
    node.innerHTML = pieces[index];
    return node;
  };

  const dropTarget = (onDrop) => ({
    ondragover: (event) => {
      if (dragging == null) return;
      event.preventDefault();
      event.currentTarget.classList.add('over');
    },
    ondragleave: (event) => event.currentTarget.classList.remove('over'),
    ondrop: (event) => {
      if (dragging == null) return;
      event.preventDefault();
      event.stopPropagation();
      event.currentTarget.classList.remove('over');
      onDrop(dragging);
      dragging = null;
    },
  });

  const paint = () => {
    fill(board, placed.map((index, slot) => {
      const mark = marks[slot];
      return h('li', {
        class: `slot${index == null ? ' vacant' : ''}${mark ? (mark.ok ? ' ok' : ' bad') : ''}`,
        onclick: () => { if (selected != null) place(selected, slot); },
        ...dropTarget((piece) => place(piece, slot)),
      },
        h('span', { class: 'slot-number' }, String(slot + 1)),
        index == null ? h('span', { class: 'slot-hint' }, selected != null ? 'Tap to put the piece here' : 'Drop a line here') : pieceNode(index, slot),
        mark && !mark.ok ? h('span', { class: 'slot-verdict' }, `✗ ${mark.message}`) : null);
    }));
    const loose = pieces.map((_, index) => index).filter((index) => !placed.includes(index));
    fill(tray, loose.length ? loose.map((index) => pieceNode(index, null)) : h('p', { class: 'meta' }, 'Every piece is placed.'));
  };

  const moved = () => {
    marks = placed.map(() => null);
    selected = null;
    banner.hidden = true;
    paint();
  };
  const select = (index) => {
    selected = index;
    paint();
  };
  const place = (index, slot) => {
    const from = placed.indexOf(index);
    const occupant = placed[slot];
    placed[slot] = index;
    if (from >= 0 && from !== slot) placed[from] = occupant; // swap; otherwise the occupant goes back to the tray
    moved();
  };
  const unplace = (index) => {
    const slot = placed.indexOf(index);
    if (slot >= 0) placed[slot] = null;
    moved();
  };

  const reveal = async () => {
    try {
      const { answer, solution } = await api('/api/reveal', { id: current.id });
      const answerBox = h('div');
      const solutionBox = h('div');
      renderMarkdown(answerBox, answer);
      renderMarkdown(solutionBox, solution);
      fill(revealed, h('h3', {}, 'The proof'), answerBox, solutionBox);
      revealed.hidden = false;
    } catch (error) {
      toast(error.message);
    }
  };

  const check = async () => {
    if (pending) return;
    const empty = placed.map((index, slot) => (index == null ? slot + 1 : null)).filter(Boolean);
    if (empty.length) {
      toast(`Fill every line first; empty: ${empty.join(', ')}.`);
      return;
    }
    pending = true;
    try {
      const answers = Object.fromEntries(current.fields.map((field, slot) => [field.name, current.fields[0].choices[placed[slot]]]));
      const verdict = await api('/api/drill/check', { id: current.id, answers });
      pin(view.uri);
      const results = new Map(verdict.fields.map((result) => [result.name, result]));
      marks = current.fields.map((field) => results.get(field.name) ?? null);
      const right = marks.filter((mark) => mark?.ok).length;
      const helped = verdict.help_before === 'none' ? '' : ` (after help: ${verdict.help_before})`;
      banner.className = verdict.correct ? 'banner ok' : 'banner bad';
      fill(banner,
        h('strong', {}, verdict.correct ? `Correct${helped}.` : `${right} of ${marks.length} lines right.`),
        verdict.correct ? null : ' Fix the marked lines and check again, or ask the tutor.',
        verdict.parse_errors.length ? h('ul', {}, verdict.parse_errors.map((error) => h('li', {}, error))) : null);
      banner.hidden = false;
      selected = null;
      paint();
      loadStats().catch(() => {});
      if (verdict.correct) await reveal();
    } catch (error) {
      toast(error.message);
    } finally {
      pending = false;
    }
  };

  const advance = async () => {
    if (pending) return;
    pending = true;
    try {
      show(stream ? await stream.next() : await api('/api/drill/new', { topic: current.topic }));
      if (activeView() === view) syncActive();
      saveWorkspace();
    } catch (error) {
      toast(error.message);
    } finally {
      pending = false;
    }
  };

  const show = (data) => {
    current = data;
    view.qid = data.id;
    view.topic = data.topic;
    const scratch = h('div');
    pieces = data.fields[0].choices.map((text) => {
      renderMarkdown(scratch, text, { inline: true, terms: false });
      return scratch.innerHTML;
    });
    placed = data.fields.map(() => null);
    marks = data.fields.map(() => null);
    selected = null;
    const topic = topicOf(data);
    const prompt = h('div', { class: 'card prompt' });
    renderMarkdown(prompt, data.prompt);
    board = h('ol', { class: 'slots', 'aria-label': 'The proof, line by line' });
    tray = h('div', {
      class: 'tray',
      'aria-label': 'Pieces not yet placed',
      onclick: () => { if (selected != null && placed.includes(selected)) unplace(selected); },
      ...dropTarget(unplace),
    });
    banner = h('div', { class: 'banner', hidden: true, 'aria-live': 'polite' });
    revealed = h('div', { class: 'card revealed', hidden: true });
    fill(card,
      questionHeader(view, topic.title, [patternTag(topic.pattern), topic.lectures], h('span', { class: 'meta' }, `#${data.id}`)),
      prompt,
      board,
      banner,
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'primary', onclick: check }, 'Check'),
        h('button', { type: 'button', onclick: () => { placed = placed.map(() => null); moved(); } }, 'Clear'),
        h('button', { type: 'button', onclick: advance }, stream?.nextLabel ?? 'Shuffle again'),
        h('span', { class: 'grow' }),
        h('button', {
          type: 'button', class: 'ghost tutor-only',
          onclick: () => {
            bindChat(view.qid);
            setCollapsed('chat', false);
            chatInput.focus();
          },
        }, 'Ask tutor · ?'),
        h('button', { type: 'button', class: 'ghost', onclick: reveal }, 'Reveal')),
      revealed,
      h('h3', { class: 'tray-title' }, 'Pieces', h('span', { class: 'meta' }, ' · some are red herrings')),
      tray);
    paint();
    element.scrollTop = 0;
  };
  view.keydown = (event) => {
    if (event.key === '?' && state.tutor) {
      event.preventDefault();
      bindChat(view.qid);
      setCollapsed('chat', false);
      chatInput.focus();
    } else if (event.key === 'Escape' && selected != null) select(null);
  };
  fill(element, card);
  show(initial);
  return view;
}

// ---------------------------------------------------------------------------------------
// Proof tabs
// ---------------------------------------------------------------------------------------

const svgUrl = (svg) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;

// How a part-by-part question is shown; remembered across questions.
const VIEW_KEY = 'practice-answer-view';
const VIEWS = [['parts', 'All parts'], ['steps', 'One at a time'], ['whole', 'One box']];

// A draft is { whole: { choice, text }, parts: { a: { choice, text }, … } }.  Drafts saved
// before answers were split by part are a plain string: that becomes the one-box answer.
function loadDraft(key) {
  const raw = localStorage.getItem(key);
  const empty = () => ({ choice: null, text: '' });
  try {
    const draft = JSON.parse(raw);
    if (draft && typeof draft === 'object' && !Array.isArray(draft)) {
      return { whole: { ...empty(), ...draft.whole }, parts: draft.parts ?? {} };
    }
  } catch {
    // not JSON: an old plain-text draft
  }
  return { whole: { ...empty(), text: raw ?? '' }, parts: {} };
}

const answered = (value) => Boolean(value.choice || value.text.trim());
const answerText = (value) => [value.choice && `**${value.choice}.**`, value.text.trim()].filter(Boolean).join(' ');

// One answer: True/False (or Yes/No) buttons when the question asks for a choice, and a
// Markdown box with a live preview unless no justification is wanted.  Edits `value` in place.
function answerBox({ name, choices, justify, value, placeholder, rows, onChange, onPaste }) {
  const choiceRow = choices
    ? h('div', { class: 'choices', role: 'radiogroup' }, choices.map((choice) =>
      h('label', { class: 'choice' },
        h('input', {
          type: 'radio',
          name,
          value: choice,
          checked: value.choice === choice,
          onchange: () => { value.choice = choice; onChange(); },
        }),
        choice)))
    : null;
  if (!justify) return h('div', { class: 'answer-box' }, choiceRow);
  const preview = h('div', { class: 'card preview', hidden: true });
  let timer = 0;
  const renderPreview = () => {
    preview.hidden = !value.text.trim();
    if (!preview.hidden) renderMarkdown(preview, value.text, { breaks: true });
  };
  const text = h('textarea', {
    class: 'attempt',
    rows,
    value: value.text,
    placeholder,
    oninput: () => {
      value.text = text.value;
      onChange();
      clearTimeout(timer);
      timer = setTimeout(renderPreview, 250);
    },
    onpaste: onPaste,
  });
  renderPreview();
  return h('div', { class: 'answer-box' }, choiceRow, text, preview);
}

function bankView(data) {
  const { form } = data;
  const element = h('div', { class: 'view question' });
  // A tab says which assignment a "Q1 (original)" belongs to; "F01 (core)" already says it.
  const short = shortLabel(data.label);
  const title = short.includes(data.id.split('-')[0]) ? short : `${data.group} ${short}`;
  const view = { kind: 'bank', qid: data.id, title, tooltip: data.label, icon: '∴', list: null, element };
  const isCurrent = () => views.get(view.uri) === view; // a reply can outlive its tab
  const hasParts = form.parts.length > 0;
  const draftKey = `draft:${data.id}`;
  let draft = loadDraft(draftKey);
  let layout = hasParts ? localStorage.getItem(VIEW_KEY) || 'parts' : 'whole';
  if (!VIEWS.some(([key]) => key === layout)) layout = 'parts';
  let step = 0;
  const save = () => localStorage.setItem(draftKey, JSON.stringify(draft));
  const partValue = (label) => (draft.parts[label] ??= { choice: null, text: '' });

  const thumb = h('div', { class: 'thumb' });
  const attachment = makeAttachment(thumb);
  const grade = h('div', { class: 'banner', hidden: true });
  const statusSlot = h('span', {}, badge(data.status));
  const revealed = h('div', { class: 'card revealed', hidden: true });
  const area = h('div', { class: 'answer-area' });
  const svgCard = (svg, alt) => h('div', { class: 'card prompt' }, h('img', { class: 'svg', alt, src: svgUrl(svg) }));
  const justifyHint = form.justify ? 'Justify: give a reason for each step, then a conclusion. Markdown and $LaTeX$ work.' : null;

  // Part checks: the latest review of each part, its banner, and every label that shows its state.
  const partReviews = { ...data.part_reviews };
  let banners = {};
  let markers = [];
  const outcome = (label) => partReviews[label]?.self_grade ?? partReviews[label]?.suggested ?? null;
  const mark = () => {
    for (const { label, element: marked } of markers) {
      marked.classList.toggle('done', answered(partValue(label)));
      marked.classList.toggle('pass', outcome(label) === 'pass');
      marked.classList.toggle('fail', outcome(label) === 'fail');
    }
  };
  const marker = (label, marked) => {
    markers.push({ label, element: marked });
    return marked;
  };

  const showPartReview = (label) => {
    const review = partReviews[label];
    const banner = banners[label];
    if (!banner) return;
    banner.hidden = !review;
    mark();
    if (!review) return;
    if (review.self_grade) {
      banner.replaceChildren(h('strong', {}, `Part (${label}): recorded ${review.self_grade}.`),
        ' Check it again any time; only a whole-question submission sets the question\'s status.');
      return;
    }
    const record = async (call) => {
      try {
        await api('/api/self-grade', { attempt_id: review.attempt_id, outcome: call });
        review.self_grade = call;
        showPartReview(label);
      } catch (error) {
        toast(error.message);
      }
    };
    const suggestion = review.manual
      ? `Part (${label}) recorded. Compare it with the reference and grade it yourself.`
      : review.suggested
        ? `The review of part (${label}) suggests ${review.suggested.toUpperCase()}${review.faults.length ? ` (rubric faults ${review.faults.join(', ')})` : ''}.`
        : `The review of part (${label}) gave no verdict.`;
    banner.replaceChildren(
      h('p', {}, `${suggestion} Your call:`),
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'pass', onclick: () => record('pass') }, 'Pass'),
        h('button', { type: 'button', class: 'fail', onclick: () => record('fail') }, 'Fail')));
  };

  const recordGrade = async (attemptId, call) => {
    try {
      await api('/api/self-grade', { attempt_id: attemptId, outcome: call });
      grade.replaceChildren(h('strong', {}, `Recorded: ${call}.`), call === 'pass' ? '' : ' It comes back as a redo in 3 days.');
      refresh();
    } catch (error) {
      toast(error.message);
    }
  };

  // The review's suggested verdict and the student's Pass or Fail call; a part review goes to its part.
  // `review`: { attempt_id, part, suggested, faults, help_before }.
  view.showReview = (review) => {
    if (review.part) {
      partReviews[review.part] = review;
      showPartReview(review.part);
      return;
    }
    const suggestion = review.manual
      ? 'Attempt recorded. Reveal the reference, compare your answer and grade it yourself.'
      : review.suggested
        ? `The review suggests ${review.suggested.toUpperCase()}${review.faults.length ? ` (rubric faults ${review.faults.join(', ')})` : ''}.`
        : 'The review gave no verdict.';
    const help = review.help_before === 'none' ? 'No help before this attempt.' : `Help before this attempt: ${review.help_before}.`;
    grade.className = 'banner';
    grade.replaceChildren(
      h('p', {}, `${suggestion} ${help} A pass earns full or near-full marks by the course grading standard. Your call:`),
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'pass', onclick: () => recordGrade(review.attempt_id, 'pass') }, 'Pass'),
        h('button', { type: 'button', class: 'fail', onclick: () => recordGrade(review.attempt_id, 'fail') }, 'Fail')),
    );
    grade.hidden = false;
  };

  const checkPart = async (part) => {
    const text = answerText(partValue(part.label));
    const image = attachment.value;
    if (!text && !image) {
      toast(`Answer part (${part.label}) first, or attach a photo of it.`);
      return;
    }
    const done = await submitAttempt({ id: data.id, part: part.label, text, image },
      { text: `**Submitted part (${part.label}) for review**\n\n${text || '(photo only)'}`, image });
    if (!done || !isCurrent()) return;
    attachment.clear();
    view.showReview(done);
  };

  // One hint about this part only, from whatever is written in it now (not yet submitted).
  const hintPart = (part) => runTutor('/api/chat',
    { id: data.id, action: 'hint', part: part.label, text: answerText(partValue(part.label)) },
    { text: `Hint for part (${part.label}), please.` });

  // Revealed slices of the reference, kept so switching layouts does not hide them again.
  const partAnswers = {};
  const partAnswerCard = (label) => {
    const answer = partAnswers[label];
    if (!answer) return null;
    return h('div', { class: 'card revealed' },
      h('h3', {}, `Reference for part (${label})`),
      answer.answer_svg
        ? h('img', { class: 'svg', alt: `Reference for part (${label})`, src: svgUrl(answer.answer_svg) })
        : h('pre', {}, answer.answer_typ));
  };
  const revealPart = async (part, slot) => {
    try {
      partAnswers[part.label] = await api('/api/reveal', { id: data.id, part: part.label });
      fill(slot, partAnswerCard(part.label));
    } catch (error) {
      toast(error.message);
    }
  };

  const partSection = (part, onChange) => {
    banners[part.label] = h('div', { class: 'banner', hidden: true });
    const section = h('section', { class: 'part' },
      h('div', { class: 'part-question' },
        marker(part.label, h('span', { class: 'part-label' }, `(${part.label})`)),
        h('img', { class: 'svg', alt: `Part (${part.label})`, src: svgUrl(part.svg) })),
      answerBox({
        name: `${data.id}-${part.label}`,
        choices: part.choices,
        justify: form.justify,
        value: partValue(part.label),
        placeholder: justifyHint,
        rows: 4,
        onChange: () => { onChange(); mark(); },
        onPaste: attachment.onPaste,
      }),
      h('div', { class: 'actions part-actions' },
        h('button', {
          type: 'button',
          class: 'idle-only',
          disabled: Boolean(state.stream) || state.model.pending,
          title: state.tutor ? 'Review just this part; the others are left out of the verdict' : 'Record just this part and grade it yourself',
          onclick: () => checkPart(part),
        }, `${state.tutor ? 'Check' : 'Record'} part (${part.label})`),
        h('button', {
          type: 'button',
          class: 'ghost idle-only tutor-only',
          disabled: Boolean(state.stream) || state.model.pending,
          title: 'One hint for this part, from what you have written in it so far',
          onclick: () => hintPart(part),
        }, `Hint for (${part.label})`),
        part.revealable
          ? h('button', { type: 'button', class: 'ghost', onclick: (event) => revealPart(part, event.currentTarget.closest('.part').querySelector('.part-reference')) }, `Reveal (${part.label})`)
          : null),
      banners[part.label],
      h('div', { class: 'part-reference' }, partAnswerCard(part.label)));
    showPartReview(part.label);
    return section;
  };

  const paint = () => {
    banners = {};
    markers = [];
    if (layout === 'whole') {
      fill(area, svgCard(data.prompt_svg, 'Question'), answerBox({
        name: `${data.id}-whole`,
        choices: hasParts ? null : form.choices,
        justify: true,
        value: draft.whole,
        placeholder: 'Write your argument: state the goal, justify each step, conclude. '
          + 'Markdown and $LaTeX$ work. Or do it on paper and attach (or paste) a photo.',
        rows: 10,
        onChange: save,
        onPaste: attachment.onPaste,
      }));
      return;
    }
    const stem = form.stem_svg ? svgCard(form.stem_svg, 'Question') : null;
    if (layout === 'parts') {
      fill(area, stem, form.parts.map((part) => partSection(part, save)));
      mark();
      return;
    }
    const tabs = form.parts.map((part, index) => marker(part.label, h('button', {
      type: 'button',
      class: index === step ? 'active' : null,
      title: `Part (${part.label})`,
      onclick: () => { step = index; paint(); },
    }, `(${part.label})`)));
    const go = (delta) => { step += delta; paint(); };
    fill(area, stem,
      h('div', { class: 'tabs steps' }, tabs),
      partSection(form.parts[step], save),
      h('div', { class: 'actions' },
        h('button', { type: 'button', disabled: step === 0, onclick: () => go(-1) }, '← Previous part'),
        h('span', { class: 'meta' }, `Part ${step + 1} of ${form.parts.length}`),
        h('button', { type: 'button', disabled: step === form.parts.length - 1, onclick: () => go(1) }, 'Next part →')));
    mark();
  };

  const viewSwitch = hasParts
    ? h('div', { class: 'tabs views', role: 'tablist', 'aria-label': 'Answer layout' },
      VIEWS.map(([key, label]) => h('button', {
        type: 'button',
        class: key === layout ? 'active' : null,
        onclick: (event) => {
          layout = key;
          localStorage.setItem(VIEW_KEY, key);
          for (const button of event.currentTarget.parentElement.children) button.classList.toggle('active', button === event.currentTarget);
          paint();
        },
      }, label)))
    : null;

  // The attempt the tutor reviews: the one box, or every part in order, labelled.
  const compose = () => {
    if (layout === 'whole') return answerText(draft.whole);
    if (!form.parts.some((part) => answered(partValue(part.label)))) return '';
    return form.parts
      .map((part) => `**(${part.label})** ${answerText(partValue(part.label)) || '_(not answered)_'}`)
      .join('\n\n');
  };

  const submit = async () => {
    const written = compose();
    const image = attachment.value;
    if (!written && !image) {
      toast('Answer at least one part, or attach a photo of your work.');
      return;
    }
    grade.hidden = true;
    const done = await submitAttempt({ id: data.id, text: written, image },
      { text: `**Submitted for review**\n\n${written || '(photo only)'}`, image });
    if (!done || !isCurrent()) return;
    attachment.clear();
    view.showReview(done);
    refresh();
  };

  const reveal = async () => {
    try {
      const answer = await api('/api/reveal', { id: data.id });
      revealed.replaceChildren(
        h('h3', {}, 'Reference answer'),
        answer.answer_svg
          ? h('img', { class: 'svg', alt: 'Reference answer', src: svgUrl(answer.answer_svg) })
          : h('pre', {}, answer.answer_typ),
      );
      revealed.hidden = false;
    } catch (error) {
      toast(error.message);
    }
  };

  const startOver = () => {
    localStorage.removeItem(draftKey);
    draft = loadDraft(draftKey);
    step = 0;
    attachment.clear();
    grade.hidden = true;
    paint();
    area.querySelector('textarea, input')?.focus();
  };

  const variant = data.id.endsWith('-V');
  fill(element,
    questionHeader(view, data.label,
      [data.kind, ...data.patterns.map((pattern) => patternTag(pattern, patternName(pattern))), data.minutes ? `about ${data.minutes} min` : null],
      statusSlot),
    data.pair
      ? h('div', { class: 'pair' },
        h('button', { type: 'button', class: 'ghost', onclick: () => openDoc(bankUri(data.pair), { replace: view.uri, list: view.list }) },
          variant ? 'Switch to the original' : 'Switch to the variant'),
        h('span', { class: 'meta' }, variant
          ? 'This is the variant: same skill, different numbers.'
          : 'A paired variant tests the same skill with different numbers.'))
      : null,
    viewSwitch,
    area,
    h('div', { class: 'answer' },
      thumb,
      grade,
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'primary idle-only', disabled: Boolean(state.stream), onclick: submit },
          state.tutor ? 'Submit for review' : 'Submit for self-grading'),
        attachment.controls,
        h('button', { type: 'button', onclick: startOver }, 'Start over'),
        h('span', { class: 'grow' }),
        h('button', { type: 'button', class: 'ghost', onclick: reveal }, 'Reveal reference'))),
    revealed,
  );
  paint();
  if (data.review) view.showReview(data.review);

  const paintSave = view.refresh;
  view.refresh = () => {
    paintSave();
    const item = state.catalog.bank.find((candidate) => candidate.id === data.id);
    if (item) statusSlot.replaceChildren(badge(item.status));
  };
  return view;
}

// ---------------------------------------------------------------------------------------
// Resource tabs: rendered pages of the cheat sheet or course reading material, with a PDF link
// ---------------------------------------------------------------------------------------

const resIcon = (id) => (id.startsWith('sheet') ? '§' : '✎');

// A link to cheat-sheet §number: a plain click opens it beside the question as a reference tab;
// a modified or middle click follows the href to the PDF at that page, in a new browser tab.
function sheetLink(number, label) {
  const doc = state.docs.get(`sheet/${number}`);
  if (!doc) return null;
  return h('a', {
    class: 'sheet-link',
    href: `${resUrl(doc.pdf)}#page=${doc.first}`,
    target: '_blank',
    rel: 'noopener',
    title: `Cheat sheet ${doc.title} (opens beside; ⌘-click for the PDF)`,
    onclick: (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      openDoc(resUri(doc.id), { reference: true });
    },
  }, label);
}

// Pattern N of course.toml is cheat-sheet §N.
function patternTag(pattern, label = pattern) {
  const number = state.catalog.sections[pattern];
  return (number && sheetLink(number, label)) || label;
}

// Each §N the tutor writes becomes a sheetLink, except inside math, code or a link.
function linkSections(element) {
  if (!state.docs.size) return;
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  const found = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.nodeValue.includes('§') && !node.parentElement.closest('.katex, code, a')) found.push(node);
  }
  for (const node of found) {
    node.replaceWith(...node.nodeValue.split(/(§\s?\d+)/).map((piece, index) =>
      (index % 2 && sheetLink(Number(piece.slice(1)), piece)) || piece));
  }
}

const ZOOM_STEPS = [0.5, 0.67, 0.8, 1, 1.25, 1.5, 1.75, 2, 2.5, 3, 4];

function resourceView(doc) {
  const element = h('div', { class: 'view resource' });
  const view = { kind: 'res', title: doc.title, tooltip: `${doc.title}${doc.detail ? ` · ${doc.detail}` : ''}`, icon: resIcon(doc.id), element };
  const pages = h('div', { class: 'pages' }, doc.pages.map((page, index) => h('img', {
    loading: 'lazy',
    src: resUrl(page.file),
    alt: `${doc.title}, page ${index + 1}`,
    style: `aspect-ratio: ${page.w} / ${page.h}`,
  })));
  // Other docs that start inside this one (the whole sheet's sections) make a jump menu.
  const last = doc.first + doc.pages.length - 1;
  const inside = [...state.docs.values()].filter((other) =>
    other !== doc && other.pdf === doc.pdf && other.first >= doc.first && other.first <= last);
  const jump = inside.length
    ? h('select', { 'aria-label': 'Go to a section', onchange: () => showPage(Number(jump.value)) },
      h('option', { value: doc.first }, 'Contents'),
      inside.map((other) => h('option', { value: other.first }, other.title)))
    : null;
  const pdfLink = h('a', { class: 'pdf-link', target: '_blank', rel: 'noopener', title: 'Open the PDF at this page in a new browser tab' }, 'PDF ↗');
  const zoomLabel = h('button', { type: 'button', class: 'ghost', title: 'Fit the width (⌘0)', onclick: () => view.zoom(0) }, '100%');
  const head = h('header', { class: 'res-head' },
    h('span', { class: 'icon' }, view.icon),
    h('strong', {}, doc.title),
    doc.detail ? h('span', { class: 'meta' }, doc.detail) : null,
    h('span', { class: 'grow' }),
    jump,
    h('span', { class: 'zoom' },
      h('button', { type: 'button', class: 'ghost', title: 'Zoom out (⌘−)', 'aria-label': 'Zoom out', onclick: () => view.zoom(-1) }, '−'),
      zoomLabel,
      h('button', { type: 'button', class: 'ghost', title: 'Zoom in (⌘+, or pinch)', 'aria-label': 'Zoom in', onclick: () => view.zoom(1) }, '+')),
    pdfLink);
  fill(element, head, pages);

  // Zoom scales the pages inside the tab, not the browser window; 1 fits the pane (at most 980px).
  // The point under `anchor` (pane coordinates; default its centre) stays where it is.
  let zoom = 1;
  const setZoom = (next, anchor = { x: element.clientWidth / 2, y: element.clientHeight / 2 }) => {
    next = Math.min(ZOOM_STEPS.at(-1), Math.max(ZOOM_STEPS[0], next));
    if (next === zoom) return;
    const ratio = next / zoom;
    const x = element.scrollLeft + anchor.x;
    const y = element.scrollTop + anchor.y - head.offsetHeight;
    zoom = next;
    pages.style.setProperty('--zoom', String(zoom));
    zoomLabel.textContent = `${Math.round(zoom * 100)}%`;
    element.scrollLeft = x * ratio - anchor.x;
    element.scrollTop = y * ratio - anchor.y + head.offsetHeight;
  };
  // step: +1 or -1 moves to the next zoom step, 0 fits the width again.
  view.zoom = (step) => setZoom(step === 0 ? 1
    : step > 0 ? ZOOM_STEPS.find((z) => z > zoom + 1e-3) ?? zoom
      : ZOOM_STEPS.findLast((z) => z < zoom - 1e-3) ?? zoom);
  const pointer = (event) => {
    const box = element.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };
  // Trackpad pinch arrives as ctrl+wheel in Chrome and Firefox, ⌘+wheel zooms with a mouse,
  // and Safari sends gesture events instead.
  element.addEventListener('wheel', (event) => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    setZoom(zoom * Math.exp(-event.deltaY * 0.01), pointer(event));
  }, { passive: false });
  let pinchStart = 1;
  element.addEventListener('gesturestart', (event) => {
    event.preventDefault();
    pinchStart = zoom;
  });
  element.addEventListener('gesturechange', (event) => {
    event.preventDefault();
    setZoom(pinchStart * event.scale, pointer(event));
  });

  // Scroll so PDF page `page` sits under the header.
  const showPage = (page) => {
    const image = pages.children[page - doc.first];
    if (image) element.scrollTop = image.offsetTop - head.offsetHeight;
  };
  // The jump menu and the PDF link follow the page in view.
  const track = () => {
    const line = element.scrollTop + head.offsetHeight + element.clientHeight / 3;
    const index = Math.max(0, [...pages.children].filter((image) => image.offsetTop <= line).length - 1);
    const page = doc.first + index;
    pdfLink.href = `${resUrl(doc.pdf)}#page=${page}`;
    if (jump) jump.value = String(inside.findLast((other) => other.first <= page)?.first ?? doc.first);
  };
  let frame = 0;
  element.addEventListener('scroll', () => {
    frame ||= requestAnimationFrame(() => {
      frame = 0;
      track();
    });
  });
  view.onShow = track; // offsets exist only once the tab is laid out
  return view;
}

// ---------------------------------------------------------------------------------------
// Workspace: editor groups (panes) of tabs, like an IDE's editor area
//   groups: [{ tabs: [uri], active, preview, size }], focus: index of the focused group.
//   A URI is open in at most one tab.  A preview tab (italic) is replaced by the next preview;
//   double-clicking it, typing in it or asking the tutor about it keeps it.
// ---------------------------------------------------------------------------------------

const WORKSPACE_KEY = 'practice-workspace';
const editor = $('#editor');
const views = new Map(); // uri -> view, one per open tab
const opening = new Map(); // uri -> Promise<view> while it loads
const workspace = { groups: [], focus: 0 };

const LOADERS = {
  drill: async (id, data) => {
    const cut = id.lastIndexOf('-');
    const question = data ?? await api('/api/drill/new', { topic: id.slice(0, cut), seed: Number(id.slice(cut + 1)) });
    const kind = state.catalog.topics.find((topic) => topic.key === question.topic)?.kind;
    if (kind === 'puzzle') return puzzleMode(question.topic) === 'arrange' ? arrangeView(question) : quizView(question);
    return kind === 'quiz' ? quizView(question) : drillView(question);
  },
  quiz: async (scope) => quizView(await newQuizQuestion(scope), quizStream(scope)),
  puzzle: openPuzzleStream,
  bank: async (id) => bankView(await api(`/api/bank/item?id=${encodeURIComponent(id)}`)),
  res: async (id) => {
    const doc = state.docs.get(id);
    if (!doc) throw new Error(`No resource "${id}": run \`make bank\`.`);
    return resourceView(doc);
  },
  explore: async (id) => {
    const explorer = practice.explorers.find((item) => item.id === id);
    if (!explorer) throw new Error(`No explorer "${id}".`);
    const element = h('div', { class: 'view explorer-view' });
    const content = h('div', { class: 'explorer-content' });
    element.append(h('header', { class: 'res-head' }, h('strong', {}, explorer.title)), content);
    const cleanup = explorer.render(content);
    return { kind: 'res', title: explorer.title, icon: '◇', element, dispose: typeof cleanup === 'function' ? cleanup : undefined };
  },
};

const newGroup = () => ({ tabs: [], active: null, preview: null, size: 1 });
const focusedGroup = () => workspace.groups[workspace.focus];
const groupOf = (uri) => workspace.groups.find((group) => group.tabs.includes(uri));
const activeUri = () => focusedGroup()?.active ?? null;
const activeView = () => views.get(activeUri());
const viewByQid = (qid) => [...views.values()].find((view) => view.qid === qid);

function saveWorkspace() {
  localStorage.setItem(WORKSPACE_KEY, JSON.stringify({
    focus: workspace.focus,
    chat: state.chat,
    groups: workspace.groups.map(({ tabs, active, preview, size }) => ({ tabs, active, preview, size })),
  }));
}

function loadView(uri, data) {
  if (views.has(uri)) return Promise.resolve(views.get(uri));
  if (!opening.has(uri)) {
    const [kind, id] = splitUri(uri);
    const loader = LOADERS[kind];
    const loading = (loader ? loader(id, data) : Promise.reject(new Error(`Cannot open "${uri}".`)))
      .then((view) => {
        view.uri = uri;
        views.set(uri, view);
        view.element.addEventListener('input', () => pin(uri));
        return view;
      })
      .finally(() => opening.delete(uri));
    opening.set(uri, loading);
  }
  return opening.get(uri);
}

// Open `uri` in a tab and focus it.  Options: preview (default true), group (a group object),
// reference (beside the focused pane, splitting if there is only one), replace (the URI whose
// tab it takes over), list (the saved list it was opened from), data (prefetched drill data).
async function openDoc(uri, { preview = true, group, reference = false, replace, list, data } = {}) {
  let view;
  try {
    view = await loadView(uri, data);
  } catch (error) {
    toast(error.message);
    return null;
  }
  const fresh = !groupOf(uri);
  if (list !== undefined && view.qid) {
    view.list = list;
    view.refresh?.();
  }
  let target = groupOf(uri);
  if (target) {
    if (!preview && target.preview === uri) target.preview = null;
  } else if (replace && groupOf(replace)) {
    target = groupOf(replace);
    target.tabs[target.tabs.indexOf(replace)] = uri;
    if (target.preview === replace) target.preview = uri;
    dispose(replace);
  } else {
    target = group ?? (reference ? referenceGroup() : focusedGroup());
    if (preview && target.preview) {
      const old = target.preview;
      target.tabs[target.tabs.indexOf(old)] = uri;
      dispose(old);
    } else {
      const at = target.active ? target.tabs.indexOf(target.active) + 1 : target.tabs.length;
      target.tabs.splice(at, 0, uri);
    }
    if (preview) target.preview = uri;
  }
  target.active = uri;
  workspace.focus = workspace.groups.indexOf(target);
  update();
  if (fresh && view.autofocus) view.element.querySelector('input:not([readonly]), textarea')?.focus({ preventScroll: true });
  return view;
}

// The pane references open in: the neighbour of the focused pane, or a new one on its right.
function referenceGroup() {
  const { groups, focus } = workspace;
  if (groups.length > 1) return groups[focus + 1] ?? groups[focus - 1];
  const group = newGroup();
  groups.push(group);
  return group;
}

function dispose(uri) {
  const view = views.get(uri);
  views.delete(uri);
  view?.dispose?.();
  view?.element.remove();
}

function pin(uri) {
  const group = uri && groupOf(uri);
  if (!group || group.preview !== uri) return;
  group.preview = null;
  renderTabBar(group);
  saveWorkspace();
}

function activate(group, uri) {
  group.active = uri;
  workspace.focus = workspace.groups.indexOf(group);
  update();
}

function closeTab(uri) {
  const group = groupOf(uri);
  if (!group) return;
  const at = group.tabs.indexOf(uri);
  group.tabs.splice(at, 1);
  if (group.preview === uri) group.preview = null;
  if (group.active === uri) group.active = group.tabs[Math.min(at, group.tabs.length - 1)] ?? null;
  dispose(uri);
  update();
}

// Move an open tab into `target`, before the tab `before` (or last).  Moved tabs are kept.
function moveTab(uri, target, before = null) {
  const from = groupOf(uri);
  if (before === uri) return;
  from.tabs.splice(from.tabs.indexOf(uri), 1);
  if (from.preview === uri) from.preview = null;
  if (from.active === uri) from.active = from.tabs.at(-1) ?? null;
  const at = before ? target.tabs.indexOf(before) : -1;
  target.tabs.splice(at < 0 ? target.tabs.length : at, 0, uri);
  target.active = uri;
  workspace.focus = workspace.groups.indexOf(target);
  update();
}

// A tab or explorer item dropped on a pane: into it, or (split) into a new pane on its right.
async function dropUri(uri, group, { split = false, before = null } = {}) {
  if (!groupOf(uri)) {
    try {
      await loadView(uri);
    } catch (error) {
      toast(error.message);
      return;
    }
  }
  let target = group;
  if (split) {
    target = newGroup();
    workspace.groups.splice(workspace.groups.indexOf(group) + 1, 0, target);
  }
  if (groupOf(uri)) moveTab(uri, target, before);
  else openDoc(uri, { preview: false, group: target });
}

function splitRight(group) {
  if (!group.active) return;
  const target = newGroup();
  workspace.groups.splice(workspace.groups.indexOf(group) + 1, 0, target);
  moveTab(group.active, target);
}

function update() {
  // An empty pane closes, unless it is the only one.
  const focused = focusedGroup();
  workspace.groups = workspace.groups.filter((group) => group.tabs.length);
  if (!workspace.groups.length) workspace.groups.push(focused?.tabs.length === 0 ? focused : newGroup());
  workspace.focus = Math.max(0, workspace.groups.indexOf(focused));
  renderEditor();
  syncActive();
  saveWorkspace();
}

// The focused tab decides the #hash, the explorer highlight, the status bar and, if it is a
// question, the tutor's question.  A tutor bound to a closed question moves to an open one.
// Tab bars are left alone, so a click that focused a pane still lands on the tab it pressed.
function syncActive() {
  const view = activeView();
  history.replaceState(null, '', view ? `#${view.uri}` : location.pathname + location.search);
  if (view?.qid) bindChat(view.qid);
  else if (!state.chat || !viewByQid(state.chat)) bindChat([...views.values()].find((other) => other.qid)?.qid ?? null);
  $('#chat-question').textContent = chatTitle();
  workspace.groups.forEach((group, index) => group.el?.classList.toggle('focused', index === workspace.focus && workspace.groups.length > 1));
  for (const tab of editor.querySelectorAll('.tab')) tab.classList.toggle('chatting', views.get(tab.dataset.uri)?.qid === state.chat);
  renderExplorer();
}

function makeGroupElement(group) {
  group.bar = h('div', { class: 'tabbar', role: 'tablist' });
  group.body = h('div', { class: 'group-body' },
    h('div', { class: 'empty' },
      h('p', {}, 'Open a drill topic, a proof or a resource from the explorer on the left.'),
      h('p', {}, h('b', {}, 'Drill'), ' generates a fresh mechanical problem each time and checks it exactly. ',
        h('b', {}, 'Proofs'), state.tutor
          ? ' are the course bank: write the argument (or photograph your paper) and get it reviewed against your course rubric. '
          : ' are the course bank: write your answer, compare it with the reference, and record Pass or Fail. ',
        h('b', {}, 'Resources'), ' are the cheat sheet and course reading material.'),
      h('p', {}, 'Tabs open in panes: drag a tab to the right edge of a pane, or use ⫿, to see two side by side. '
        + (state.tutor ? 'The tutor follows the last problem you worked in and keeps each problem\'s conversation.' : ''))));
  group.el = h('section', { class: 'group' }, group.bar, group.body);
  group.el.addEventListener('pointerdown', () => {
    const index = workspace.groups.indexOf(group);
    if (index !== workspace.focus) {
      workspace.focus = index;
      syncActive();
      saveWorkspace();
    }
  }, true);
  // Drops: on a tab inserts before it; on the bar appends; on the right third of the body splits.
  const zone = (event) => {
    if (event.target.closest('.tabbar')) return { before: event.target.closest('.tab')?.dataset.uri ?? null };
    const box = group.body.getBoundingClientRect();
    return { split: event.clientX > box.left + (box.width * 2) / 3 };
  };
  const clear = () => group.el.classList.remove('drop-into', 'drop-split');
  group.el.addEventListener('dragover', (event) => {
    if (!event.dataTransfer.types.includes(DRAG)) return;
    event.preventDefault();
    const { split } = zone(event);
    group.el.classList.toggle('drop-split', Boolean(split));
    group.el.classList.toggle('drop-into', !split);
  });
  group.el.addEventListener('dragleave', (event) => {
    if (!group.el.contains(event.relatedTarget)) clear();
  });
  group.el.addEventListener('drop', (event) => {
    const uri = event.dataTransfer.getData(DRAG);
    clear();
    if (!uri) return;
    event.preventDefault();
    dropUri(uri, group, zone(event));
  });
  group.sash = h('div', { class: 'sash', role: 'separator', 'aria-orientation': 'vertical', title: 'Drag to resize the panes; double-click evens them' });
  group.sash.addEventListener('pointerdown', (event) => startSash(event, group));
  group.sash.addEventListener('dblclick', () => {
    for (const other of workspace.groups) other.size = 1;
    renderEditor();
    saveWorkspace();
  });
}

// Drag the border between `group` and the pane on its left; sizes are flex-grow shares.
function startSash(event, group) {
  if (event.button !== 0) return;
  event.preventDefault();
  const left = workspace.groups[workspace.groups.indexOf(group) - 1];
  const leftWidth = left.el.getBoundingClientRect().width;
  const both = leftWidth + group.el.getBoundingClientRect().width;
  const shares = left.size + group.size;
  const sash = event.currentTarget;
  sash.setPointerCapture(event.pointerId);
  document.body.classList.add('resizing');
  const move = (moved) => {
    const width = Math.min(both - 240, Math.max(240, leftWidth + moved.clientX - event.clientX));
    left.size = (shares * width) / both;
    group.size = shares - left.size;
    left.el.style.flexGrow = left.size;
    group.el.style.flexGrow = group.size;
  };
  sash.addEventListener('pointermove', move);
  sash.addEventListener('lostpointercapture', () => {
    sash.removeEventListener('pointermove', move);
    document.body.classList.remove('resizing');
    saveWorkspace();
  }, { once: true });
}

function renderTabBar(group) {
  fill(group.bar,
    group.tabs.map((uri) => {
      const view = views.get(uri);
      const classes = ['tab', uri === group.active && 'active', uri === group.preview && 'transient',
        view.qid && view.qid === state.chat && 'chatting'].filter(Boolean).join(' ');
      return h('div', {
        class: classes,
        role: 'tab',
        'aria-selected': String(uri === group.active),
        'data-uri': uri,
        draggable: true,
        title: `${view.tooltip ?? view.title}${uri === group.preview ? ' (preview: double-click to keep)' : ''}`,
        onclick: () => activate(group, uri),
        ondblclick: () => pin(uri),
        onauxclick: (event) => {
          if (event.button === 1) closeTab(uri);
        },
        ondragstart: (event) => {
          event.dataTransfer.setData(DRAG, uri);
          event.dataTransfer.effectAllowed = 'move';
        },
      },
        h('span', { class: 'icon' }, view.icon),
        h('span', { class: 'title' }, view.title),
        h('button', {
          type: 'button',
          class: 'close',
          title: 'Close (middle-click works too)',
          'aria-label': `Close ${view.title}`,
          onclick: (event) => {
            event.stopPropagation();
            closeTab(uri);
          },
        }, '×'));
    }),
    h('span', { class: 'grow' }),
    h('button', {
      type: 'button',
      class: 'ghost split',
      disabled: !group.active,
      title: 'Split right: move this tab into a new pane on the right',
      onclick: () => splitRight(group),
    }, '⫿'));
}

function renderEditor() {
  const scrolls = [...views.values()].map((view) => [view, view.element.scrollTop]);
  const children = [];
  workspace.groups.forEach((group, index) => {
    if (!group.el) makeGroupElement(group);
    if (index) children.push(group.sash);
    children.push(group.el);
    renderTabBar(group);
    for (const uri of group.tabs) {
      const view = views.get(uri);
      if (view.element.parentNode !== group.body) group.body.append(view.element);
      view.element.classList.toggle('active', uri === group.active);
    }
    group.body.firstElementChild.hidden = group.tabs.length > 0;
    group.el.style.flexGrow = group.size;
  });
  const same = children.length === editor.children.length && children.every((child, index) => editor.children[index] === child);
  if (!same) {
    editor.replaceChildren(...children);
    for (const [view, top] of scrolls) view.element.scrollTop = top;
  }
  for (const group of workspace.groups) views.get(group.active)?.onShow?.();
}

// Reopen the tabs and panes of the last visit; tabs that no longer open are dropped.
async function restoreWorkspace() {
  let saved = null;
  try {
    saved = JSON.parse(localStorage.getItem(WORKSPACE_KEY));
  } catch {
    // unreadable: start with one empty pane
  }
  const groups = Array.isArray(saved?.groups) ? saved.groups : [];
  const uris = groups.flatMap((group) => (Array.isArray(group.tabs) ? group.tabs : []));
  await Promise.all(uris.map((uri) => loadView(uri).catch(() => null)));
  workspace.groups = groups.map((group) => {
    const tabs = (Array.isArray(group.tabs) ? group.tabs : []).filter((uri) => views.has(uri));
    return {
      ...newGroup(),
      tabs,
      active: tabs.includes(group.active) ? group.active : tabs[0] ?? null,
      preview: tabs.includes(group.preview) ? group.preview : null,
      size: Number(group.size) > 0 ? Number(group.size) : 1,
    };
  });
  workspace.focus = Math.min(Number(saved?.focus) || 0, Math.max(0, workspace.groups.length - 1));
  if (typeof saved?.chat === 'string' && viewByQid(saved.chat)) bindChat(saved.chat);
  update();
}

// A #hash typed or followed by a link opens that document as a kept tab.
function route() {
  const uri = decodeURIComponent(location.hash.slice(1));
  if (uri && uri !== activeUri()) openDoc(uri, { preview: false });
}

// ---------------------------------------------------------------------------------------
// Layout: foldable sidebar and tutor, resizable tutor; remembered per browser
// ---------------------------------------------------------------------------------------

const appRoot = $('#app');
const chatPane = $('#chat');
const chatResize = $('#chat-resize');
const chatToggle = $('#chat-toggle');
const LAYOUT_KEY = 'practice-layout';

function storedLayout() {
  try {
    return JSON.parse(localStorage.getItem(LAYOUT_KEY)) ?? {};
  } catch {
    return {}; // unreadable entry from an older page: start from the defaults
  }
}

// nav/chat: folded; chatWidth: px, null = the stylesheet's width.
const { nav = false, chat = false, chatWidth = null } = storedLayout();
const layout = { nav, chat, chatWidth };

function applyLayout() {
  appRoot.classList.toggle('nav-collapsed', layout.nav);
  appRoot.classList.toggle('chat-collapsed', layout.chat);
  chatToggle.textContent = layout.chat ? '«' : '»';
  chatToggle.title = `${layout.chat ? 'Show' : 'Hide'} the tutor`;
  chatToggle.setAttribute('aria-label', chatToggle.title);
  chatToggle.setAttribute('aria-expanded', String(!layout.chat));
  for (const toggle of document.querySelectorAll('.nav-toggle')) {
    toggle.textContent = layout.nav ? '»' : '«';
    toggle.title = `${layout.nav ? 'Show' : 'Hide'} the sidebar`;
    toggle.setAttribute('aria-label', toggle.title);
    toggle.setAttribute('aria-expanded', String(!layout.nav));
  }
  if (layout.chatWidth) appRoot.style.setProperty('--chat-w', `${layout.chatWidth}px`);
  else appRoot.style.removeProperty('--chat-w');
}

function saveLayout() {
  applyLayout();
  localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout));
}

function setCollapsed(pane, folded) {
  if (layout[pane] === folded) return;
  layout[pane] = folded;
  saveLayout();
}

// Keep the width the stylesheet's clamp actually allowed, so a nudge from the limit moves at once.
function keepChatWidth() {
  layout.chatWidth = Math.round(chatPane.getBoundingClientRect().width);
  saveLayout();
}

chatResize.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  event.preventDefault();
  chatResize.setPointerCapture(event.pointerId);
  document.body.classList.add('resizing');
  const right = appRoot.getBoundingClientRect().right;
  const move = (moved) => appRoot.style.setProperty('--chat-w', `${Math.round(right - moved.clientX)}px`);
  chatResize.addEventListener('pointermove', move);
  chatResize.addEventListener('lostpointercapture', () => {
    chatResize.removeEventListener('pointermove', move);
    document.body.classList.remove('resizing');
    keepChatWidth();
  }, { once: true });
});
chatResize.addEventListener('keydown', (event) => {
  const step = { ArrowLeft: 24, ArrowRight: -24 }[event.key];
  if (!step) return;
  event.preventDefault();
  appRoot.style.setProperty('--chat-w', `${chatPane.getBoundingClientRect().width + step}px`);
  keepChatWidth();
});
chatResize.addEventListener('dblclick', () => {
  layout.chatWidth = null;
  saveLayout();
});
chatToggle.addEventListener('click', () => setCollapsed('chat', !layout.chat));
for (const toggle of document.querySelectorAll('.nav-toggle')) toggle.addEventListener('click', () => setCollapsed('nav', !layout.nav));
applyLayout();

// ---------------------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------------------

// An activity button shows its explorer view; pressing the one already shown folds the sidebar.
for (const button of document.querySelectorAll('#activity button[data-view]')) {
  button.addEventListener('click', () => {
    if (button.dataset.view === state.view && !layout.nav) {
      setCollapsed('nav', true);
      return;
    }
    setCollapsed('nav', false);
    setView(button.dataset.view);
  });
}
$('#filter-pattern').addEventListener('change', renderBank);
$('#filter-status').addEventListener('change', renderBank);
$('#list-new').addEventListener('click', () => newList());
document.addEventListener('click', (event) => {
  for (const menu of document.querySelectorAll('.lists-menu[open]')) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
$('#chat-question').addEventListener('click', () => {
  const view = viewByQid(state.chat);
  if (view) openDoc(view.uri);
});
$('#chat-attach').append(...chatAttachment.controls);
chatInput.addEventListener('paste', chatAttachment.onPaste);
chatInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    sendChat('chat');
  }
});
$('#composer').addEventListener('submit', (event) => {
  event.preventDefault();
  sendChat('chat');
});
$('#chat-stop').addEventListener('click', stopReply);
modelSelect.addEventListener('change', changeModel);
$('#model-search').addEventListener('submit', (event) => {
  event.preventDefault();
  if (!state.stream && !state.model.pending) loadModels();
});
for (const button of document.querySelectorAll('#quick button')) {
  button.addEventListener('click', () => {
    if (button.dataset.action === 'explain') {
      chatInput.value = 'Explain this step: ';
      chatInput.focus();
    } else {
      sendChat(button.dataset.action);
    }
  });
}
// ⌘/Ctrl with + − 0 zooms a resource tab's pages instead of the whole window.
const ZOOM_KEYS = { '=': 1, '+': 1, '-': -1, '_': -1, '0': 0 };
document.addEventListener('keydown', (event) => {
  if (event.defaultPrevented) return;
  const view = activeView();
  if ((event.ctrlKey || event.metaKey) && !event.altKey && view?.zoom && event.key in ZOOM_KEYS) {
    event.preventDefault();
    view.zoom(ZOOM_KEYS[event.key]);
    return;
  }
  if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) return;
  const focus = document.activeElement;
  if (focus?.matches('input, textarea, select') || focus?.isContentEditable) return;
  activeView()?.keydown?.(event);
});
window.addEventListener('hashchange', route);

setView('drill');
state.chatReady = loadChat();
const startHash = location.hash;
refresh()
  .then(() => { if (state.tutor) loadModels(); })
  .then(restoreWorkspace)
  .then(() => {
    if (startHash) {
      history.replaceState(null, '', startHash);
      route();
    }
  });
