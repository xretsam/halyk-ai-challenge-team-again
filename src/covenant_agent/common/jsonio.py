"""Strict JSON rendering for calculation and submission boundaries.

The standard :mod:`json` encoder does not support ``Decimal``. Converting a
``Decimal`` to ``float`` first would reintroduce binary floating-point at the
last and most visible boundary of the pipeline. This module renders a small,
closed set of JSON-compatible Python values and writes Decimal values directly
as JSON number tokens.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from covenant_agent.common.exceptions import SerializationError


def _render(value: Any, *, level: int) -> str:
    indentation = "  " * level
    child_indentation = "  " * (level + 1)

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SerializationError("non-finite Decimal values are forbidden in JSON output")
        return format(value, "f")
    if isinstance(value, float):
        raise SerializationError("binary floats are forbidden in exact JSON output")
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        if not value:
            return "{}"
        rendered: list[str] = []
        for key, item in value.items():
            if not isinstance(key, str):
                raise SerializationError("JSON object keys must be strings")
            rendered_key = json.dumps(key, ensure_ascii=False)
            rendered_value = _render(item, level=level + 1)
            rendered.append(f"{child_indentation}{rendered_key}: {rendered_value}")
        return "{\n" + ",\n".join(rendered) + f"\n{indentation}}}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        rendered = [
            f"{child_indentation}{_render(item, level=level + 1)}" for item in value
        ]
        return "[\n" + ",\n".join(rendered) + f"\n{indentation}]"
    raise SerializationError(f"unsupported exact JSON value: {type(value).__name__}")


def dumps_decimal_json(value: Any) -> str:
    """Render deterministic, indented JSON without converting Decimal to float."""

    return _render(value, level=0) + "\n"
