"""EFS-02 shared month-end snapshot file mechanism.

The header, identity, predecessor chain, explicit confirmation, immutable
versions and atomic publication are shared. The ``content`` object is opaque
JSON owned by a module (for example fixed-asset depreciation), so EFS-03/05 can
reuse this file without importing a particular calculation.

Layout under ``root`` (controlled state directory)::

    root/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json
    root/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.confirmation.json

Only a complete, atomically renamed ``vNNNNNN.json`` is ever read as a
predecessor. Temporary files and a leftover publish lock are never treated as
state. Reading never uses modification time and never guesses across months.
"""

import os
import re

import month_end_result as mer
from efs_core import errors as E
from efs_core import ids
from efs_core.canonical import canonical_bytes, sha256_hex
from efs_core.errors import E_VERSION_UNSUPPORTED, EfsError, fail
from efs_core.fields import (
    check_fields,
    pointer,
    require_array,
    require_enum,
    require_int,
    require_object,
    require_text,
    require_uuid4,
)
from efs_core.jsonstrict import load_bytes

SNAPSHOT_VERSION = "efs/month-end-snapshot/v1"
CONFIRMATION_VERSION = "efs/snapshot-confirmation/v1"
CORRECTION_VERSION = "efs/snapshot-correction/v1"
KIND_OPENING = "opening"
KIND_MONTH = "month"
STATUS_CONFIRMED = "confirmed"
CONFIRM_OPENING = "opening-baseline"
CONFIRM_CLOSE = "period-close"

E_SNAPSHOT_MISSING = "EFS_SNAPSHOT_MISSING"
E_SNAPSHOT_SKIP = "EFS_SNAPSHOT_MONTH_SKIP"
E_SNAPSHOT_CHAIN = "EFS_SNAPSHOT_CHAIN_INVALID"
E_SNAPSHOT_BUSY = "EFS_SNAPSHOT_BUSY"
E_SNAPSHOT_CONFLICT = "EFS_SNAPSHOT_CONFLICT"
E_SNAPSHOT_AMBIGUOUS = "EFS_SNAPSHOT_AMBIGUOUS"
E_SNAPSHOT_UNCONFIRMED = "EFS_SNAPSHOT_UNCONFIRMED"
E_SNAPSHOT_CORRECTION = "EFS_SNAPSHOT_CORRECTION_INVALID"
E_SNAPSHOT_IO = "EFS_SNAPSHOT_IO"
E_SNAPSHOT_ALREADY_PUBLISHED = "EFS_SNAPSHOT_ALREADY_PUBLISHED"

_FILE_RE = re.compile(r"^v([0-9]{6})\.json$")


def month_index(period_id):
    year, month = ids.parse_period(period_id, "/periodId")
    return year * 12 + (month - 1)


def period_from_index(index):
    year, month0 = divmod(index, 12)
    return "%04d-%02d" % (year, month0 + 1)


def add_months(period_id, count):
    return period_from_index(month_index(period_id) + count)


def previous_period(period_id):
    return add_months(period_id, -1)


def next_period(period_id):
    return add_months(period_id, 1)


def _require_ref(value, path):
    require_object(value, path)
    check_fields(value, ("id", "sha256"), path)
    return {
        "id": ids.require_id(value["id"], path + "/id"),
        "sha256": ids.require_hash(value["sha256"], path + "/sha256"),
    }


class Snapshot(object):
    """One immutable, already-confirmed snapshot object."""

    def __init__(self, raw, path=None):
        self.raw = raw
        self.sha256 = sha256_hex(raw)
        self.path = path

    @property
    def content(self):
        return self.raw["content"]

    @property
    def period_id(self):
        return self.raw["periodId"]

    @property
    def version(self):
        return self.raw["version"]

    def __eq__(self, other):
        return isinstance(other, Snapshot) and self.sha256 == other.sha256

    def __hash__(self):
        return hash(self.sha256)


