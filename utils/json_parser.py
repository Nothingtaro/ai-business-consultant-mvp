"""Rendering, plus the one parsing path that is still reachable.

Most of this module was deleted in the migration to the Claude Messages API:
the API enforces the schema server-side, so `call_agent` returns an already
validated instance and the old strip-fences / count-braces / `json.loads`
routine was dead code.

`parse_model_json` brings a narrow version of it back, for a failure the
server-side path cannot handle on its own. Structured outputs compile the JSON
schema into a decoding grammar, and that compiler has a budget: past it the API
rejects the request outright with `Schema is too complex` or `Grammar
compilation timed out`. The budget is not a documented size limit and is not
even deterministic — the same schema has been observed failing on one request
and compiling on the next. `utils/llm_client.py` therefore retries such a
request with the grammar dropped and the schema moved into the prompt, and this
is what reads the result.

This is not the speculative safety net the old code was. It is on the far side
of a specific, reproducible 400, and it is covered by tests.
"""

from __future__ import annotations

import json
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError


ModelT = TypeVar("ModelT", bound=BaseModel)


class JsonParsingError(ValueError):
    """Model output that could not be read as the expected schema."""

    def __init__(self, message: str, raw_output: str = "") -> None:
        self.raw_output = raw_output
        super().__init__(message)


def model_to_markdown(model: BaseModel) -> str:
    """An agent's output as later agents read it: compact JSON, with null and
    empty fields left out. Every token here is re-read by each downstream
    agent (the critic read ~118K tokens in a logged Sonnet run), and
    `indent=2` whitespace plus empty fields were a large share of it."""
    json_text = json.dumps(_drop_empty(model.model_dump(mode="json")), ensure_ascii=False, separators=(",", ":"))
    return f"```json\n{json_text}\n```"


def _drop_empty(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {key: _drop_empty(item) for key, item in value.items()}
        return {key: item for key, item in cleaned.items() if item not in (None, "", [], {})}
    if isinstance(value, list):
        return [_drop_empty(item) for item in value]
    return value


def parse_model_json(text: str, model: type[ModelT]) -> ModelT:
    """Validate the first complete JSON object in `text` against `model`."""
    payload = _extract_json_object(text)
    if payload is None:
        raise JsonParsingError(
            f"No JSON object found in the response for `{model.__name__}`.",
            raw_output=text,
        )
    try:
        return model.model_validate(json.loads(payload))
    except json.JSONDecodeError as exc:
        raise JsonParsingError(
            f"The response for `{model.__name__}` was not valid JSON: {exc}.",
            raw_output=text,
        ) from exc
    except ValidationError as exc:
        raise JsonParsingError(
            f"The response did not satisfy `{model.__name__}`: {exc}.",
            raw_output=text,
        ) from exc


def _extract_json_object(text: str) -> str | None:
    """Return the first brace-balanced object, ignoring braces inside strings.

    Models wrap JSON in prose or ```json fences often enough that slicing on the
    first `{` and last `}` is not good enough — a trailing sentence containing a
    brace breaks it.
    """
    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None
