"""Small strict structural helpers shared by every model parser.

The helpers deliberately implement JSON Schema's structural role by hand so the
runtime never depends on a third-party schema engine and never coerces types.
"""

from .errors import (
    E_STRUCT_MISSING_FIELD,
    E_STRUCT_TYPE,
    E_STRUCT_UNKNOWN_FIELD,
    E_VALUE_EMPTY,
    E_VALUE_ENUM,
    E_VALUE_RANGE,
    E_VALUE_UUID,
    EfsError,
    fail,
)

_MAX_INT = 2 ** 63 - 1


def pointer(path, token):
    """Append one token to a JSON-Pointer-like path."""
    token = str(token).replace("~", "~0").replace("/", "~1")
    return "%s/%s" % (path, token)


def require_object(value, path):
    if type(value) is not dict:
        fail(E_STRUCT_TYPE, path, "expected a JSON object")
    return value


def require_array(value, path):
    if type(value) is not list:
        fail(E_STRUCT_TYPE, path, "expected a JSON array")
    return value


def require_text(value, path):
    if type(value) is not str:
        fail(E_STRUCT_TYPE, path, "expected a string")
    if value.strip() == "":
        fail(E_VALUE_EMPTY, path, "text must not be empty or whitespace")
    return value


def require_bool(value, path):
    if type(value) is not bool:
        fail(E_STRUCT_TYPE, path, "expected a boolean")
    return value


def require_int(value, path, minimum=None, maximum=None):
    if type(value) is not int:
        fail(E_STRUCT_TYPE, path, "expected an integer")
    if minimum is not None and value < minimum:
        fail(E_VALUE_RANGE, path, "integer is below the supported minimum")
    if maximum is not None and value > maximum:
        fail(E_VALUE_RANGE, path, "integer is above the supported maximum")
    if abs(value) > _MAX_INT:
        fail(E_VALUE_RANGE, path, "integer exceeds the supported range")
    return value


def check_fields(obj, required, path, allowed=None):
    """Validate required and allowed keys of an already-parsed object."""
    if type(obj) is not dict:
        fail(E_STRUCT_TYPE, path, "expected a JSON object")
    if allowed is None:
        allowed = required
    if allowed is not None:
        for key in obj:
            if key not in allowed:
                fail(E_STRUCT_UNKNOWN_FIELD, pointer(path, key), "unknown field")
    for key in required:
        if key not in obj:
            fail(E_STRUCT_MISSING_FIELD, pointer(path, key), "required field is missing")
    return obj


def require_const(value, expected, path):
    if value != expected:
        fail(E_VALUE_ENUM, path, "unsupported literal value")
    return value


def require_enum(value, choices, path):
    if type(value) is not str or value not in choices:
        fail(E_VALUE_ENUM, path, "value is not one of the supported literals")
    return value


def require_uuid4(value, path):
    import re

    if type(value) is not str:
        fail(E_STRUCT_TYPE, path, "expected a string")
    pattern = r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
    if re.match(pattern, value) is None:
        fail(E_VALUE_UUID, path, "expected a canonical lowercase UUID v4")
    return value