def parse_snapshot(obj, path="/snapshot"):
    require_object(obj, path)
    allowed = (
        "schemaVersion",
        "companyId",
        "ledgerId",
        "currency",
        "module",
        "objectId",
        "periodId",
        "version",
        "kind",
        "status",
        "moduleVersion",
        "executionId",
        "previousSha256",
        "supersedes",
        "basisRef",
        "content",
    )
    check_fields(obj, allowed, path)
    if obj["schemaVersion"] != SNAPSHOT_VERSION:
        fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported snapshot version")
    kind = require_enum(obj["kind"], (KIND_OPENING, KIND_MONTH), path + "/kind")
    require_enum(obj["status"], (STATUS_CONFIRMED,), path + "/status")
    require_int(obj["version"], path + "/version", minimum=1)
    period_id = ids.require_id(obj["periodId"], path + "/periodId")
    ids.parse_period(period_id, path + "/periodId")
    ids.require_currency(obj["currency"], path + "/currency")
    ids.require_id(obj["companyId"], path + "/companyId")
    ids.require_id(obj["ledgerId"], path + "/ledgerId")
    ids.require_id(obj["module"], path + "/module")
    ids.require_id(obj["objectId"], path + "/objectId")
    ids.require_module_version(obj["moduleVersion"], path + "/moduleVersion")
    previous = obj["previousSha256"]
    if kind == KIND_OPENING:
        if previous is not None:
            fail(
                E_SNAPSHOT_CHAIN,
                path + "/previousSha256",
                "an opening snapshot must not have a predecessor",
            )
        if obj["executionId"] is not None:
            fail(
                E_SNAPSHOT_CHAIN,
                path + "/executionId",
                "an opening snapshot has no producing execution",
            )
    else:
        previous = ids.require_hash(previous, path + "/previousSha256")
        require_uuid4(obj["executionId"], path + "/executionId")
    supersedes = obj["supersedes"]
    if supersedes is not None:
        ids.require_hash(supersedes, path + "/supersedes")
    _require_ref(obj["basisRef"], path + "/basisRef")
    require_object(obj["content"], path + "/content")
    return Snapshot(obj, path)


def parse_confirmation(obj, path="/confirmation", require_posting=False):
    require_object(obj, path)
    required = (
        "schemaVersion",
        "id",
        "kind",
        "companyId",
        "ledgerId",
        "currency",
        "module",
        "objectId",
        "periodId",
        "contentSha256",
        "confirmedAt",
    )
    allowed = required + (
        "resultSha256",
        "financialStatus",
        "postingRef",
        "posting",
        "reason",
        "unresolvedMatters",
    )
    check_fields(obj, required, path, allowed=allowed)
    if obj["schemaVersion"] != CONFIRMATION_VERSION:
        fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported confirmation version")
    ids.require_id(obj["id"], path + "/id")
    kind = require_enum(obj["kind"], (CONFIRM_OPENING, CONFIRM_CLOSE), path + "/kind")
    ids.require_id(obj["companyId"], path + "/companyId")
    ids.require_id(obj["ledgerId"], path + "/ledgerId")
    ids.require_currency(obj["currency"], path + "/currency")
    ids.require_id(obj["module"], path + "/module")
    ids.require_id(obj["objectId"], path + "/objectId")
    period_id = ids.require_id(obj["periodId"], path + "/periodId")
    ids.parse_period(period_id, path + "/periodId")
    ids.require_hash(obj["contentSha256"], path + "/contentSha256")
    ids.parse_timestamp(obj["confirmedAt"], path + "/confirmedAt")
    if kind == CONFIRM_CLOSE:
        ids.require_hash(obj["resultSha256"], path + "/resultSha256")
        status = require_enum(
            obj["financialStatus"], ("posted", "notRequired"), path + "/financialStatus"
        )
        matters = require_array(obj["unresolvedMatters"], path + "/unresolvedMatters")
        if matters:
            fail(
                E_SNAPSHOT_UNCONFIRMED,
                path + "/unresolvedMatters",
                "an unresolved matter blocks publication",
            )
        if status == "posted":
            _require_ref(obj["postingRef"], path + "/postingRef")
            if "posting" in obj:
                posting = mer.parse_posting_projection(obj["posting"], path + "/posting")
                if sha256_hex(posting) != obj["postingRef"]["sha256"]:
                    fail(
                        E_SNAPSHOT_CHAIN,
                        path + "/posting",
                        "the posting digest does not match postingRef",
                    )
                if (
                    posting["companyId"] != obj["companyId"]
                    or posting["ledgerId"] != obj["ledgerId"]
                    or posting["periodId"] != obj["periodId"]
                    or posting["currency"] != obj["currency"]
                ):
                    fail(
                        E_SNAPSHOT_CHAIN,
                        path + "/posting",
                        "the posting identity does not match the confirmation",
                    )
            elif require_posting:
                fail(
                    E_SNAPSHOT_UNCONFIRMED,
                    path + "/posting",
                    "a posted confirmation requires its complete posting projection",
                )
        else:
            require_text(obj["reason"], path + "/reason")
            if "posting" in obj or "postingRef" in obj:
                fail(
                    E_SNAPSHOT_UNCONFIRMED,
                    path,
                    "a notRequired confirmation must not carry a posting projection",
                )
    return obj


