"""JSON Schemas for every agent output, and a small stdlib validator for them.

The same schema is sent to the model as a structured-output format (minus the
keywords the API does not support, see `for_api`) and enforced locally in full,
so length and range limits still hold even though the API ignores them.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from .intents import ENTITY_NAMES, INTENT_NAMES

BLOCK_ALLOWLIST = (
    "core/heading",
    "core/paragraph",
    "core/list",
    "core/list-item",
    "core/quote",
    "core/image",
    "core/shortcode",
    "core/separator",
)
PLAN_OPS = ("set_setting", "set_post_meta", "upsert_post_blocks", "create_draft", "set_featured_image", "escalate")

# Keywords the structured-output API rejects; they are validated locally instead.
_API_UNSUPPORTED = {"minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems", "pattern", "x-keep-null"}

# Marks a nullable property where "" is a real value (a setting cleared to empty), so api_shape()
# must keep `null` as the "does not apply" value instead of mapping "" to it.
_KEEP_NULL = "x-keep-null"


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


STR = {"type": "string"}
STR_LIST = {"type": "array", "items": STR}
ENTITY_VALUE = {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "null"}]}

INTAKE_SCHEMA = _obj(
    {
        "requests": {
            "type": "array",
            "minItems": 1,
            "maxItems": 5,
            "items": _obj(
                {
                    "intent": {"type": "string", "enum": list(INTENT_NAMES)},
                    "entities": _obj({name: ENTITY_VALUE for name in ENTITY_NAMES}, required=[]),
                    "quotes": STR_LIST,
                    "missing": {"type": "array", "items": {"type": "string", "enum": list(ENTITY_NAMES)}},
                    "clarifying_question": _nullable(STR),
                }
            ),
        },
        "injection_suspected": {"type": "boolean"},
    }
)

# What the model is asked to produce for intake. Union-typed and optional properties both make the
# API's structured-output compilation expensive (unions are capped at 16 per schema, and a schema with
# ~two dozen optional properties did not return at all), and INTAKE_SCHEMA has one of each per entity.
# So the model sends entities as a list of {name, value} string pairs and "no question" as "", with
# every property required; normalize_intake() rebuilds the INTAKE_SCHEMA shape before validation.
INTAKE_API_SCHEMA = copy.deepcopy(INTAKE_SCHEMA)
_INTAKE_API_ITEM = INTAKE_API_SCHEMA["properties"]["requests"]["items"]["properties"]
_INTAKE_API_ITEM["entities"] = {
    "type": "array",
    "items": _obj({"name": {"type": "string", "enum": list(ENTITY_NAMES)}, "value": STR}),
}
_INTAKE_API_ITEM["clarifying_question"] = STR

CONTEXT_SCHEMA = _obj(
    {
        "queries": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string", "maxLength": 120}},
        "injection_suspected": {"type": "boolean"},
    }
)

BLOCK_SCHEMA = _obj(
    {
        "name": {"type": "string", "enum": [name for name in BLOCK_ALLOWLIST if name != "core/list-item"]},
        "text": _nullable(STR),
        "level": _nullable({"type": "integer", "minimum": 2, "maximum": 4}),
        "items": _nullable(STR_LIST),
        "url": _nullable(STR),
        "alt": _nullable(STR),
        "media_id": _nullable({"type": "integer", "minimum": 1}),
        "citation": _nullable(STR),
    },
    required=["name"],
)

PLAN_OP_SCHEMA = _obj(
    {
        "op": {"type": "string", "enum": list(PLAN_OPS)},
        "key": _nullable(STR),
        "from": {**_nullable(STR), _KEEP_NULL: True},
        "to": {**_nullable(STR), _KEEP_NULL: True},
        "post_id": _nullable({"type": "integer", "minimum": 1}),
        "base_rev": _nullable({"type": "integer", "minimum": 0}),
        "title": _nullable(STR),
        "blocks": _nullable({"type": "array", "items": BLOCK_SCHEMA}),
        "brief": _nullable(STR),
        "description": _nullable(STR),
        "evidence": STR_LIST,
    },
    required=["op", "evidence"],
)

PLAN_SCHEMA = _obj(
    {
        "tier": {"type": "integer", "enum": [0, 1, 2]},
        "ops": {"type": "array", "minItems": 1, "maxItems": 20, "items": PLAN_OP_SCHEMA},
        "side_effects": {"type": "array", "items": _obj({"ref": STR, "text": STR, "suggestion": STR})},
        "constraints_applied": STR_LIST,
        "rationale": {"type": "string", "maxLength": 600},
        "injection_suspected": {"type": "boolean"},
    }
)

_CRITERION = _obj({"result": {"type": "string", "enum": ["PASS", "FAIL"]}, "evidence": STR})
VERDICT_SCHEMA = _obj(
    {
        "criteria": _obj({f"C{i}": _CRITERION for i in range(1, 7)}),
        "overall": {"type": "string", "enum": ["PASS", "FAIL"]},
        "fix_hint": _nullable(STR),
        "injection_suspected": {"type": "boolean"},
    }
)

NOTIFIER_SCHEMA = _obj(
    {
        "headline": {"type": "string", "maxLength": 90},
        "where": {"type": "string", "maxLength": 120},
        "heads_up": _nullable({"type": "string", "maxLength": 240}),
        "question": _nullable({"type": "string", "maxLength": 200}),
    }
)


def for_api(schema: dict[str, Any]) -> dict[str, Any]:
    """Copy of `schema` without keywords the structured-output API does not accept."""

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: strip(value) for key, value in node.items() if key not in _API_UNSUPPORTED}
        if isinstance(node, list):
            return [strip(item) for item in node]
        return node

    return strip(copy.deepcopy(schema))


def _null_branch(node: Any) -> dict[str, Any] | None:
    """The non-null schema of a nullable `anyOf: [X, {"type": "null"}]`, else None."""
    if isinstance(node, dict) and isinstance(node.get("anyOf"), list) and len(node["anyOf"]) == 2:
        branches = [b for b in node["anyOf"] if b != {"type": "null"}]
        if len(branches) == 1:
            return branches[0]
    return None


_NOT_APPLICABLE = {
    "string": "Use an empty string when this does not apply.",
    "integer": "Use -1 when this does not apply.",
    "array": "Use an empty list when this does not apply.",
}


def api_shape(schema: dict[str, Any]) -> dict[str, Any]:
    """Copy of `schema` that the structured-output API compiles quickly.

    Optional and nullable (union) properties make compilation expensive: a schema with a few dozen
    of them timed out live. Here every object property is required and every nullable property
    `anyOf: [X, null]` becomes plain X whose description names a "does not apply" value ("", -1,
    []). from_api_shape() turns those values back into None, so the local schema stays the contract.
    Unions that are not simply nullable are left alone.
    """

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        inner = _null_branch(node)
        if inner is not None and node.get(_KEEP_NULL):
            return {key: walk(value) for key, value in node.items()}
        if inner is not None:
            flat = walk(inner)
            hint = _NOT_APPLICABLE.get(flat.get("type")) if isinstance(flat.get("type"), str) else None
            if hint:
                flat = {**flat, "description": hint}
            return flat
        out = {key: walk(value) for key, value in node.items()}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
        return out

    return walk(copy.deepcopy(schema))


def from_api_shape(data: Any, schema: dict[str, Any]) -> Any:
    """Undo api_shape(): "does not apply" values of nullable properties become None again.

    Strings "" (or the words "null"/"none") and lists [] become None; integers below the local minimum (or below 0 when there is
    none, i.e. the -1 sentinel) become None. Anything else is returned unchanged for validation.
    """
    inner = _null_branch(schema)
    if inner is not None:
        kind = inner.get("type")
        if data is None or schema.get(_KEEP_NULL):
            return data
        # Small models sometimes spell "does not apply" out as the word null; it is never a real value here.
        if kind == "string" and isinstance(data, str) and data.strip().lower() in ("", "null", "none"):
            return None
        if kind == "array" and data == []:
            return None
        if kind == "integer" and isinstance(data, int) and not isinstance(data, bool):
            if data < inner.get("minimum", 0):
                return None
        return from_api_shape(data, inner)
    if isinstance(data, dict) and schema.get("type") == "object":
        props = schema.get("properties", {})
        return {key: from_api_shape(value, props[key]) if key in props else value for key, value in data.items()}
    if isinstance(data, list) and isinstance(schema.get("items"), dict):
        return [from_api_shape(item, schema["items"]) for item in data]
    return data


def validate(instance: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Return human-readable violations of the supported JSON Schema subset."""
    if "anyOf" in schema:
        if any(not validate(instance, option, path) for option in schema["anyOf"]):
            return []
        return [f"{path}: does not match any allowed shape"]

    errors: list[str] = []
    expected = schema.get("type")
    if expected and not _type_ok(instance, expected):
        return [f"{path}: expected {expected}"]
    if "enum" in schema and instance not in schema["enum"]:
        return [f"{path}: {instance!r} is not one of {schema['enum']}"]

    if isinstance(instance, str):
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']} characters ({len(instance)})")
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']} characters")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: does not match {schema['pattern']}")
    elif isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")
    elif isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: allows at most {schema['maxItems']} items")
        for index, item in enumerate(instance):
            errors.extend(validate(item, schema.get("items", {}), f"{path}[{index}]"))
    elif isinstance(instance, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in instance:
                errors.append(f"{path}: missing required property {name!r}")
        for name, value in instance.items():
            if name in properties:
                errors.extend(validate(value, properties[name], f"{path}.{name}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected property {name!r}")
    return errors


def _type_ok(instance: Any, expected: str) -> bool:
    if expected == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if expected == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    return isinstance(instance, _PY_TYPES[expected])


_PY_TYPES = {"string": str, "boolean": bool, "object": dict, "array": list, "null": type(None)}
