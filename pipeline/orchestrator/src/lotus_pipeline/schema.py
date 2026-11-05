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
_API_UNSUPPORTED = {"minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems", "pattern"}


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
        "from": _nullable(STR),
        "to": _nullable(STR),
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