def _read_bytes(path):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        fail(E_SNAPSHOT_IO, "/", "snapshot file could not be read")


def _parse_adjustment(raw, path):
    check_fields(
        raw,
        (
            "kind",
            "companyId",
            "ledgerId",
            "businessId",
            "previousExecutionId",
            "newExecutionId",
            "previousPostingRef",
            "newPostingRef",
            "authorizedAt",
        ),
        path,
    )
    require_uuid4(raw["previousExecutionId"], path + "/previousExecutionId")
    require_uuid4(raw["newExecutionId"], path + "/newExecutionId")
    _require_ref(raw["previousPostingRef"], path + "/previousPostingRef")
    _require_ref(raw["newPostingRef"], path + "/newPostingRef")
    ids.parse_timestamp(raw["authorizedAt"], path + "/authorizedAt")


def parse_confirmation_evidence(obj, path="/confirmationEvidence"):
    """Validate the explicit external confirmation evidence table."""
    require_object(obj, path)
    table = {}
    for key in obj:
        item_path = pointer(path, key)
        entry = require_object(obj[key], item_path)
        ids.require_id(key, item_path)
        ids.require_id(entry.get("companyId"), item_path + "/companyId")
        ids.require_id(entry.get("ledgerId"), item_path + "/ledgerId")
        ids.require_hash(entry.get("businessId"), item_path + "/businessId")
        kind = entry.get("kind")
        if kind == "posting":
            mer.parse_posting_projection(entry, item_path)
        elif kind == "adjustment":
            _parse_adjustment(entry, item_path)
        else:
            fail(
                E.E_EVIDENCE_KIND,
                item_path + "/kind",
                "unsupported confirmation evidence kind",
            )
        table[key] = entry
    return table


def _resolve_confirmation_evidence(table, ref, kind, business, path):
    if table is None:
        fail(
            E_SNAPSHOT_UNCONFIRMED,
            path,
            "a posted publication requires explicit external posting evidence",
        )
    entry = table.get(ref["id"])
    if entry is None:
        fail(
            E_SNAPSHOT_UNCONFIRMED,
            path,
            "the confirmation evidence entry is missing",
        )
    if entry["kind"] != kind:
        fail(E.E_EVIDENCE_KIND, path, "the confirmation evidence has another kind")
    if sha256_hex(entry) != ref["sha256"]:
        fail(E.E_DIGEST_MISMATCH, path, "the confirmation evidence digest differs")
    if entry["businessId"] != business:
        fail(E.E_EVIDENCE_IDENTITY, path, "the confirmation evidence belongs to another business")
    return entry


