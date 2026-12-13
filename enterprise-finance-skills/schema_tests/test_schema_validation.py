"""B01: the seven Schemas validate the seven positive examples offline."""

import copy
import unittest

from schema_tests import support
from jsonschema import Draft202012Validator


EXAMPLES = (
    "company",
    "accounting-policy",
    "chart-of-accounts",
    "accounting-period",
    "voucher",
    "execution-record",
    "month-end-result",
)


class SchemaDefinitionTest(unittest.TestCase):
    def test_each_schema_is_valid_draft_2020_12(self):
        identifiers = set()
        for name in support.SCHEMA_NAMES:
            schema = support.SCHEMAS[name]
            Draft202012Validator.check_schema(schema)
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertNotIn(schema["$id"], identifiers)
            identifiers.add(schema["$id"])
            self.assertEqual(schema["type"], "object")
            self.assertFalse(schema["additionalProperties"])

    def test_all_references_resolve_locally(self):
        known = {name + ".schema.json" for name in support.SCHEMA_NAMES}
        for name, schema in support.SCHEMAS.items():
            for reference in _references(schema):
                if reference.startswith("#"):
                    continue
                self.assertFalse(reference.startswith("http"), (name, reference))
                target = reference.split("#", 1)[0]
                self.assertIn(target, known, (name, reference))

    def test_every_positive_example_validates(self):
        for name in EXAMPLES:
            instance = support.load_example(name)
            errors = support.validate(name, instance)
            self.assertEqual(errors, [], name)


class SchemaNegativeTest(unittest.TestCase):
    """Structural negatives; each is also fed to the runtime in test_parity."""

    def assert_invalid(self, name, instance):
        self.assertTrue(
            support.validate(name, instance),
            "%s unexpectedly accepted %r" % (name, instance),
        )

    def test_missing_required_field(self):
        data = support.load_example("company")
        data.pop("companyId")
        self.assert_invalid("company", data)
        data = support.load_example("month-end-result")
        data.pop("executionRecord")
        self.assert_invalid("month-end-result", data)

    def test_unknown_schema_version(self):
        data = support.load_example("company")
        data["schemaVersion"] = "efs/company/v2"
        self.assert_invalid("company", data)
        data = support.load_example("month-end-result")
        data["schemaVersion"] = "efs/month-end-result/v2"
        self.assert_invalid("month-end-result", data)

    def test_misspelled_field(self):
        data = support.load_example("company")
        data["companyID"] = data.pop("companyId")
        self.assert_invalid("company", data)

    def test_wrong_enum(self):
        data = support.load_example("accounting-period")
        data["status"] = "OPEN"
        self.assert_invalid("accounting-period", data)
        data = support.load_example("voucher")
        data["entries"][0]["side"] = "DR"
        self.assert_invalid("voucher", data)

    def test_wrong_type(self):
        data = support.load_example("accounting-policy")
        data["revision"] = "1"
        self.assert_invalid("accounting-policy", data)
        data = support.load_example("chart-of-accounts")
        data["accounts"][0]["enabled"] = "true"
        self.assert_invalid("chart-of-accounts", data)

    def test_blocked_result_with_candidates_is_invalid(self):
        data = support.load_example("month-end-result")
        data["executionRecord"]["status"] = "blocked"
        data["issues"] = [
            {"code": "BLOCKED", "severity": "blocking", "path": "/source", "message": "阻断"}
        ]
        self.assert_invalid("month-end-result", data)

    def test_previous_execution_rules(self):
        data = support.load_example("execution-record")
        data["decision"] = "duplicate"
        self.assert_invalid("execution-record", data)
        data = support.load_example("execution-record")
        data["previousExecutionId"] = "00000000-0000-4000-8000-0000000000aa"
        self.assert_invalid("execution-record", data)

    def test_presentation_and_execution_fields_are_typed(self):
        data = support.load_example("voucher")
        data["summary"] = "   "
        self.assert_invalid("voucher", data)
        data = support.load_example("execution-record")
        data["executionId"] = "not-a-uuid"
        self.assert_invalid("execution-record", data)


def _references(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "$ref":
                yield item
            else:
                yield from _references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _references(item)
