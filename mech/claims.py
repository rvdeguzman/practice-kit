"""Quiz questions for `tools/grounding.py audit`: one per statement family of each theory quiz.

Computed quizzes are left out: code decides their answers, and no source states them.
"""

from __future__ import annotations

from .core import TOPICS
from .quiz import TRUE_FALSE, family_of

SEEDS = range(300)  # the seeds the property tests cover


def claims() -> list[dict]:
    import course.drills  # noqa: F401  registers the course's topics

    found = []
    for topic in TOPICS.values():
        if topic.kind != "quiz" or topic.computed:
            continue
        families: set[int | None] = set()
        for seed in SEEDS:
            family = family_of(topic.generate, seed)
            if family in families:
                continue
            families.add(family)
            problem = topic.generate(seed)
            options = problem.fields[0].choices
            correct = options.index(problem.answer.strip("*"))
            if options == TRUE_FALSE:
                prompt, choices = problem.text_prompt(), ["TRUE", "FALSE"]
            else:
                choices = [chr(ord("A") + i) for i in range(len(options))]
                prompt = "\n".join([problem.text_prompt(), *(f"{c}) {o}" for c, o in zip(choices, options))])
            found.append({
                "id": problem.id,
                "prompt": prompt,
                "choices": choices,
                "key": choices[correct],
                "where": f"{topic.title} ({topic.pattern}, {topic.lectures})",
            })
            if family is None:  # numbers vary but the statement does not: one sample is enough
                break
    return found