def _parse_correction_authorization(obj, path="/correction"):
    require_object(obj, path)
    required = (
        "schemaVersion",
        "kind",
        "companyId",
        "ledgerId",
        "currency",
        "module",
        "objectId",
        "periodId",
        "currentVersion",
        "currentSha256",
        "currentExecutionId",
        "reason",
        "authorizedAt",
    )
    allowed = required + ("adjustmentRef",)
    check_fields(obj, required, path, allowed=allowed)
    if obj["schemaVersion"] != CORRECTION_VERSION:
        fail(
            E_VERSION_UNSUPPORTED,
            path + "/schemaVersion",
            "unsupported correction authorization version",
        )
    require_enum(obj["kind"], ("correction",), path + "/kind")
    ids.require_id(obj["companyId"], path + "/companyId")
    ids.require_id(obj["ledgerId"], path + "/ledgerId")
    ids.require_currency(obj["currency"], path + "/currency")
    ids.require_id(obj["module"], path + "/module")
    ids.require_id(obj["objectId"], path + "/objectId")
    period_id = ids.require_id(obj["periodId"], path + "/periodId")
    ids.parse_period(period_id, path + "/periodId")
    require_int(obj["currentVersion"], path + "/currentVersion", minimum=1)
    ids.require_hash(obj["currentSha256"], path + "/currentSha256")
    require_uuid4(obj["currentExecutionId"], path + "/currentExecutionId")
    require_text(obj["reason"], path + "/reason")
    ids.parse_timestamp(obj["authorizedAt"], path + "/authorizedAt")
    if "adjustmentRef" in obj:
        _require_ref(obj["adjustmentRef"], path + "/adjustmentRef")
    return obj


