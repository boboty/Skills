"""Offline JSON Schema registry shared by the schema development tests."""

import json
import os
import sys

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SCHEMA_DIR = os.path.join(ROOT, "contracts", "v1")
EXAMPLES = os.path.join(ROOT, "examples", "v1")

SCHEMA_NAMES = (
    "company",
    "accounting-policy",
    "chart-of-accounts",
    "accounting-period",
    "voucher",
    "execution-record",
    "month-end-result",
)


def load_schemas():
    schemas = {}
    for name in SCHEMA_NAMES:
        path = os.path.join(SCHEMA_DIR, name + ".schema.json")
        with open(path, "r", encoding="utf-8") as handle:
            schemas[name] = json.load(handle)
    return schemas


SCHEMAS = load_schemas()


def build_registry():
    resources = [
        (schema["$id"], Resource.from_contents(schema))
        for schema in SCHEMAS.values()
    ]
    return Registry().with_resources(resources)


REGISTRY = build_registry()


def validator(name):
    return Draft202012Validator(
        SCHEMAS[name], registry=REGISTRY, format_checker=FormatChecker()
    )


def validate(name, instance):
    """Return the list of schema errors for a parsed instance (empty is valid)."""
    return list(validator(name).iter_errors(instance))


def load_example(name):
    path = os.path.join(EXAMPLES, name + ".json")
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)
