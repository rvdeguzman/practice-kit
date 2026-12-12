from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Quiz UI logic checks require Node.js")
def test_quiz_scopes_keep_repeated_statements_separate():
    source = Path(__file__).resolve().parents[1] / "static" / "quiz.js"
    checks = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const catalog = {
  skills: { theory: 'Concepts', 'any/id': 'Applications' },
  topics: [
    { key: 'facts', title: 'Facts', kind: 'quiz', pattern: 'theory' },
    { key: 'calculation', title: 'Quick calculation', kind: 'quiz', pattern: 'any/id', computed: true },
    { key: 'repeated', title: 'Repeated statements', kind: 'quiz', pattern: 'theory', separate: true },
    { key: 'other', title: 'Other repeated statements', kind: 'quiz', pattern: 'unused', separate: true },
    { key: 'drill', kind: 'drill', pattern: 'theory' },
  ],
};
const keys = scope => quizTopics(catalog, scope).map(topic => topic.key);
assert.deepEqual(quizScopes(catalog), ['theory', 'all', 'topic/repeated', 'topic/other', 'pattern/theory', 'pattern/any/id']);
assert.deepEqual(keys('theory'), ['facts']);
assert.deepEqual(keys('all'), ['facts', 'calculation']);
assert.deepEqual(keys('pattern/theory'), ['facts']);
assert.deepEqual(keys('pattern/any/id'), ['calculation']);
assert.deepEqual(keys('topic/repeated'), ['repeated']);
assert.deepEqual(keys('topic/other'), ['other']);
assert.equal(quizScopeName(catalog, 'topic/repeated'), 'Repeated statements');
assert.equal(quizScopeName(catalog, 'pattern/theory'), 'theory Concepts');
assert.equal(quizScopeName(catalog, 'pattern/any/id'), 'any/id Applications');
assert.deepEqual(quizScopes({ topics: [] }), []);
assert.deepEqual(quizTopics({ topics: [] }, 'all'), []);
const grouped = { topics: catalog.topics.map(t => ({ ...t, group: 'Graphs' })) };
assert.deepEqual(quizTopics(grouped, 'group/Graphs').map(t => t.key), ['facts', 'calculation']);
assert.deepEqual(quizScopes(grouped).filter(s => s.startsWith('group/')), ['group/Graphs']);
assert.equal(quizScopeName(grouped, 'group/Graphs'), 'Graphs');
assert.deepEqual(quizTopics(grouped, 'pattern/theory').map(t => t.key), ['facts']);
const onlySeparate = { topics: [catalog.topics[2]], skills: {} };
assert.deepEqual(quizScopes(onlySeparate), ['theory', 'all', 'topic/repeated']);
assert.deepEqual(quizTopics(onlySeparate, 'all'), []);
assert.deepEqual(quizTopics(onlySeparate, 'topic/repeated').map(topic => topic.key), ['repeated']);
"""
    subprocess.run(["node", "-e", checks, str(source)], check=True, capture_output=True, text=True)