class SnapshotStore(object):
    """A controlled state directory scoped to one business object."""

    def __init__(self, root, company_id, ledger_id, currency, module, object_id):
        self.root = os.path.abspath(root)
        self.company_id = ids.require_id(company_id, "/companyId")
        self.ledger_id = ids.require_id(ledger_id, "/ledgerId")
        self.currency = ids.require_currency(currency, "/currency")
        self.module = ids.require_id(module, "/module")
        self.object_id = ids.require_id(object_id, "/objectId")

    def period_dir(self, period_id):
        ids.parse_period(period_id, "/periodId")
        return os.path.join(
            self.root,
            self.company_id,
            self.ledger_id,
            self.module,
            self.object_id,
            period_id,
        )

    def _check_identity(self, raw, path):
        pairs = (
            ("companyId", raw.get("companyId"), self.company_id),
            ("ledgerId", raw.get("ledgerId"), self.ledger_id),
            ("currency", raw.get("currency"), self.currency),
            ("module", raw.get("module"), self.module),
            ("objectId", raw.get("objectId"), self.object_id),
        )
        for field, actual, expected in pairs:
            if actual != expected:
                fail(E_SNAPSHOT_CHAIN, path + "/" + field, "snapshot identity does not match the store")

    def _parse_dir(self, period_id):
        directory = self.period_dir(period_id)
        if not os.path.isdir(directory):
            return []
        snapshots = []
        for name in sorted(os.listdir(directory)):
            if _FILE_RE.match(name) is None:
                continue
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            obj = load_bytes(_read_bytes(path))
            snap = parse_snapshot(obj, "/snapshot")
            self._check_identity(snap.raw, "/snapshot")
            if snap.raw["periodId"] != period_id:
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/snapshot/periodId",
                    "snapshot period does not match its directory",
                )
            confirmation_path = os.path.join(
                directory, "v%06d.confirmation.json" % snap.version
            )
            if not os.path.isfile(confirmation_path):
                fail(
                    E_SNAPSHOT_UNCONFIRMED,
                    "/snapshot",
                    "a version without its confirmation cannot be used",
                )
            confirmation = parse_confirmation(
                load_bytes(_read_bytes(confirmation_path)),
                "/confirmation",
                require_posting=True,
            )
            self._check_confirmation(confirmation, snap)
            expected_kind = (
                CONFIRM_OPENING
                if snap.raw["kind"] == KIND_OPENING
                else CONFIRM_CLOSE
            )
            if confirmation["kind"] != expected_kind:
                fail(
                    E_SNAPSHOT_UNCONFIRMED,
                    "/confirmation/kind",
                    "the confirmation kind does not match the snapshot",
                )
            if (
                confirmation["id"] != snap.raw["basisRef"]["id"]
                or sha256_hex(confirmation) != snap.raw["basisRef"]["sha256"]
            ):
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/snapshot/basisRef",
                    "the snapshot does not reference its own confirmation",
                )
            snapshots.append(Snapshot(snap.raw, path))
        return snapshots

    def list_periods(self):
        base = os.path.join(self.root, self.company_id, self.ledger_id, self.module, self.object_id)
        if not os.path.isdir(base):
            return []
        periods = []
        for name in sorted(os.listdir(base)):
            if os.path.isdir(os.path.join(base, name)) and re.match(r"^[0-9]{4}-[0-9]{2}$", name):
                periods.append(name)
        return periods

    def effective(self, period_id):
        snapshots = self._parse_dir(period_id)
        if not snapshots:
            return None
        by_sha = {snap.sha256: snap for snap in snapshots}
        superseded = set()
        for snap in snapshots:
            target = snap.raw["supersedes"]
            if target is None:
                continue
            if target not in by_sha:
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/snapshot/supersedes",
                    "a correction references a missing version",
                )
            superseded.add(target)
        current = [snap for snap in snapshots if snap.sha256 not in superseded]
        if len(current) != 1:
            fail(
                E_SNAPSHOT_AMBIGUOUS,
                "/snapshot",
                "the period does not have exactly one effective version",
            )
        return current[0]

    def read_effective(self, period_id):
        snap = self.effective(period_id)
        if snap is None:
            return None
        if snap.raw["status"] != STATUS_CONFIRMED:
            fail(E_SNAPSHOT_UNCONFIRMED, "/snapshot/status", "the snapshot is not confirmed")
        return snap

    def read_prior(self, current_period):
        expected = previous_period(current_period)
        periods = [period for period in self.list_periods() if month_index(period) < month_index(current_period)]
        if not periods:
            fail(
                E_SNAPSHOT_MISSING,
                "/snapshot",
                "no confirmed predecessor exists; an explicit opening baseline is required",
            )
        latest = max(periods, key=month_index)
        if latest != expected:
            fail(
                E_SNAPSHOT_SKIP,
                "/snapshot",
                "the preceding month is missing; months cannot be skipped",
            )
        self.verify_chain(expected)
        snap = self.read_effective(expected)
        if snap is None:
            fail(E_SNAPSHOT_UNCONFIRMED, "/snapshot", "the predecessor is not confirmed")
        return snap

    def verify_chain(self, through_period=None):
        periods = self.list_periods()
        if through_period is not None:
            limit = month_index(through_period)
            periods = [period for period in periods if month_index(period) <= limit]
        periods.sort(key=month_index)
        previous_sha = None
        previous_actual = None
        last = None
        for period in periods:
            snap = self.read_effective(period)
            if snap is None:
                fail(E_SNAPSHOT_UNCONFIRMED, "/snapshot", "a chain period has no effective version")
            if previous_actual is not None and period != next_period(previous_actual):
                fail(E_SNAPSHOT_SKIP, "/snapshot", "the snapshot chain skips a month")
            if snap.raw["previousSha256"] != previous_sha:
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/snapshot/previousSha256",
                    "the predecessor digest does not match the effective predecessor",
                )
            previous_sha = snap.sha256
            previous_actual = period
            last = snap
        return last

    def _acquire_lock(self, directory):
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError:
            fail(E_SNAPSHOT_IO, "/", "state directory could not be created")
        lock_path = os.path.join(directory, ".publish.lock")
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            fail(E_SNAPSHOT_BUSY, "/", "another publisher holds the period lock")
        except OSError:
            fail(E_SNAPSHOT_IO, "/", "the period lock could not be created")
        try:
            os.write(lock_fd, b"publisher")
        finally:
            # The lock is the file's existence, not the descriptor; close it so
            # the descriptor cannot leak.
            os.close(lock_fd)
        return lock_path

    def _release_lock(self, lock_path):
        try:
            os.unlink(lock_path)
        except OSError:
            pass

    def _write_locked(self, period_id, snapshot_obj, confirmation_obj):
        directory = self.period_dir(period_id)
        version = snapshot_obj["version"]
        final = os.path.join(directory, "v%06d.json" % version)
        if os.path.exists(final):
            fail(E_SNAPSHOT_CONFLICT, "/snapshot", "the target version already exists")
        suffix = ".tmp.%d" % os.getpid()
        temp = os.path.join(directory, ".v%06d.json%s" % (version, suffix))
        payload = canonical_bytes(snapshot_obj)
        with open(temp, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if load_bytes(_read_bytes(temp)) != snapshot_obj:
            fail(E_SNAPSHOT_IO, "/", "the temporary snapshot did not round-trip")
        confirmation_path = os.path.join(directory, "v%06d.confirmation.json" % version)
        with open(confirmation_path, "wb") as handle:
            handle.write(canonical_bytes(confirmation_obj))
            handle.flush()
            os.fsync(handle.fileno())
        # The confirmation is durable before the snapshot becomes visible, so an
        # interrupted publication cannot leave a snapshot that is readable as a
        # predecessor without its confirmation.
        os.replace(temp, final)
        return Snapshot(snapshot_obj, final)

    def _next_version(self, period_id):
        snapshots = self._parse_dir(period_id)
        if not snapshots:
            return 1
        return max(snap.version for snap in snapshots) + 1

    def seed_opening(self, snapshot_obj, confirmation_obj):
        confirmation = parse_confirmation(confirmation_obj, "/confirmation")
        prepared = dict(snapshot_obj)
        prepared["basisRef"] = {
            "id": confirmation["id"],
            "sha256": sha256_hex(confirmation),
        }
        snap = parse_snapshot(prepared, "/snapshot")
        if snap.raw["kind"] != KIND_OPENING:
            fail(E_SNAPSHOT_CHAIN, "/snapshot/kind", "seed requires an opening snapshot")
        self._check_identity(snap.raw, "/snapshot")
        if confirmation["kind"] != CONFIRM_OPENING:
            fail(E_SNAPSHOT_UNCONFIRMED, "/confirmation/kind", "seed requires an opening confirmation")
        self._check_confirmation(confirmation, snap)
        period_id = snap.period_id
        lock_path = self._acquire_lock(self.period_dir(period_id))
        try:
            existing = self.effective(period_id)
            if existing is not None:
                if existing.sha256 == snap.sha256:
                    return existing
                fail(E_SNAPSHOT_CONFLICT, "/snapshot", "an opening baseline already exists")
            if snap.version != 1:
                fail(
                    E_SNAPSHOT_CORRECTION,
                    "/snapshot/version",
                    "the opening baseline must be version 1",
                )
            return self._write_locked(period_id, prepared, confirmation)
        finally:
            self._release_lock(lock_path)

    def _check_confirmation(self, confirmation, snap):
        if confirmation["companyId"] != self.company_id or confirmation["ledgerId"] != self.ledger_id:
            fail(E_SNAPSHOT_CHAIN, "/confirmation", "confirmation belongs to another company or ledger")
        if confirmation["module"] != self.module or confirmation["objectId"] != self.object_id:
            fail(E_SNAPSHOT_CHAIN, "/confirmation", "confirmation belongs to another module object")
        if confirmation["currency"] != self.currency:
            fail(E_SNAPSHOT_CHAIN, "/confirmation/currency", "confirmation currency differs")
        if confirmation["periodId"] != snap.period_id:
            fail(E_SNAPSHOT_CHAIN, "/confirmation/periodId", "confirmation period differs")
        if confirmation["contentSha256"] != sha256_hex(snap.content):
            fail(E_SNAPSHOT_CHAIN, "/confirmation/contentSha256", "confirmation content digest differs")

    def publish(
        self,
        snapshot_obj,
        confirmation_obj,
        result=None,
        review=None,
        confirmation_evidence=None,
        correction=None,
    ):
        """Publish one confirmed month version.

        ``result`` is the immutable original execution result, ``review`` the
        original review (for the ``postedAt`` window) and
        ``confirmation_evidence`` the explicit external evidence table. A
        ``posted`` confirmation must carry a complete formal projection either
        embedded as ``posting`` or supplied in that table; a ``notRequired``
        confirmation is only accepted for a result with no candidate vouchers.
        ``correction`` requests a versioned replacement of the current version.
        """
        confirmation = parse_confirmation(
            confirmation_obj, "/confirmation", require_posting=False
        )
        evidence = (
            None
            if confirmation_evidence is None
            else parse_confirmation_evidence(confirmation_evidence)
        )
        prepared_confirmation = dict(confirmation)
        if confirmation["kind"] == CONFIRM_CLOSE:
            status = confirmation["financialStatus"]
            if status == "posted":
                if result is None:
                    fail(
                        E_SNAPSHOT_UNCONFIRMED,
                        "/confirmation",
                        "a posted publication requires the original result",
                    )
                if not result.candidate_vouchers:
                    fail(
                        E_SNAPSHOT_UNCONFIRMED,
                        "/confirmation",
                        "a posted publication requires candidate vouchers",
                    )
                if result.execution_record.status != "success" or result.issues:
                    fail(
                        E_SNAPSHOT_UNCONFIRMED,
                        "/confirmation",
                        "an unresolved result cannot be published",
                    )
                posting = confirmation.get("posting")
                if posting is None:
                    posting = _resolve_confirmation_evidence(
                        evidence,
                        confirmation["postingRef"],
                        "posting",
                        result.execution_record.business_id,
                        "/confirmation/postingRef",
                    )
                mer.check_posting_projection(
                    result,
                    posting,
                    self.currency,
                    review.as_of if review is not None else None,
                    "/confirmation/posting",
                )
                if sha256_hex(posting) != confirmation["postingRef"]["sha256"]:
                    fail(
                        E_SNAPSHOT_CHAIN,
                        "/confirmation/posting",
                        "the posting digest does not match postingRef",
                    )
                prepared_confirmation["posting"] = posting
            else:
                if result is None:
                    fail(
                        E_SNAPSHOT_UNCONFIRMED,
                        "/confirmation",
                        "publication requires the original result",
                    )
                if result.candidate_vouchers:
                    fail(
                        E_SNAPSHOT_UNCONFIRMED,
                        "/confirmation",
                        "notRequired cannot cover a result with candidate vouchers",
                    )
        confirmation = parse_confirmation(
            prepared_confirmation, "/confirmation", require_posting=True
        )
        prepared = dict(snapshot_obj)
        prepared["basisRef"] = {
            "id": confirmation["id"],
            "sha256": sha256_hex(confirmation),
        }
        snap = parse_snapshot(prepared, "/snapshot")
        if snap.raw["kind"] != KIND_MONTH:
            fail(
                E_SNAPSHOT_CHAIN,
                "/snapshot/kind",
                "publication requires a monthly snapshot",
            )
        self._check_identity(snap.raw, "/snapshot")
        if confirmation["kind"] != CONFIRM_CLOSE:
            fail(
                E_SNAPSHOT_UNCONFIRMED,
                "/confirmation/kind",
                "publication requires a period-close confirmation",
            )
        self._check_confirmation(confirmation, snap)
        if result is not None:
            if confirmation["resultSha256"] != sha256_hex(result.to_dict()):
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/confirmation/resultSha256",
                    "confirmation result digest differs",
                )
            record = result.execution_record
            if record.execution_id != snap.raw["executionId"]:
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/snapshot/executionId",
                    "snapshot execution differs from the result",
                )
        period_id = snap.period_id
        directory = self.period_dir(period_id)
        lock_path = self._acquire_lock(directory)
        try:
            prior = self.read_effective(previous_period(period_id))
            if prior is None:
                fail(
                    E_SNAPSHOT_MISSING,
                    "/snapshot",
                    "the preceding month is not confirmed",
                )
            if snap.raw["previousSha256"] != prior.sha256:
                fail(
                    E_SNAPSHOT_CHAIN,
                    "/snapshot/previousSha256",
                    "the predecessor digest differs",
                )
            existing = self.effective(period_id)
            if correction is not None:
                authorization = _parse_correction_authorization(
                    correction.get("authorization"), "/correction"
                )
                if existing is None:
                    fail(
                        E_SNAPSHOT_CORRECTION,
                        "/correction",
                        "there is no current version to correct",
                    )
                if (
                    authorization["companyId"] != self.company_id
                    or authorization["ledgerId"] != self.ledger_id
                    or authorization["currency"] != self.currency
                    or authorization["module"] != self.module
                    or authorization["objectId"] != self.object_id
                    or authorization["periodId"] != period_id
                ):
                    fail(
                        E_SNAPSHOT_CORRECTION,
                        "/correction",
                        "the correction authorization belongs to another object",
                    )
                if (
                    authorization["currentVersion"] != existing.version
                    or authorization["currentSha256"] != existing.sha256
                    or authorization["currentExecutionId"]
                    != existing.raw["executionId"]
                ):
                    fail(
                        E_SNAPSHOT_CORRECTION,
                        "/correction",
                        "the correction authorization names another current version",
                    )
                if (
                    correction.get("currentVersion") != existing.version
                    or correction.get("currentSha256") != existing.sha256
                ):
                    fail(
                        E_SNAPSHOT_CORRECTION,
                        "/correction",
                        "the expected current version differs from the effective version",
                    )
                old_confirmation = parse_confirmation(
                    load_bytes(
                        _read_bytes(
                            os.path.join(
                                directory,
                                "v%06d.confirmation.json" % existing.version,
                            )
                        )
                    ),
                    "/confirmation",
                    require_posting=True,
                )
                if old_confirmation["financialStatus"] == "posted":
                    old_totals = mer.posting_totals(
                        old_confirmation["posting"], "/confirmation/posting"
                    )
                    if confirmation["financialStatus"] == "posted":
                        new_totals = mer.posting_totals(
                            confirmation["posting"], "/confirmation/posting"
                        )
                    else:
                        new_totals = {}
                    if new_totals != old_totals:
                        ref = authorization.get("adjustmentRef")
                        if ref is None:
                            fail(
                                E_SNAPSHOT_CORRECTION,
                                "/correction/adjustmentRef",
                                "a posted amount change requires an explicit adjustment confirmation",
                            )
                        adjustment = _resolve_confirmation_evidence(
                            evidence,
                            ref,
                            "adjustment",
                            result.execution_record.business_id,
                            "/correction/adjustmentRef",
                        )
                        if adjustment["previousExecutionId"] != existing.raw["executionId"]:
                            fail(
                                E_SNAPSHOT_CORRECTION,
                                "/correction/adjustmentRef",
                                "the adjustment names another previous execution",
                            )
                        if adjustment["newExecutionId"] != snap.raw["executionId"]:
                            fail(
                                E_SNAPSHOT_CORRECTION,
                                "/correction/adjustmentRef",
                                "the adjustment names another new execution",
                            )
                        if adjustment["previousPostingRef"] != old_confirmation["postingRef"]:
                            fail(
                                E_SNAPSHOT_CORRECTION,
                                "/correction/adjustmentRef",
                                "the adjustment names another previous posting",
                            )
                        if adjustment["newPostingRef"] != confirmation["postingRef"]:
                            fail(
                                E_SNAPSHOT_CORRECTION,
                                "/correction/adjustmentRef",
                                "the adjustment names another new posting",
                            )
                prepared["supersedes"] = existing.sha256
                version = existing.version + 1
            else:
                if existing is not None:
                    if existing.sha256 == snap.sha256:
                        return existing
                    fail(
                        E_SNAPSHOT_CONFLICT,
                        "/snapshot",
                        "a different confirmed version exists for this month; "
                        "an explicit correction is required",
                    )
                if snap.raw["supersedes"] is not None:
                    fail(
                        E_SNAPSHOT_CORRECTION,
                        "/snapshot/supersedes",
                        "there is no version to supersede",
                    )
                version = 1
            prepared["version"] = version
            parse_snapshot(prepared, "/snapshot")
            return self._write_locked(period_id, prepared, confirmation)
        finally:
            self._release_lock(lock_path)
