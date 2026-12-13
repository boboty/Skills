"""Raw JSON loading that runs before any ordinary object exists.

The loader is the only component responsible for UTF-8, JSON syntax, duplicate
object keys, non-finite numbers and non-integer numeric literals. JSON Schema
operates on an already-parsed instance and cannot recover those lexical facts.
"""

import json

from .errors import (
    E_IO,
    E_JSON_DUPLICATE_KEY,
    E_JSON_ENCODING,
    E_JSON_INVALID,
    E_JSON_NON_FINITE,
    E_JSON_NON_INTEGER_NUMBER,
    EfsError,
    fail,
)


def _object_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            fail(E_JSON_DUPLICATE_KEY, "/", "duplicate object key")
        obj[key] = value
    return obj


def _reject_float(raw):
    fail(E_JSON_NON_INTEGER_NUMBER, "/", "floating point JSON number is not accepted")


def _reject_constant(raw):
    fail(E_JSON_NON_FINITE, "/", "non-finite JSON number is not accepted")


def loads(text):
    if type(text) is not str:
        fail(E_JSON_INVALID, "/", "input is not text")
    try:
        return json.loads(
            text,
            object_pairs_hook=_object_pairs,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except EfsError:
        raise
    except json.JSONDecodeError:
        fail(E_JSON_INVALID, "/", "invalid JSON syntax")


def load_bytes(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        fail(E_JSON_ENCODING, "/", "input is not valid UTF-8")
    return loads(text)


def load_path(path):
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        fail(E_IO, "/", "file could not be read")
    return load_bytes(data)


def dumps_strict(obj):
    return json.dumps(
        obj,
        sort_keys=False,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
