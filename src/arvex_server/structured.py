"""Local validation for model steps and external tool schemas."""

import json
from math import isfinite

from jsonschema import Draft202012Validator, SchemaError, ValidationError
from jsonschema.validators import validator_for
from referencing import Registry
from referencing.exceptions import Unresolvable

from .settings import ArvexError
from .tools.file_manager import FILE_OPERATIONS


STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["continue", "final"]},
        "text": {"type": "string"},
    },
    "required": ["status", "text"],
    "additionalProperties": False,
}
FILE_STEP_SCHEMA = {
    **STEP_SCHEMA,
    "properties": {
        **STEP_SCHEMA["properties"],
        "status": {"type": "string", "enum": ["continue", "final", *FILE_OPERATIONS]},
        "path": {"type": "string"},
        "content": {"type": "string"},
    },
    "required": ["status", "text", "path", "content"],
}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON property.")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Non-finite JSON number.")


def _finite_float(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError("Non-finite JSON number.")
    return number


def parse_json(text):
    """Consume exactly one JSON value, without ambiguous keys or NaN/Infinity."""
    return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant, parse_float=_finite_float)


def validate_json(value, schema, *, error):
    """Validate without fetching references from untrusted tool definitions."""
    try:
        json.dumps(value, allow_nan=False)
        if not isinstance(schema, (dict, bool)):
            raise ArvexError(error)
        explicit_dialect = isinstance(schema, dict) and "$schema" in schema
        validator = validator_for(schema, default=None if explicit_dialect else Draft202012Validator)
        if validator is None:
            raise ArvexError(error)
        validator.check_schema(schema)
        validator(schema, registry=Registry()).validate(value)
    except (SchemaError, ValidationError, Unresolvable, TypeError, ValueError, RecursionError):
        raise ArvexError(error) from None
    return value


def validate_step(step, schema=STEP_SCHEMA, *, claude=False):
    # Claude documents case variations in enum strings. Normalize only the
    # operation field, then enforce the exact requested schema locally.
    if claude and isinstance(step, dict) and isinstance(step.get("status"), str):
        step = {**step, "status": step["status"].lower()}
    return validate_json(step, schema, error="The model returned an invalid structured step.")
