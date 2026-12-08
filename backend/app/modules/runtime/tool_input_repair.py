"""Small, schema-directed repair for common model JSON type slips.

This follows OpenCode's tool-input repair philosophy: only make changes the
schema makes unambiguous. Truncated JSON is never repaired here; it is handled
by the runtime as an incomplete tool call/continuation.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

_MAX_DEPTH = 6


def _types(schema: Mapping[str, Any]) -> set[str]:
    value = schema.get("type")
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {str(item) for item in value if isinstance(item, str)}
    return set()


def _parse_json_container(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except ValueError:
        return value


def _repair(
    value: Any,
    schema: Mapping[str, Any],
    root: Mapping[str, Any],
    depth: int,
) -> tuple[Any, bool]:
    if depth > _MAX_DEPTH:
        return value, False
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref.split("/", 2)[-1]
        defs = root.get("$defs") or root.get("definitions") or {}
        if isinstance(defs, Mapping) and isinstance(defs.get(name), Mapping):
            return _repair(value, defs[name], root, depth + 1)

    for key in ("anyOf", "oneOf"):
        branches = schema.get(key)
        if isinstance(branches, list):
            for branch in branches:
                if not isinstance(branch, Mapping):
                    continue
                branch_types = _types(branch)
                if not branch_types or type(value).__name__ in {
                    "dict" if "object" in branch_types else "",
                    "list" if "array" in branch_types else "",
                    "bool" if "boolean" in branch_types else "",
                    "int" if "integer" in branch_types else "",
                    "float" if "number" in branch_types else "",
                }:
                    return _repair(value, branch, root, depth + 1)
            return value, False

    types = _types(schema)
    if "object" in types:
        parsed = _parse_json_container(value)
        if not isinstance(parsed, Mapping):
            return value, False
        changed = parsed is not value
        properties = schema.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        required = {
            str(item) for item in (schema.get("required") or []) if isinstance(item, str)
        }
        closed = schema.get("additionalProperties") is False
        result: dict[str, Any] = {}
        for key, item in parsed.items():
            child = properties.get(key)
            if not isinstance(child, Mapping):
                extra_schema = schema.get("additionalProperties")
                if isinstance(extra_schema, Mapping):
                    repaired, child_changed = _repair(
                        item, extra_schema, root, depth + 1
                    )
                    result[str(key)] = repaired
                    changed = changed or child_changed
                    continue
                if closed:
                    changed = True
                    continue
                result[str(key)] = item
                continue
            repaired, child_changed = _repair(item, child, root, depth + 1)
            if (
                not child_changed
                and str(key) not in required
                and repaired is None
            ):
                changed = True
                continue
            if (
                not child_changed
                and str(key) not in required
                and repaired == {}
                and "object" not in _types(child)
            ):
                changed = True
                continue
            result[str(key)] = repaired
            changed = changed or child_changed
        return result, changed

    if "array" in types:
        parsed = _parse_json_container(value)
        if not isinstance(parsed, list):
            return value, False
        changed = parsed is not value
        prefix = schema.get("prefixItems")
        items_schema = schema.get("items")
        result: list[Any] = []
        for index, item in enumerate(parsed):
            child_schema = (
                prefix[index]
                if isinstance(prefix, list)
                and index < len(prefix)
                and isinstance(prefix[index], Mapping)
                else items_schema
            )
            if isinstance(child_schema, Mapping):
                repaired, child_changed = _repair(
                    item, child_schema, root, depth + 1
                )
                result.append(repaired)
                changed = changed or child_changed
            else:
                result.append(item)
        return result, changed

    if "boolean" in types and isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True, True
        if lowered == "false":
            return False, True
        return value, False

    if ("integer" in types or "number" in types) and isinstance(value, str):
        text = value.strip()
        if not text:
            return value, False
        try:
            parsed = float(text)
        except ValueError:
            return value, False
        if not parsed.is_integer() and "integer" in types:
            return value, False
        if "integer" in types:
            return int(parsed), True
        return parsed, True

    return value, False


def repair_tool_arguments(
    arguments: Mapping[str, Any], schema: Mapping[str, Any] | None
) -> tuple[dict[str, Any], bool]:
    """Return ``(arguments, changed)`` without inventing missing fields."""

    if not schema or not isinstance(arguments, Mapping):
        return dict(arguments or {}), False
    repaired, changed = _repair(dict(arguments), schema, schema, 0)
    return (dict(repaired) if isinstance(repaired, Mapping) else dict(arguments)), changed


__all__ = ["repair_tool_arguments"]
