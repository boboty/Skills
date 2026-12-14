#!/usr/bin/env python3
"""Independent checker for the EFS-A03 delivery display (R4).

It does not import the converter.  It re-reads the explicitly declared raw engine
files and the delivery pack and verifies, item by item:

* inventory  -- the manifest declares every file actually present in the run's
                declared raw directory (no omitted execution-record.json,
                voucher.json or summary.txt); declared paths are unique;
* identity   -- company / ledger / period / currency across execution, voucher,
                professional result and the manifest;
* source     -- ``sourceSystem`` / ``sourceId`` are present on the execution
                record and every candidate voucher, match the pack, and the
                evidence carries a ``source`` role;
* amount     -- decimal strings, policy scale, roundingDelta relation, debit =
                credit per candidate voucher, detail total = slot debit total;
* direction  -- entry side legality and, for profit-close, the classification's
                closing direction;
* account    -- candidate accounts exist in the chart and are enabled/postable;
* projection -- the whole rendered header copied from raw (execution, identity,
                source, professionalStatus, summary, differences, pending,
                displayState, stateBasis, details, candidates, rawFiles) is
                compared to an independently derived expected projection;
* artefacts  -- standalone execution-record.json, voucher.json, summary.txt and
                snapshot-draft.json are cross-checked against the embedded result;
* status     -- blocked / conflict / rejected results must not carry candidates;
* boundary   -- the offline pack never asserts ``已确认入账`` and never applies a
                local confirmation; a pack that claims posting is rejected.

The checker is allowed to do decimal arithmetic because it verifies; the display
converter is not.  It writes only the requested output files.
"""

import argparse
import collections
import hashlib
import json
import os
import re
import sys
from decimal import Decimal

AMOUNT_RE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]+)?$")
DELTA_RE = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_EVIDENCE = {"chart", "company", "period", "policy", "review", "source"}
NO_ENGINE_ACTIONS = {"EFS-ACT-08", "EFS-ACT-09", "EFS-ACT-10",
                     "EFS-ACT-11", "EFS-ACT-13", "EFS-ACT-14"}
TERMINAL_PERIODIC = ("not-started", "not-scheduled", "expired")


