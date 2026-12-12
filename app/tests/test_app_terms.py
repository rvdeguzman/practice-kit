from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Glossary client checks require Node.js")
def test_glossary_decorates_prose_and_math_without_touching_controls():
    source = Path(__file__).resolve().parents[1] / "static" / "terms.js"
    checks = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const trigger = () => ({
  dataset: {}, attributes: {}, events: {}, classes: [],
  classList: { add(...names) { this.owner.classes.push(...names); } },
  setAttribute(key, value) { this.attributes[key] = value; },
  addEventListener(key, callback) { this.events[key] = callback; },
});
function element() {
  const node = trigger();
  node.classList.owner = node;
  return node;
}
const text = (value, blocked = false) => ({
  textContent: value,
  parentElement: { closest: () => blocked ? {} : null },
  replaceWith(fragment) { this.replacement = fragment.children; },
});
const math = (tex, blocked = false) => Object.assign(element(), {
  closest: () => blocked ? {} : null,
  querySelector: () => ({ textContent: tex }),
});
global.window = {};
global.NodeFilter = { SHOW_TEXT: 4, FILTER_REJECT: 2, FILTER_ACCEPT: 1 };
// A small DOM port: tests inspect the resulting visible nodes and public trigger metadata.
global.document = {
  createElement: element,
  createTextNode: value => ({ textContent: value }),
  createDocumentFragment: () => ({ children: [], append(...nodes) { this.children.push(...nodes); } }),
  createTreeWalker(root, _, filter) {
    const nodes = root.nodes.filter(node => filter.acceptNode(node) === NodeFilter.FILTER_ACCEPT);
    let index = -1;
    return { nextNode() { this.currentNode = nodes[++index]; return Boolean(this.currentNode); } };
  },
};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const terms = [
  { id:'map', name:'Map', words:['linear map', 'LM'], tex:['v'] },
  { id:'kernel', name:'Kernel', words:['kernel'], tex:['\\vec{x}'] },
  { id:'special', name:'Special', words:['a+b'], tex:['\\theta'] },
];
const nodes = [
  text('A LINEAR MAP and linear map; LM stays unlinked after the first.'),
  text('Kernelized is not kernel. A kernel is useful. a+b is a literal phrase, not a regex.'),
  ...['a', 'code', 'pre', 'input', 'textarea', 'select', 'contenteditable', 'linked'].map(() => text('kernel linear map', true)),
];
const formulas = [math('v'), math('\\varphi + \\vec{n} + v_p'), math('v + \\vec{x}'), math('v', true)];
const root = {
  nodes, closest: () => null,
  querySelectorAll: selector => selector === '[data-term]' ? [] : formulas,
};
window.practice.terms.decorate(root, terms, () => {});
const linked = nodes.flatMap(node => node.replacement || []).filter(node => node.dataset?.term);
assert.deepEqual(linked.map(node => [node.dataset.term, node.textContent]), [
  ['map', 'LINEAR MAP'], ['kernel', 'kernel'], ['special', 'a+b'],
]);
assert.equal(nodes[0].replacement.map(node => node.textContent).join(''), nodes[0].textContent);
assert.equal(nodes[1].replacement.map(node => node.textContent).join(''), nodes[1].textContent);
assert.ok(nodes.slice(2).every(node => !node.replacement));
assert.equal(formulas[0].attributes['aria-label'], 'Explain Map');
assert.equal(formulas[1].attributes['aria-label'], undefined, 'a letter inside a TeX command is not a symbol');
assert.equal(formulas[2].attributes['aria-label'], 'Explain Map, Kernel', 'a formula offers the complete legend');
assert.equal(formulas[3].attributes['aria-label'], undefined, 'linked/code math is not decorated');
assert.equal(linked[0].tabIndex, 0);
assert.equal(linked[0].attributes['aria-haspopup'], 'dialog');
// Touch can leave a target without ever hovering or opening a popup.
linked[0].events.pointerleave();
const protectedRoot = { closest: () => ({}), querySelectorAll: () => { throw Error('must not walk composer/popover'); } };
window.practice.terms.decorate(protectedRoot, terms, () => {});
"""
    subprocess.run(["node", "-e", checks, str(source)], check=True, capture_output=True, text=True)
