"""Immutable ExecutionRecord model with its decision/evidence invariants."""

from dataclasses import dataclass

from . import ids
from .errors import (
    E_DECISION_INVALID,
    E_EVIDENCE_MISSING,
    E_EVIDENCE_KIND,
    E_STRUCT_DUPLICATE,
    E_STRUCT_ORDER,
    E_VALUE_ENUM,
    E_VALUE_TIMESTAMP,
    E_VERSION_UNSUPPORTED,
    fail,
)
from .fields import (
    check_fields,
    require_array,
    require_enum,
    require_object,
    require_text,
    require_uuid4,
)

VERSION_EXECUTION = "efs/execution-record/v1"
STATUSES = ("success", "warning", "blocked")
DECISIONS = ("new", "duplicate", "conflict", "replace", "rejected")
REQUIRED_EVIDENCE_ROLES = ("chart", "company", "period", "policy", "review", "source")
OPTIONAL_EVIDENCE_ROLES = ("opening", "previous")
EVIDENCE_ROLES = tuple(sorted(REQUIRED_EVIDENCE_ROLES + OPTIONAL_EVIDENCE_ROLES))


def parse_evidence(value, path):
    entries = []
    seen = set()
    previous = None
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("role", "sha256"), item_path)
        role = require_enum(raw["role"], EVIDENCE_ROLES, item_path + "/role")
        digest = ids.require_hash(raw["sha256"], item_path + "/sha256")
        if role in seen:
            fail(E_STRUCT_DUPLICATE, item_path + "/role", "duplicate evidence role")
        if previous is not None and role < previous:
            fail(E_STRUCT_ORDER, item_path + "/role", "evidence must be sorted by role")
        seen.add(role)
        previous = role
        entries.append({"role": role, "sha256": digest})
    missing = [role for role in REQUIRED_EVIDENCE_ROLES if role not in seen]
    if missing:
        fail(E_EVIDENCE_MISSING, path, "a required evidence role is missing")
    if "opening" in seen and "previous" in seen:
        fail(E_EVIDENCE_KIND, path, "opening and previous are mutually exclusive")
    return tuple(entries)


@dataclass(frozen=True)
class ExecutionRecord:
    execution_id: str
    company_id: str
    ledger_id: str
    period_id: str
    module: str
    module_version: str
    source_system: str
    source_id: str
    business_id: str
    input_sha256: str
    output_sha256: str
    started_at: str
    finished_at: str
    status: str
    decision: str
    evidence: tuple
    previous_execution_id: str = None

    @classmethod
    def from_mapping(cls, obj, path="/executionRecord"):
        require_object(obj, path)
        allowed = (
            "schemaVersion",
            "executionId",
            "companyId",
            "ledgerId",
            "periodId",
            "module",
            "moduleVersion",
            "sourceSystem",
            "sourceId",
            "businessId",
            "inputSha256",
            "outputSha256",
            "startedAt",
            "finishedAt",
            "status",
            "decision",
            "evidence",
            "previousExecutionId",
        )
        required = tuple(name for name in allowed if name != "previousExecutionId")
        check_fields(obj, required, path, allowed=allowed)
        if obj["schemaVersion"] != VERSION_EXECUTION:
            fail(
                E_VERSION_UNSUPPORTED,
                path + "/schemaVersion",
                "unsupported schemaVersion",
            )
        started = ids.parse_timestamp(obj["startedAt"], path + "/startedAt")
        finished = ids.parse_timestamp(obj["finishedAt"], path + "/finishedAt")
        if finished < started:
            fail(
                E_VALUE_TIMESTAMP,
                path + "/finishedAt",
                "finishedAt precedes startedAt",
            )
        decision = require_enum(obj["decision"], DECISIONS, path + "/decision")
        previous = obj.get("previousExecutionId")
        if decision in ("duplicate", "conflict", "replace"):
            if previous is None:
                fail(
                    E_DECISION_INVALID,
                    path + "/previousExecutionId",
                    "this decision requires previousExecutionId",
                )
        elif previous is not None:
            fail(
                E_DECISION_INVALID,
                path + "/previousExecutionId",
                "this decision forbids previousExecutionId",
            )
        execution_id = require_uuid4(obj["executionId"], path + "/executionId")
        if previous is not None:
            previous = require_uuid4(previous, path + "/previousExecutionId")
            if previous == execution_id:
                fail(
                    E_DECISION_INVALID,
                    path + "/previousExecutionId",
                    "previousExecutionId must differ from executionId",
                )
        evidence = parse_evidence(obj["evidence"], path + "/evidence")
        return cls(
            execution_id=execution_id,
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            period_id=ids.require_id(obj["periodId"], path + "/periodId"),
            module=ids.require_id(obj["module"], path + "/module"),
            module_version=ids.require_module_version(
                obj["moduleVersion"], path + "/moduleVersion"
            ),
            source_system=ids.require_id(
                obj["sourceSystem"], path + "/sourceSystem"
            ),
            source_id=ids.require_id(obj["sourceId"], path + "/sourceId"),
            business_id=ids.require_hash(obj["businessId"], path + "/businessId"),
            input_sha256=ids.require_hash(
                obj["inputSha256"], path + "/inputSha256"
            ),
            output_sha256=ids.require_hash(
                obj["outputSha256"], path + "/outputSha256"
            ),
            started_at=started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            finished_at=finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
            status=require_enum(obj["status"], STATUSES, path + "/status"),
            decision=decision,
            evidence=evidence,
            previous_execution_id=previous,
        )

    def to_dict(self):
        data = {
            "schemaVersion": VERSION_EXECUTION,
            "executionId": self.execution_id,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "periodId": self.period_id,
            "module": self.module,
            "moduleVersion": self.module_version,
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "businessId": self.business_id,
            "inputSha256": self.input_sha256,
            "outputSha256": self.output_sha256,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "status": self.status,
            "decision": self.decision,
            "evidence": [dict(entry) for entry in self.evidence],
        }
        if self.previous_execution_id is not None:
            data["previousExecutionId"] = self.previous_execution_id
        return data