def load_json(path):
    with open(path, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Report(object):
    def __init__(self):
        self.checks = []
        self.failures = 0

    def check(self, check_id, condition, detail=""):
        status = "pass" if condition else "fail"
        if not condition:
            self.failures += 1
        self.checks.append(
            {"id": check_id, "status": status, "detail": detail})

    def as_dict(self):
        return {
            "schemaVersion": "efs/delivery-check/v1",
            "tool": "delivery_check.py",
            "toolVersion": "1.3.0",
            "checks": self.checks,
            "total": len(self.checks),
            "failures": self.failures,
            "verdict": "PASS" if self.failures == 0 else "FAIL",
        }


def _scale(base, run):
    materials = os.path.normpath(os.path.join(base, run["materials"]))
    if run["module"] == "profit-close" and materials.endswith(".json"):
        bundle = load_json(materials)
        return int(bundle["policy"]["scale"])
    policy = load_json(os.path.join(materials, "accounting-policy.json"))
    return int(policy["scale"])


def _chart(base, run):
    materials = os.path.normpath(os.path.join(base, run["materials"]))
    if run["module"] == "profit-close" and materials.endswith(".json"):
        bundle = load_json(materials)
        return {item["code"]: item for item in bundle["chart"]["accounts"]}
    chart = load_json(os.path.join(materials, "chart-of-accounts.json"))
    return {item["code"]: item for item in chart["accounts"]}


def _load_run(base, run):
    specifications = run.get("rawFiles")
    if not specifications:
        raise SystemExit("run %s must declare an explicit rawFiles list"
                         % run["runId"])
    result = None
    professional = None
    entries = []
    seen = set()
    for specification in specifications:
        role = specification.get("role")
        relative = specification.get("path")
        if not isinstance(role, str) or not role or not isinstance(relative, str) or not relative:
            raise SystemExit("run %s has an invalid rawFiles entry" % run["runId"])
        path = os.path.normpath(os.path.join(base, relative))
        if path in seen:
            raise SystemExit("run %s declares the same raw file twice" % run["runId"])
        seen.add(path)
        if not os.path.isfile(path):
            raise SystemExit("run %s declares a missing raw file: %s"
                             % (run["runId"], relative))
        entries.append({
            "role": role,
            "path": os.path.relpath(path, base).replace(os.sep, "/"),
            "sha256": sha256_file(path),
            "size": os.path.getsize(path),
            "absolute": path,
        })
        if role in ("result", "payload"):
            if result is not None:
                raise SystemExit("run %s declares multiple result files"
                                 % run["runId"])
            if role == "payload":
                payload = load_json(path)
                result = payload["monthEndResult"]
                professional = payload.get("balanceVerification")
            else:
                result = load_json(path)
        elif role == "professional":
            professional = load_json(path)
    if result is None:
        raise SystemExit("run %s declares no result/payload file" % run["runId"])
    return result, professional, entries


def _actual_raw_paths(base, run):
    raw = os.path.normpath(os.path.join(base, run["raw"]))
    if os.path.isdir(raw):
        paths = set()
        for name in os.listdir(raw):
            candidate = os.path.join(raw, name)
            if os.path.isdir(candidate):
                continue
            paths.add(os.path.relpath(candidate, base).replace(os.sep, "/"))
        return paths
    return {os.path.relpath(raw, base).replace(os.sep, "/")}


def _decimal(value, check_id, report, path):
    if not isinstance(value, str) or not AMOUNT_RE.match(value):
        report.check(check_id, False, "%s is not a non-negative decimal string: %r"
                     % (path, value))
        return None
    return Decimal(value)


def _has_scale(value, scale):
    if "." not in value:
        return scale == 0
    return len(value.split(".", 1)[1]) == scale


# --------------------------------------------------------------------------
# Expected projection (independent re-derivation from raw; no converter import)
# --------------------------------------------------------------------------

def _expected_currency(run, result, professional):
    for voucher in result.get("candidateVouchers", []):
        if voucher.get("currency"):
            return voucher["currency"]
    if professional and professional.get("currency"):
        return professional["currency"]
    return None


def _expected_object_id(run, result, professional):
    record = result["executionRecord"]
    if professional:
        if professional.get("objectId"):
            return professional["objectId"]
        ledger = professional.get("ledger")
        if isinstance(ledger, dict) and ledger.get("objectId"):
            return ledger["objectId"]
        item = professional.get("item")
        if isinstance(item, dict) and item.get("itemId"):
            return item["itemId"]
    return run.get("objectId") or record.get("sourceId")


def _expected_professional_status(run, professional):
    if professional is None:
        return None
    if run["module"] == "profit-close":
        return "balanced" if professional.get("balanced") else "unbalanced"
    if run["module"] == "periodic-expense-accrual":
        schedule = professional.get("schedule") or {}
        return schedule.get("currentStatus") or professional.get("status")
    return professional.get("status")


def _expected_summary(run, result, professional):
    if professional is None:
        return {
            "candidateCount": len(result.get("candidateVouchers", [])),
            "detailCount": len(result.get("details", [])),
            "note": "本模块没有独立专业汇总证据；金额与状态以原始结果为准。",
        }
    if run["module"] in ("fixed-asset-depreciation", "generic-amortization"):
        return dict(professional.get("computation") or {})
    if run["module"] == "periodic-expense-accrual":
        summary = dict(professional.get("computation") or {})
        schedule = professional.get("schedule") or {}
        summary["currentStatus"] = schedule.get("currentStatus")
        summary["totalOccurrences"] = schedule.get("totalOccurrences")
        summary["occurrencesDone"] = summary.get("occurrencesDone")
        return summary
    if run["module"] == "profit-close":
        keys = ("profitAccountCode", "totalDebit", "totalCredit", "balanced",
                "trialBalanceDebit", "trialBalanceCredit",
                "trialBalanceBalanced", "profitNetChange")
        return {key: professional.get(key) for key in keys if key in professional}
    return {
        "candidateCount": len(result.get("candidateVouchers", [])),
        "detailCount": len(result.get("details", [])),
        "note": "本模块只提供候选凭证与计算明细；金额以候选凭证为准，展示层不再汇总。",
    }


def _expected_differences(result):
    differences = []
    for detail in result.get("details", []):
        delta = detail.get("roundingDelta")
        if delta not in (None, "0", "0.0"):
            differences.append({
                "kind": "roundingDelta",
                "detailId": detail.get("detailId"),
                "rawAmount": detail.get("rawAmount"),
                "amount": detail.get("amount"),
                "roundingDelta": delta,
                "note": "尾差只报告，不默认归属末行，也不生成补平科目。",
            })
    for issue in result.get("issues", []):
        differences.append({
            "kind": "issue",
            "code": issue.get("code"),
            "severity": issue.get("severity"),
            "path": issue.get("path"),
            "message": issue.get("message"),
        })
    return differences


def _expected_state_and_basis(run, result, professional):
    record = result.get("executionRecord", {})
    status = record.get("status")
    decision = record.get("decision")
    candidates = result.get("candidateVouchers", [])
    issues = result.get("issues", [])
    details = result.get("details", [])
    basis = []
    if status == "blocked" or decision in ("conflict", "rejected") or any(
        issue.get("severity") == "blocking" for issue in issues
    ):
        if status == "blocked":
            basis.append("executionRecord.status=blocked")
        if decision in ("conflict", "rejected"):
            basis.append("executionRecord.decision=" + str(decision))
        blocking = [issue.get("code") for issue in issues
                    if issue.get("severity") == "blocking"]
        if blocking:
            basis.append("blocking issues: " + ", ".join(blocking))
        state = "阻断"
    else:
        warning = status == "warning" or any(
            issue.get("severity") == "warning" for issue in issues)
        delta = any(detail.get("roundingDelta") not in (None, "0", "0.0")
                    for detail in details)
        if warning:
            basis.append("executionRecord.status=" + str(status))
            basis.append("warning issues: " + ", ".join(
                issue.get("code") for issue in issues
                if issue.get("severity") == "warning"))
        if delta:
            basis.append("存在非零 roundingDelta，需要复核")
        if warning or delta:
            state = "待复核"
        elif candidates:
            basis.append("candidateVouchers=%d 且状态为 candidate" % len(candidates))
            basis.append("没有 warning、blocking 或非零尾差")
            basis.append("离线展示不据此声称已确认入账")
            state = "已生成候选"
        elif run["module"] == "periodic-expense-accrual" and (
                (professional or {}).get("schedule", {}).get("currentStatus")
                in TERMINAL_PERIODIC):
            basis.append("periodic schedule.currentStatus=" + str(
                (professional or {}).get("schedule", {}).get("currentStatus")))
            basis.append("没有候选凭证")
            state = "无需处理"
        elif status == "success":
            basis.append("executionRecord.status=success 且没有候选凭证")
            basis.append("本次没有可交付金额（如零金额或无可结转余额）")
            state = "已计算"
        else:
            basis.append("未命中其他状态，按待复核处理")
            state = "待复核"
    if run.get("synthetic"):
        basis = list(basis) + ["合成规则样例：仅覆盖展示规则，不是真实入口执行"]
    return state, basis


def _expected_pending(run, result, state):
    record = result.get("executionRecord", {})
    if state == "阻断":
        return [{
            "kind": "blocked",
            "message": "先解决阻断原因；在解决前不得生成或重发候选，也不得入账。",
            "codes": [issue.get("code") for issue in result.get("issues", [])],
        }]
    if state == "无需处理":
        return [{
            "kind": "none",
            "message": "引擎判定本期无需处理；无需外部确认，但仍不得据此推断账簿余额。",
        }]
    if state == "已计算":
        return [{
            "kind": "none",
            "message": "本次无候选；如需入账请另行取得权威依据，展示层不推断入账。",
        }]
    pending = [{
        "kind": "external-confirmation",
        "message": "候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，"
                   "本展示不构成入账、审核或结账。",
        "executionId": record.get("executionId"),
        "candidateCount": len(result.get("candidateVouchers", [])),
        "hostEvidenceTemplate": "posting-evidence-template.md",
    }]
    if state == "待复核":
        pending.insert(0, {
            "kind": "manual-review",
            "message": "存在 warning、尾差或未决事项，须人工复核后才能推进。",
        })
    return pending


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------

def _check_source(report, prefix, run, result, professional, pack_run):
    record = result.get("executionRecord", {})
    source_system = record.get("sourceSystem")
    source_id = record.get("sourceId")
    report.check(prefix + ":source:system-present",
                 isinstance(source_system, str) and source_system != "",
                 "executionRecord.sourceSystem is missing or empty")
    report.check(prefix + ":source:id-present",
                 isinstance(source_id, str) and source_id != "",
                 "executionRecord.sourceId is missing or empty")
    expected_source = {
        "sourceSystem": source_system,
        "sourceId": source_id,
        "businessId": record.get("businessId"),
    }
    report.check(prefix + ":projection:source",
                 pack_run.get("source") == expected_source,
                 "pack source differs from the execution record")
    vouchers_ok = True
    for voucher in result.get("candidateVouchers", []):
        if voucher.get("sourceSystem") != source_system \
                or voucher.get("sourceId") != source_id:
            vouchers_ok = False
    report.check(prefix + ":source:vouchers", vouchers_ok,
                 "a candidate voucher carries another source")
    if isinstance(professional, dict):
        embedded = professional.get("source")
        if isinstance(embedded, dict):
            report.check(prefix + ":source:professional",
                         embedded.get("sourceSystem") == source_system
                         and embedded.get("sourceId") == source_id,
                         "professional source differs from the execution record")


def _check_artifacts(report, prefix, base, entries, result, professional):
    by_role = {entry["role"]: entry for entry in entries}
    record = result["executionRecord"]
    if "executionRecord" in by_role:
        standalone = load_json(by_role["executionRecord"]["absolute"])
        report.check(prefix + ":artifact:execution-record",
                     standalone == record,
                     "standalone execution-record.json differs from the embedded record")
    if "voucher" in by_role:
        standalone = load_json(by_role["voucher"]["absolute"])
        candidates = result.get("candidateVouchers", [])
        report.check(prefix + ":artifact:voucher",
                     len(candidates) == 1 and standalone == candidates[0],
                     "standalone voucher.json differs from the candidate voucher")
    if "summary" in by_role:
        with open(by_role["summary"]["absolute"], "r", encoding="utf-8") as handle:
            lines = [line.rstrip("\n") for line in handle if line.strip()]
        fields = {}
        for line in lines:
            key, _, value = line.partition("=")
            fields[key] = value
        common_ok = (
            fields.get("status") == record.get("status")
            and fields.get("decision") == record.get("decision")
            and fields.get("businessId") == record.get("businessId")
            and fields.get("executionId") == record.get("executionId")
            and fields.get("candidates") == str(len(result.get("candidateVouchers", [])))
        )
        report.check(prefix + ":artifact:summary", common_ok,
                     "summary.txt common fields differ from the result")
        if professional is not None and "accrualStatus" in fields:
            computation = professional.get("computation") or {}
            report.check(
                prefix + ":artifact:summary-module",
                fields.get("accrualStatus") == professional.get("status")
                and fields.get("occurrencesDone") == str(computation.get("occurrencesDone"))
                and fields.get("cumulativeAccrued") == computation.get("cumulativeAccrued"),
                "summary.txt module fields differ from the professional result")
    if "snapshot" in by_role:
        snapshot = load_json(by_role["snapshot"]["absolute"])
        report.check(
            prefix + ":artifact:snapshot",
            snapshot.get("companyId") == record.get("companyId")
            and snapshot.get("ledgerId") == record.get("ledgerId")
            and snapshot.get("periodId") == record.get("periodId")
            and snapshot.get("module") == record.get("module")
            and snapshot.get("executionId") == record.get("executionId")
            and snapshot.get("kind") == "month",
            "snapshot-draft.json differs from the execution identity")


def check_run(report, base, run, manifest, pack_run, result, professional,
              entries, scale, chart):
    rid = run["runId"]
    record = result["executionRecord"]
    prefix = "run:%s" % rid

    declared = [{"role": entry["role"], "path": entry["path"],
                 "sha256": entry["sha256"], "size": entry["size"]}
                for entry in entries]
    report.check(prefix + ":raw-inventory-complete",
                 {entry["path"] for entry in entries} == _actual_raw_paths(base, run),
                 "declared raw files do not equal the files in the declared raw path")
    report.check(prefix + ":rawFiles-verbatim",
                 pack_run.get("rawFiles") == declared,
                 "pack rawFiles differ from the declared raw inventory")

    state, basis = _expected_state_and_basis(run, result, professional)
    expected_projection = {
        "execution": {
            "executionId": record.get("executionId"),
            "status": record.get("status"),
            "decision": record.get("decision"),
            "startedAt": record.get("startedAt"),
            "finishedAt": record.get("finishedAt"),
            "inputSha256": record.get("inputSha256"),
            "outputSha256": record.get("outputSha256"),
        },
        "identity": {
            "companyId": record.get("companyId"),
            "ledgerId": record.get("ledgerId"),
            "periodId": record.get("periodId"),
            "currency": _expected_currency(run, result, professional)
            or manifest["identity"].get("currency"),
        },
        "professionalStatus": _expected_professional_status(run, professional),
        "summary": _expected_summary(run, result, professional),
        "differences": _expected_differences(result),
        "pending": _expected_pending(run, result, state),
        "displayState": state,
        "stateBasis": basis,
        "objectId": _expected_object_id(run, result, professional),
        "moduleVersion": record.get("moduleVersion"),
        "label": run.get("label", run["module"]),
        "actionIds": list(run.get("actionIds", [])),
        "entryPoint": run.get("entryPoint"),
        "module": run.get("module"),
        "runId": rid,
        "synthetic": bool(run.get("synthetic")),
        "syntheticNote": run.get("note") if run.get("synthetic") else None,
        "details": result.get("details", []),
        "candidates": result.get("candidateVouchers", []),
    }
    for field in ("execution", "identity", "professionalStatus", "summary",
                  "differences", "pending", "displayState", "stateBasis",
                  "objectId", "moduleVersion", "label", "actionIds",
                  "entryPoint", "module", "runId", "synthetic",
                  "syntheticNote", "details", "candidates"):
        report.check(prefix + ":projection:" + field,
                     pack_run.get(field) == expected_projection[field],
                     "pack %s differs from the independently derived projection"
                     % field)

    # -- raw file digests (declared inventory).
    for entry in entries:
        report.check(prefix + ":raw-digest:" + entry["path"],
                     sha256_file(entry["absolute"]) == entry["sha256"],
                     "raw file digest mismatch")

    _check_source(report, prefix, run, result, professional, pack_run)
    _check_artifacts(report, prefix, base, entries, result, professional)

    # -- identity (explicit per-field checks; projection above is authoritative).
    identity = manifest["identity"]
    for field in ("companyId", "ledgerId", "periodId"):
        report.check(prefix + ":identity:" + field,
                     record.get(field) == identity.get(field),
                     "execution %s=%r, manifest=%r"
                     % (field, record.get(field), identity.get(field)))
    voucher_identities_ok = True
    for voucher in result.get("candidateVouchers", []):
        if (voucher.get("companyId"), voucher.get("ledgerId"),
                voucher.get("periodId")) != (
                identity.get("companyId"), identity.get("ledgerId"),
                identity.get("periodId")):
            voucher_identities_ok = False
        if voucher.get("currency") != identity.get("currency"):
            voucher_identities_ok = False
    report.check(prefix + ":identity:vouchers", voucher_identities_ok,
                 "a candidate voucher carries another identity")
    if professional is not None:
        if run["module"] == "profit-close":
            prof_ok = professional.get("currency") == identity.get("currency")
        else:
            prof_ok = (professional.get("companyId") == identity.get("companyId")
                       and professional.get("ledgerId") == identity.get("ledgerId")
                       and professional.get("periodId") == identity.get("periodId"))
        report.check(prefix + ":identity:professional", prof_ok,
                     "professional evidence carries another identity")

    # -- execution status / digests.
    report.check(prefix + ":status-enum",
                 record.get("status") in ("success", "warning", "blocked"),
                 "unexpected execution status %r" % record.get("status"))
    report.check(prefix + ":decision-enum",
                 record.get("decision") in (
                     "new", "duplicate", "conflict", "replace", "rejected"),
                 "unexpected decision %r" % record.get("decision"))
    for field in ("inputSha256", "outputSha256", "businessId"):
        report.check(prefix + ":digest:" + field,
                     bool(HASH_RE.match(record.get(field) or "")),
                     "%s is not a 64-hex digest" % field)

    # -- evidence roles and raw equality.
    evidence = record.get("evidence", [])
    report.check(prefix + ":evidence-verbatim",
                 pack_run.get("evidence") == evidence,
                 "pack evidence differs from the execution record")
    roles = [item.get("role") for item in evidence]
    report.check(prefix + ":evidence-roles",
                 REQUIRED_EVIDENCE.issubset(set(roles)),
                 "missing required evidence roles: %s"
                 % sorted(REQUIRED_EVIDENCE - set(roles)))
    report.check(prefix + ":evidence-unique", len(roles) == len(set(roles)),
                 "duplicate evidence roles")
    report.check(prefix + ":evidence-sorted", roles == sorted(roles),
                 "evidence roles are not sorted")
    report.check(prefix + ":evidence-opening-previous",
                 not ({"opening", "previous"}.issubset(set(roles))),
                 "opening and previous must be mutually exclusive")
    for item in evidence:
        report.check(prefix + ":evidence-hash:" + str(item.get("role")),
                     bool(HASH_RE.match(item.get("sha256") or "")),
                     "evidence digest is not 64-hex")

    # -- candidate vouchers.
    slots = collections.Counter()
    for voucher in result.get("candidateVouchers", []):
        slot = voucher.get("slot")
        slots[slot] += 1
        vid = "%s/%s" % (record.get("executionId"), slot)
        report.check(prefix + ":voucher-id:" + str(slot),
                     voucher.get("voucherId") == vid,
                     "voucherId %r != %r" % (voucher.get("voucherId"), vid))
        report.check(prefix + ":voucher-status:" + str(slot),
                     voucher.get("status") == "candidate",
                     "candidate status must be 'candidate', got %r"
                     % voucher.get("status"))
        entries_ = voucher.get("entries", [])
        report.check(prefix + ":voucher-nonempty:" + str(slot), bool(entries_),
                     "candidate voucher has no entries")
        debit = Decimal("0")
        credit = Decimal("0")
        for index, entry in enumerate(entries_):
            path = "%s/entries/%d" % (voucher.get("voucherId"), index)
            amount = _decimal(entry.get("amount"), prefix + ":entry-amount:" + path,
                              report, path)
            report.check(prefix + ":entry-side:" + path,
                         entry.get("side") in ("debit", "credit"),
                         "illegal side %r" % entry.get("side"))
            report.check(prefix + ":entry-scale:" + path,
                         isinstance(entry.get("amount"), str)
                         and _has_scale(entry["amount"], scale),
                         "amount %r does not carry policy scale %d"
                         % (entry.get("amount"), scale))
            account = chart.get(entry.get("accountCode"))
            report.check(prefix + ":entry-account:" + path,
                         account is not None,
                         "account %r is not in the chart" % entry.get("accountCode"))
            if account is not None:
                report.check(prefix + ":entry-postable:" + path,
                             bool(account.get("enabled")) and bool(account.get("postable")),
                             "account %r is disabled or not postable"
                             % entry.get("accountCode"))
            if amount is not None:
                report.check(prefix + ":entry-positive:" + path, amount > 0,
                             "candidate amount must be positive")
                if entry.get("side") == "debit":
                    debit += amount
                else:
                    credit += amount
        report.check(prefix + ":voucher-balanced:" + str(slot),
                     debit == credit and debit > 0,
                     "debit %s != credit %s" % (debit, credit))
    report.check(prefix + ":voucher-slot-unique",
                 all(count == 1 for count in slots.values()) if slots else True,
                 "duplicate candidate slot")

    # -- details and roundingDelta.
    detail_by_slot = collections.defaultdict(Decimal)
    for detail in result.get("details", []):
        did = detail.get("detailId")
        amount = _decimal(detail.get("amount"), prefix + ":detail-amount:" + str(did),
                          report, str(did))
        raw = _decimal(detail.get("rawAmount"),
                       prefix + ":detail-raw:" + str(did), report, str(did))
        delta = detail.get("roundingDelta")
        report.check(prefix + ":detail-delta-format:" + str(did),
                     isinstance(delta, str) and bool(DELTA_RE.match(delta)),
                     "roundingDelta is not a decimal string: %r" % (delta,))
        report.check(prefix + ":detail-scale:" + str(did),
                     isinstance(detail.get("amount"), str)
                     and _has_scale(detail["amount"], scale),
                     "detail amount does not carry policy scale")
        if amount is not None and raw is not None and isinstance(delta, str) \
                and DELTA_RE.match(delta):
            report.check(prefix + ":detail-delta-value:" + str(did),
                         amount - raw == Decimal(delta),
                         "roundingDelta %s != amount %s - raw %s"
                         % (delta, amount, raw))
        if detail.get("slot") is not None and amount is not None:
            detail_by_slot[detail["slot"]] += amount

    # -- details reconcile with candidate slot debit totals.
    for voucher in result.get("candidateVouchers", []):
        slot = voucher.get("slot")
        debit = sum(
            (Decimal(entry["amount"]) for entry in voucher.get("entries", [])
             if entry.get("side") == "debit"),
            Decimal("0"),
        )
        report.check(prefix + ":detail-slot:" + str(slot),
                     slot in detail_by_slot,
                     "no detail carries candidate slot %r" % (slot,))
        report.check(prefix + ":detail-slot-total:" + str(slot),
                     detail_by_slot.get(slot, Decimal("0")) == debit,
                     "detail total %s != slot debit %s"
                     % (detail_by_slot.get(slot, Decimal("0")), debit))

    # -- issues / status consistency.
    issues = result.get("issues", [])
    for issue in issues:
        report.check(prefix + ":issue-severity:" + str(issue.get("code")),
                     issue.get("severity") in ("warning", "blocking"),
                     "illegal issue severity %r" % issue.get("severity"))
    must_be_empty = (record.get("status") == "blocked"
                     or record.get("decision") in ("conflict", "rejected"))
    if must_be_empty:
        report.check(prefix + ":blocked-no-candidates",
                     not result.get("candidateVouchers"),
                     "a blocked/conflict/rejected result must not carry candidate vouchers")
    if record.get("status") == "blocked":
        report.check(prefix + ":blocked-has-blocking",
                     any(issue.get("severity") == "blocking" for issue in issues),
                     "a blocked result must explain a blocking issue")
    if record.get("status") == "warning":
        report.check(prefix + ":warning-has-warning",
                     any(issue.get("severity") == "warning" for issue in issues),
                     "a warning result must carry a warning issue")
    if record.get("status") == "success":
        report.check(prefix + ":success-no-blocking",
                     not any(issue.get("severity") == "blocking" for issue in issues),
                     "a success result must not carry blocking issues")

    # -- profit close direction against the classification.
    if run["module"] == "profit-close" and professional is not None:
        lines = {line["accountCode"]: line
                 for line in professional.get("lines", [])}
        profit_account = professional.get("profitAccountCode")
        direction_ok = True
        for voucher in result.get("candidateVouchers", []):
            for entry in voucher.get("entries", []):
                code = entry.get("accountCode")
                if code == profit_account:
                    continue
                line = lines.get(code)
                if line is None or entry.get("side") != line.get("closingEntrySide"):
                    direction_ok = False
        report.check(prefix + ":profit-close-direction", direction_ok,
                     "a closing entry side differs from the classification")
        report.check(prefix + ":profit-close-balanced",
                     professional.get("balanced") is True
                     and professional.get("trialBalanceBalanced") is True,
                     "balance verification is not balanced")

    # -- offline posting boundary.
    report.check(prefix + ":posted-not-allowed",
                 pack_run.get("displayState") != "已确认入账",
                 "offline delivery must not assert 已确认入账; the host organizes it "
                 "from an independently obtained authoritative source")

    # -- no formal posting leaks into engine output.
    blob = json.dumps(result, ensure_ascii=False)
    report.check(prefix + ":no-formal-number", "voucherNumber" not in blob,
                 "engine output carries a formal voucher number")
    report.check(prefix + ":no-posted-status", '"status": "posted"' not in blob,
                 "engine output carries a posted status")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Independently check the delivery pack against raw output.")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--pack", required=True)
    parser.add_argument("--out", required=True,
                        help="output directory for checks.json / checks.txt")
    args = parser.parse_args(argv)

    manifest_path = os.path.abspath(args.manifest)
    base = os.path.dirname(manifest_path)
    manifest = load_json(manifest_path)
    pack = load_json(args.pack)
    report = Report()

    report.check("pack:schema", pack.get("schemaVersion") == "efs/delivery-pack/v1",
                 "unexpected pack schemaVersion")
    report.check("pack:tool-display-only",
                 pack.get("tool", {}).get("recomputesAmounts") is False
                 and pack.get("tool", {}).get("postsOrImports") is False,
                 "pack tool claims recomputation / posting / import")
    policy = pack.get("postingPolicy") or {}
    report.check("pack:posting-policy",
                 policy.get("offlineDisplayClaimsPosted") is False
                 and policy.get("hostOrganizedOnly") is True,
                 "pack must declare offline posting prohibited and host-organized")
    review = pack.get("reviewMaterials") or {}
    report.check("pack:review-materials",
                 review.get("appliedToDisplay") is False
                 and bool(review.get("authoritativeConfirmationsPresent"))
                 == bool(manifest.get("authoritativeConfirmations")),
                 "a local confirmation must be review material only, never applied")
    report.check("pack:no-authority-field",
                 "authority" not in pack,
                 "the delivery pack must not carry an authority field")
    boundary = pack.get("boundary", {})
    for key in ("candidateIsNotFormalVoucher", "projectedBalanceIsNotFact",
                "automaticPostingProhibited", "hostOrganizedPosting",
                "noFormalImport", "noJournalizing", "noApproval", "noClose",
                "noRecalculation", "unknownTargetFieldsBlockImport"):
        report.check("pack:boundary:" + key, boundary.get(key) is True,
                     "boundary flag %s is not true" % key)
    report.check("pack:identity", pack.get("identity") == manifest.get("identity"),
                 "pack identity differs from manifest")
    run_ids = [run["runId"] for run in manifest["runs"]]
    pack_ids = [run["runId"] for run in pack.get("runs", [])]
    report.check("pack:runs", run_ids == pack_ids,
                 "pack run ids differ from manifest")

    loaded = {}
    expected_index = []
    pack_by_id = {run["runId"]: run for run in pack.get("runs", [])}
    for run in manifest["runs"]:
        result, professional, entries = _load_run(base, run)
        loaded[run["runId"]] = (result, professional, entries)
        for entry in entries:
            expected_index.append({
                "runId": run["runId"],
                "role": entry["role"],
                "path": entry["path"],
                "sha256": entry["sha256"],
                "size": entry["size"],
            })
        check_run(report, base, run, manifest, pack_by_id[run["runId"]],
                  result, professional, entries, _scale(base, run),
                  _chart(base, run))

    report.check("pack:evidence-index",
                 pack.get("evidenceIndex") == expected_index,
                 "pack evidenceIndex differs from the declared raw inventory")

    # -- not-applicable actions must really have no engine.
    not_applicable = {item.get("actionId") for item in pack.get("notApplicable", [])}
    report.check("notApplicable:required",
                 NO_ENGINE_ACTIONS.issubset(not_applicable),
                 "not-applicable list is missing actions: %s"
                 % sorted(NO_ENGINE_ACTIONS - not_applicable))
    report.check("notApplicable:no-fake-engine",
                 not {"EFS-ACT-01", "EFS-ACT-02", "EFS-ACT-03", "EFS-ACT-04",
                      "EFS-ACT-05", "EFS-ACT-06", "EFS-ACT-07"}
                 & not_applicable,
                 "an implemented action is labelled 不适用")

    # -- reconciliation against the independent external adjustment table.
    reconciliation = manifest.get("reconciliation")
    if reconciliation:
        external_path = os.path.normpath(
            os.path.join(base, reconciliation["externalAdjustments"]))
        external = load_json(external_path)
        expected = collections.Counter(
            (row["module"], row["slot"], row["accountCode"], row["side"],
             row["amount"]) for row in external)
        actual = collections.Counter()
        for run in manifest["runs"]:
            if run["runId"] not in reconciliation["runIds"]:
                continue
            result = loaded[run["runId"]][0]
            for voucher in result.get("candidateVouchers", []):
                for entry in voucher.get("entries", []):
                    actual[(voucher.get("module"), voucher.get("slot"),
                            entry.get("accountCode"), entry.get("side"),
                            entry.get("amount"))] += 1
        report.check("reconciliation:candidates-match-external",
                     actual == expected,
                     "candidate lines differ from the external adjustment table")

    os.makedirs(args.out, exist_ok=True)
    result = report.as_dict()
    with open(os.path.join(args.out, "checks.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    lines = ["verdict=%s total=%d failures=%d"
             % (result["verdict"], result["total"], result["failures"])]
    for item in report.checks:
        lines.append("%s %s %s" % (item["status"], item["id"], item["detail"]))
    with open(os.path.join(args.out, "checks.txt"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    print("\n".join(lines[:1]))
    if report.failures:
        for item in report.checks:
            if item["status"] == "fail":
                print("FAIL %s %s" % (item["id"], item["detail"]))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
