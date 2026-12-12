'use strict';

function quizTopics(catalog, scope) {
  return catalog.topics.filter((topic) => {
    if (topic.kind !== 'quiz') return false;
    if (scope.startsWith('topic/')) return topic.separate && topic.key === scope.slice(6);
    if (topic.separate) return false;
    if (scope === 'all') return true;
    if (scope === 'theory') return !topic.computed;
    if (scope.startsWith('group/')) return topic.group === scope.slice(6);
    return topic.pattern === scope.slice(8);
  });
}

function quizScopes(catalog) {
  const topics = catalog.topics.filter((topic) => topic.kind === 'quiz');
  if (!topics.length) return [];
  return ['theory', 'all',
    ...new Set(topics.filter((topic) => !topic.separate && topic.group).map((topic) => `group/${topic.group}`)),
    ...topics.filter((topic) => topic.separate).map((topic) => `topic/${topic.key}`),
    ...new Set(topics.filter((topic) => !topic.separate).map((topic) => `pattern/${topic.pattern}`))];
}

function quizScopeName(catalog, scope) {
  if (scope === 'theory') return 'Theory only (no computation)';
  if (scope === 'all') return 'Mixed (all patterns)';
  if (scope.startsWith('group/')) return scope.slice(6);
  if (scope.startsWith('topic/')) return catalog.topics.find((topic) => topic.key === scope.slice(6))?.title ?? scope.slice(6);
  const pattern = scope.slice(8);
  return `${pattern} ${catalog.skills[pattern] || ''}`.trim();
}
