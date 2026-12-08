'use strict';

function quizTopics(catalog, scope) {
  return catalog.topics.filter((topic) => topic.kind === 'quiz' && (
    scope.startsWith('topic/') ? topic.separate && topic.key === scope.slice(6)
      : !topic.separate && (scope === 'all' || (scope === 'theory' ? !topic.computed : topic.pattern === scope.slice(8)))));
}

function quizScopes(catalog) {
  const topics = catalog.topics.filter((topic) => topic.kind === 'quiz');
  if (!topics.length) return [];
  return ['theory', 'all', ...topics.filter((topic) => topic.separate).map((topic) => `topic/${topic.key}`),
    ...new Set(topics.filter((topic) => !topic.separate).map((topic) => `pattern/${topic.pattern}`))];
}

function quizScopeName(catalog, scope) {
  if (scope === 'theory') return 'Theory only (no computation)';
  if (scope === 'all') return 'Mixed (all patterns)';
  if (scope.startsWith('topic/')) return catalog.topics.find((topic) => topic.key === scope.slice(6))?.title ?? scope.slice(6);
  const pattern = scope.slice(8);
  return `${pattern} ${catalog.skills[pattern] || ''}`.trim();
}
