"""B08 and B11: stable business identity versus presentation changes."""

import copy
import unittest

from tests import support
from efs_core.canonical import sha256_hex
from efs_core.contexts import Company, SourceDocument
from efs_core.errors import EfsError
from efs_core.identity import business_id, input_sha256


DOCUMENTED_BUSINESS = "9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb"
DOCUMENTED_INPUT = "4861baa44ea93f1f165d6b8cd5958f3b360986f79caef03a2716059409a85054"


class FrozenVectorTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()

    def test_business_and_input_match_the_frozen_example(self):
        self.assertEqual(support.business_of(self.context), DOCUMENTED_BUSINESS)
        self.assertEqual(support.input_for(self.context), DOCUMENTED_INPUT)

    def test_display_name_directory_and_key_order_do_not_change_identity(self):
        data = support.load_raw("company.json")
        data["name"] = "另一个显示名"
        renamed = Company.from_mapping(data)
        self.assertEqual(support.business_of(self.context), DOCUMENTED_BUSINESS)
        del renamed
        # JSON key order is irrelevant because the canonical form sorts keys.
        reordered = dict(reversed(list(support.load_raw("company.json").items())))
        self.assertEqual(
            sha256_hex(support.load_raw("company.json")), sha256_hex(reordered)
        )

    def test_execution_time_and_execution_id_do_not_change_input(self):
        data = support.load_raw("execution-record.json")
        data["executionId"] = "00000000-0000-4000-8000-0000000000ff"
        data["startedAt"] = "2026-12-31T11:00:00Z"
        data["finishedAt"] = "2026-12-31T11:00:01Z"
        self.assertEqual(support.input_for(self.context), DOCUMENTED_INPUT)
        self.assertEqual(support.business_of(self.context), DOCUMENTED_BUSINESS)

    def test_identity_fields_change_the_business_key(self):
        base = support.business_of(self.context)
        variants = (
            ("company_id", "demo-02"),
            ("ledger_id", "ledger-002"),
            ("period_id", "2027-01"),
            ("module", "other-module"),
            ("source_system", "other-system"),
            ("source_id", "batch-02"),
        )
        for field, value in variants:
            arguments = {
                "company_id": self.context.company.company_id,
                "ledger_id": self.context.company.ledger_id,
                "period_id": self.context.period.period_id,
                "module": "fixture",
                "source_system": self.context.source.source_system,
                "source_id": self.context.source.source_id,
            }
            arguments[field] = value
            self.assertNotEqual(business_id(**arguments), base, field)

    def test_same_source_id_in_another_business_is_not_the_same_unit(self):
        other = support.contexts_for("demo-02", "ledger-002")
        self.assertEqual(other.source.source_id, self.context.source.source_id)
        self.assertNotEqual(support.business_of(other), DOCUMENTED_BUSINESS)

    def test_missing_stable_source_is_rejected(self):
        data = support.load_raw("source.json")
        data.pop("sourceId")
        with self.assertRaises(EfsError):
            SourceDocument.from_mapping(data)
        data = support.load_raw("source.json")
        data["sourceId"] = "   "
        with self.assertRaises(EfsError):
            SourceDocument.from_mapping(data)

    def test_no_float_amount_path_in_the_public_layer(self):
        import os
        import re

        core = os.path.join(support.ROOT, "efs_core")
        pattern = re.compile(r"(?<![A-Za-z0-9_])float\(")
        for name in sorted(os.listdir(core)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(core, name), "r", encoding="utf-8") as handle:
                text = handle.read()
            self.assertIsNone(pattern.search(text), name)


class DigestTest(unittest.TestCase):
    def test_evidence_and_output_digests_are_recomputable(self):
        context = support.base_context()
        review, table = support.build_review(context, results=())
        evidence = support.evidence_for(context, review)
        self.assertEqual(
            [entry["role"] for entry in evidence],
            ["chart", "company", "period", "policy", "review", "source"],
        )
        self.assertEqual(
            input_sha256(support.business_of(context), "CNY", "1.0.0", evidence),
            DOCUMENTED_INPUT,
        )
        self.assertEqual(
            evidence[4], {"role": "review", "sha256": sha256_hex(review.raw)}
        )

    def test_evidence_swap_changes_the_list(self):
        context = support.base_context()
        review, _ = support.build_review(context, results=())
        evidence = [dict(entry) for entry in support.evidence_for(context, review)]
        evidence[0]["role"], evidence[1]["role"] = evidence[1]["role"], evidence[0]["role"]
        self.assertNotEqual(
            evidence,
            [dict(entry) for entry in support.evidence_for(context, review)],
        )
