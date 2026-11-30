"""Gemini client that returns schema-validated JSON."""

from __future__ import annotations

import json
from typing import Protocol

from docheal.retry import with_retry


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def complete_json(self, task: str, system: str, prompt: str, schema: dict) -> dict: ...


class GeminiLLM:
    def __init__(self, api_key: str, model: str, thinking_level: str = "medium"):
        from google import genai
        from google.genai import types

        # A stuck request must not hang the CI job (timeout is in milliseconds).
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=300_000))
        self.model = model
        self.thinking_level = thinking_level

    def complete_json(self, task: str, system: str, prompt: str, schema: dict) -> dict:
        from google.genai import types

        options: dict = {
            "system_instruction": system,
            "response_mime_type": "application/json",
            "response_json_schema": schema,
            "max_output_tokens": 32_000,  # includes thinking tokens
        }
        if self.model.startswith("gemini-3"):
            options["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking_level)
        try:
            response = with_retry(lambda: self.client.models.generate_content(
                model=self.model, contents=prompt, config=types.GenerateContentConfig(**options)
            ))
        except Exception as exc:
            raise LLMError(f"Gemini request failed during {task}: {str(exc)[:300]}") from exc

        candidates = response.candidates or []
        if not candidates:
            raise LLMError(f"Gemini returned no answer during {task} (prompt blocked)")
        finish = getattr(candidates[0].finish_reason, "name", str(candidates[0].finish_reason))
        if finish != "STOP":
            raise LLMError(f"Gemini stopped early during {task}: {finish}")
        return parse_json(response.text or "", schema, task)


def parse_json(text: str, schema: dict, task: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise LLMError(f"invalid JSON from model during {task}") from exc
    problem = _mismatch(data, schema, "$")
    if problem:
        raise LLMError(f"model output does not match schema during {task}: {problem}")
    return data


def _mismatch(value, schema: dict, where: str) -> str | None:
    """Minimal check of the schema subset used in prompts.py."""
    kind = schema["type"]
    types_ = {"object": dict, "array": list, "string": str, "boolean": bool, "number": (int, float)}
    if not isinstance(value, types_[kind]) or (kind == "number" and isinstance(value, bool)):
        return f"{where} is not a {kind}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{where} is not one of {schema['enum']}"
    if kind == "object":
        for key in schema.get("required", []):
            if key not in value:
                return f"{where}.{key} is missing"
        for key, sub in schema.get("properties", {}).items():
            if key in value and (problem := _mismatch(value[key], sub, f"{where}.{key}")):
                return problem
    if kind == "array":
        for i, item in enumerate(value):
            if problem := _mismatch(item, schema["items"], f"{where}[{i}]"):
                return problem
    return None
