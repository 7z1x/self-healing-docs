class ScriptedLLM:
    """Test double: returns queued answers per task and records the prompts."""

    def __init__(self, **answers):
        self.answers = {k: list(v) if isinstance(v, list) else v for k, v in answers.items()}
        self.calls: list[tuple[str, str, str]] = []

    def complete_json(self, task, system, prompt, schema):
        from docheal.llm import parse_json

        self.calls.append((task, system, prompt))
        answer = self.answers[task]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if callable(answer):
            answer = answer(prompt)
        if isinstance(answer, Exception):
            raise answer
        import json

        return parse_json(json.dumps(answer), schema, task)

    @property
    def tasks(self):
        return [c[0] for c in self.calls]


def stale(confidence=0.97, complexity="simple", diagnosis="`timeout` was renamed"):
    return {"is_stale": True, "confidence": confidence, "complexity": complexity, "diagnosis": diagnosis}


def accurate(confidence=0.95):
    return {"is_stale": False, "confidence": confidence, "complexity": "simple", "diagnosis": "still true"}


def edit(old, new):
    return {"edits": [{"old_text": old, "new_text": new}], "notes": ""}


def approved(confidence=0.95, **overrides):
    return {
        "accurate": True, "preserved_correct_content": True, "style_consistent": True,
        "confidence": confidence, "issues": [], **overrides,
    }
