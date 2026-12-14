#!/usr/bin/env python3
"""Deterministic, offline display converter for the EFS-A03 delivery layer.

Reads a delivery manifest plus the *raw* JSON produced by the five accepted
entry points and emits a read-only delivery pack and a Markdown report.

Hard boundary (R3):

* The offline converter **never generates or approves ``已确认入账``**.  A local
  confirmation file, a manifest boolean, a recomputed digest or a perfect
  structural match cannot promote a candidate to a posting.  ``已确认入账`` is
  organized by the host only after it separately obtains an authorised,
  independent authoritative source; this tool provides a fillable evidence
  template but never applies it.
* The converter performs no amount arithmetic: it copies the values the engines
  reported and derives only the display state.
* It never posts, imports, journals, approves or closes anything; a candidate
  voucher is never presented as a formal voucher.
* Unknown target-system fields are not guessed here; the adapter boundary is in
  ``adapter-interface.md``.

Standard library only (Python 3.9+).
"""

import argparse
import hashlib
import json
import os
import sys

TOOL_NAME = "delivery_convert.py"
TOOL_VERSION = "1.3.0"
PACK_VERSION = "efs/delivery-pack/v1"
MANIFEST_VERSION = "efs/delivery-manifest/v1"

# The seven display states.  ``已确认入账`` is documented but is **not** produced
# by this offline tool: only the host may organize it after independent
# authoritative confirmation.  The other six are derived from engine facts.
STATUS_LEGEND = (
    ("已计算", "引擎已按显式政策完成确定性计算并产出结果，但本次没有候选凭证需要交付"
               "（如金额为零或无可结转余额）；不代表已入账。"),
    ("待复核", "执行成功但存在 warning、尾差（roundingDelta 非零）或未决事项；"
               "候选与明细不得直接交付，须人工复核。"),
    ("已生成候选", "已生成 status=candidate 的候选凭证，等待外部复核与权威确认；"
                   "候选不是正式凭证，也不是入账事实。"),
    ("已确认入账", "仅由宿主在另行取得授权的独立权威来源确认后自行组织展示；"
                   "离线转换与核对**永不**生成、核准或渲染该状态。"),
    ("无需处理", "引擎明确判定本期无需计提/无发生（如 not-started / not-scheduled / expired）"
                 "且没有候选，无需外部确认。"),
    ("阻断", "存在 blocking 问题或 conflict/rejected 判定；候选必须为空，不能继续，"
             "须先解决阻断原因。"),
    ("不适用", "当前安装包内没有该动作的可执行引擎（外部系统职责或尚未实现）；"
               "不得调用，也不得生成候选。"),
)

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


def _rel(base, path):
    return os.path.relpath(path, base).replace(os.sep, "/")


def _md(value):
    if value is None:
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_md(cell) for cell in row) + " |")
    return "\n".join(lines)


def _resolve(base, value):
    return os.path.normpath(os.path.join(base, value))


def _load_run(base, run):
    """Load the explicitly declared raw files; never scan a directory.

    ``run['rawFiles']`` is an explicit, ordered list of ``{role, path}`` where
    ``path`` is relative to the manifest directory.  Every declared file must
    exist; one and only one ``result``/``payload`` role is required.  The
    returned ``raw_entries`` keep the role so the delivery pack and the evidence
    index can index every raw artefact (including execution-record.json,
    voucher.json and summary.txt) instead of a hand-picked subset.
    """
    specifications = run.get("rawFiles")
    if not specifications:
        raise SystemExit(
            "run %s must declare an explicit rawFiles list" % run["runId"])
    result = None
    professional = None
    entries = []
    seen = set()
    for specification in specifications:
        role = specification.get("role")
        relative = specification.get("path")
        if not isinstance(role, str) or not role or not isinstance(relative, str) or not relative:
            raise SystemExit("run %s has an invalid rawFiles entry" % run["runId"])
        path = _resolve(base, relative)
        if path in seen:
            raise SystemExit("run %s declares the same raw file twice" % run["runId"])
        seen.add(path)
        if not os.path.isfile(path):
            raise SystemExit(
                "run %s declares a missing raw file: %s" % (run["runId"], relative))
        entries.append({
            "role": role,
            "path": _rel(base, path),
            "sha256": sha256_file(path),
            "size": os.path.getsize(path),
        })
        if role in ("result", "payload"):
            if result is not None:
                raise SystemExit("run %s declares multiple result files" % run["runId"])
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


def _professional_status(run, professional):
    if professional is None:
        return None
    if run["module"] == "profit-close":
        return "balanced" if professional.get("balanced") else "unbalanced"
    if run["module"] == "periodic-expense-accrual":
        schedule = professional.get("schedule") or {}
        return schedule.get("currentStatus") or professional.get("status")
    return professional.get("status")


def _currency(run, result, professional):
    for voucher in result.get("candidateVouchers", []):
        if voucher.get("currency"):
            return voucher["currency"]
    if professional and professional.get("currency"):
        return professional["currency"]
    return None


def _object_id(run, result, professional):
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


def _summary(run, result, professional):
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


def _rounding_differences(details):
    differences = []
    for detail in details:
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
    return differences


def _issue_differences(issues):
    return [
        {
            "kind": "issue",
            "code": issue.get("code"),
            "severity": issue.get("severity"),
            "path": issue.get("path"),
            "message": issue.get("message"),
        }
        for issue in issues
    ]


def derive_state(run, result, professional):
    """Derive one of the six offline display states (never 已确认入账)."""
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
        return "阻断", basis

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
        return "待复核", basis

    if candidates:
        basis.append("candidateVouchers=%d 且状态为 candidate" % len(candidates))
        basis.append("没有 warning、blocking 或非零尾差")
        basis.append("离线展示不据此声称已确认入账")
        return "已生成候选", basis

    if run["module"] == "periodic-expense-accrual":
        current = (professional or {}).get("schedule", {}).get("currentStatus")
        if current in TERMINAL_PERIODIC:
            basis.append("periodic schedule.currentStatus=" + str(current))
            basis.append("没有候选凭证")
            return "无需处理", basis

    if status == "success":
        basis.append("executionRecord.status=success 且没有候选凭证")
        basis.append("本次没有可交付金额（如零金额或无可结转余额）")
        return "已计算", basis

    basis.append("未命中其他状态，按待复核处理")
    return "待复核", basis


def _pending(run, result, state):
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


def build_pack(manifest_path):
    manifest_path = os.path.abspath(manifest_path)
    base = os.path.dirname(manifest_path)
    manifest = load_json(manifest_path)
    if manifest.get("schemaVersion") != MANIFEST_VERSION:
        raise SystemExit("unsupported manifest schemaVersion")
    identity = manifest["identity"]

    confirmations_present = bool(manifest.get("authoritativeConfirmations"))
    runs = []
    evidence_index = []
    for run in manifest["runs"]:
        result, professional, raw_files = _load_run(base, run)
        record = result["executionRecord"]
        state, basis = derive_state(run, result, professional)
        expectation = run.get("expectation")
        if expectation and expectation != state:
            raise SystemExit(
                "run %s expected display state %s but derived %s: %s"
                % (run["runId"], expectation, state, "; ".join(basis)))

        raw_entries = raw_files
        for entry in raw_entries:
            evidence_index.append(dict(entry, runId=run["runId"]))

        synthetic = bool(run.get("synthetic"))
        if synthetic:
            basis = list(basis) + [
                "合成规则样例：仅覆盖展示规则，不是真实入口执行"]
        pack_run = {
            "runId": run["runId"],
            "module": run["module"],
            "moduleVersion": record.get("moduleVersion"),
            "actionIds": list(run.get("actionIds", [])),
            "entryPoint": run.get("entryPoint"),
            "label": run.get("label", run["module"]),
            "synthetic": synthetic,
            "syntheticNote": run.get("note") if synthetic else None,
            "objectId": _object_id(run, result, professional),
            "professionalStatus": _professional_status(run, professional),
            "displayState": state,
            "stateBasis": basis,
            "identity": {
                "companyId": record.get("companyId"),
                "ledgerId": record.get("ledgerId"),
                "periodId": record.get("periodId"),
                "currency": _currency(run, result, professional)
                or identity.get("currency"),
            },
            "source": {
                "sourceSystem": record.get("sourceSystem"),
                "sourceId": record.get("sourceId"),
                "businessId": record.get("businessId"),
            },
            "execution": {
                "executionId": record.get("executionId"),
                "status": record.get("status"),
                "decision": record.get("decision"),
                "startedAt": record.get("startedAt"),
                "finishedAt": record.get("finishedAt"),
                "inputSha256": record.get("inputSha256"),
                "outputSha256": record.get("outputSha256"),
            },
            "details": [dict(item) for item in result.get("details", [])],
            "summary": _summary(run, result, professional),
            "candidates": [dict(item) for item in result.get("candidateVouchers", [])],
            "differences": (_rounding_differences(result.get("details", []))
                            + _issue_differences(result.get("issues", []))),
            "pending": _pending(run, result, state),
            "evidence": [dict(item) for item in record.get("evidence", [])],
            "rawFiles": raw_entries,
        }
        runs.append(pack_run)

    pack = {
        "schemaVersion": PACK_VERSION,
        "tool": {
            "name": TOOL_NAME,
            "version": TOOL_VERSION,
            "mode": "display-only",
            "recomputesAmounts": False,
            "postsOrImports": False,
        },
        "task": manifest["task"],
        "identity": identity,
        "scope": manifest.get("scope", {}),
        "statusLegend": [{"state": name, "definition": text}
                         for name, text in STATUS_LEGEND],
        "postingPolicy": {
            "offlineDisplayClaimsPosted": False,
            "hostOrganizedOnly": True,
            "note": "离线转换/核对永不生成或核准“已确认入账”；该状态只能由宿主在"
                    "另行取得授权的独立权威来源确认后自行组织展示。",
            "hostEvidenceTemplate": "posting-evidence-template.md",
        },
        "reviewMaterials": {
            "authoritativeConfirmationsPresent": confirmations_present,
            "appliedToDisplay": False,
            "note": "清单中的本地确认只作为提交复核的材料，离线展示不据此抬升状态。",
        },
        "runs": runs,
        "notApplicable": manifest.get("notApplicable", []),
        "evidenceIndex": evidence_index,
        "boundary": {
            "candidateIsNotFormalVoucher": True,
            "projectedBalanceIsNotFact": True,
            "automaticPostingProhibited": True,
            "hostOrganizedPosting": True,
            "noFormalImport": True,
            "noJournalizing": True,
            "noApproval": True,
            "noClose": True,
            "noRecalculation": True,
            "unknownTargetFieldsBlockImport": True,
        },
    }
    return pack, base


def render_report(pack):
    lines = []
    lines.append("# 月末结果交付报告（只读展示）")
    lines.append("")
    lines.append("> 由 `%s` v%s 从五个入口的真实输出生成；只读、不重算、不导入、"
                 "不登账、不审核、不结账。" % (TOOL_NAME, TOOL_VERSION))
    lines.append("")
    task = pack["task"]
    identity = pack["identity"]
    lines.append("## 1. 任务与范围")
    lines.append("")
    lines.append(_table(
        ["项目", "值"],
        [["任务", task.get("taskNumber")],
         ["标题", task.get("title")],
         ["任务 ID", task.get("taskId")],
         ["基线提交", task.get("baseline")],
         ["范围", task.get("scope")],
         ["运行次数", len(pack["runs"])],
         ["不适用动作数", len(pack["notApplicable"])]]))
    lines.append("")
    lines.append("## 2. 身份与边界")
    lines.append("")
    lines.append(_table(
        ["企业 companyId", "账套 ledgerId", "本位币", "期间 periodId"],
        [[identity.get("companyId"), identity.get("ledgerId"),
          identity.get("currency"), identity.get("periodId")]]))
    lines.append("")
    lines.append("- 身份只来自显式工作区绑定与引擎输出，不由显示名、路径或文件名推导。")
    lines.append("- 候选凭证 `status=candidate`，不是正式凭证；不出现正式凭证号。")
    lines.append("- **离线转换/核对永不生成或核准“已确认入账”**；该状态只能由宿主在"
                 "另行取得授权的独立权威来源确认后自行组织展示。")
    lines.append("- 清单中的本地确认（若有）只作为提交复核材料，不参与状态抬升。")
    lines.append("- 预测余额、快照内容与候选金额都不是正式账簿事实。")
    lines.append("")
    lines.append("## 3. 展示状态图例（七种）")
    lines.append("")
    lines.append(_table(["状态", "定义"],
                        [[name, text] for name, text in STATUS_LEGEND]))
    lines.append("")
    lines.append("## 4. 五模块总览")
    lines.append("")
    rows = []
    for run in pack["runs"]:
        rows.append([
            run["label"],
            run["module"],
            ", ".join(run["actionIds"]),
            run["objectId"],
            run["professionalStatus"],
            run["execution"]["status"],
            run["execution"]["decision"],
            run["displayState"] + ("（合成规则样例）" if run.get("synthetic") else ""),
            len(run["candidates"]),
            run["source"]["sourceSystem"],
        ])
    lines.append(_table(
        ["模块", "module", "动作", "对象", "专业状态", "执行状态", "决策",
         "展示状态", "候选数", "来源系统"], rows))
    lines.append("")
    lines.append("## 5. 分模块明细")
    lines.append("")
    for index, run in enumerate(pack["runs"], start=1):
        lines.append("### 5.%d %s（`%s`）" % (index, run["label"], run["runId"]))
        lines.append("")
        lines.append("**展示状态：%s**" % run["displayState"])
        lines.append("")
        if run.get("synthetic"):
            lines.append("> **合成规则样例**：仅用于覆盖展示规则，不是真实入口执行，"
                         "也不构成任何账簿事实。")
            lines.append("")
        lines.append("状态依据：")
        for item in run["stateBasis"]:
            lines.append("- " + item)
        lines.append("")
        lines.append(_table(
            ["项目", "值"],
            [["module", run["module"]],
             ["moduleVersion", run["moduleVersion"]],
             ["入口", run["entryPoint"]],
             ["动作", ", ".join(run["actionIds"])],
             ["对象", run["objectId"]],
             ["企业 / 账套 / 期间 / 币种",
              "%s / %s / %s / %s" % (
                  run["identity"]["companyId"], run["identity"]["ledgerId"],
                  run["identity"]["periodId"], run["identity"]["currency"])],
             ["来源系统 / 来源编号",
              "%s / %s" % (run["source"]["sourceSystem"],
                           run["source"]["sourceId"])],
             ["businessId", run["source"]["businessId"]],
             ["executionId", run["execution"]["executionId"]],
             ["执行状态 / 决策",
              "%s / %s" % (run["execution"]["status"],
                           run["execution"]["decision"])],
             ["inputSha256", run["execution"]["inputSha256"]],
             ["outputSha256", run["execution"]["outputSha256"]]]))
        lines.append("")
        lines.append("**计算明细（原样引用）**")
        lines.append("")
        if run["details"]:
            lines.append(_table(
                ["detailId", "rawAmount", "amount", "roundingDelta", "slot"],
                [[d.get("detailId"), d.get("rawAmount"), d.get("amount"),
                  d.get("roundingDelta"), d.get("slot") or ""]
                 for d in run["details"]]))
        else:
            lines.append("_本次没有计算明细行。_")
        lines.append("")
        lines.append("**汇总（引用引擎自身字段，不做跨行/跨模块加总）**")
        lines.append("")
        if run["summary"]:
            lines.append(_table(["字段", "值"],
                                [[k, v] for k, v in run["summary"].items()]))
        else:
            lines.append("_该模块没有独立汇总字段。_")
        lines.append("")
        lines.append("**候选凭证（`status=candidate`，不是正式凭证）**")
        lines.append("")
        if run["candidates"]:
            for voucher in run["candidates"]:
                lines.append("- `%s` slot=`%s` voucherId=`%s` status=`%s`" % (
                    voucher.get("summary", ""), voucher.get("slot"),
                    voucher.get("voucherId"), voucher.get("status")))
                lines.append("")
                lines.append(_table(
                    ["side", "accountCode", "amount"],
                    [[entry.get("side"), entry.get("accountCode"),
                      entry.get("amount")] for entry in voucher.get("entries", [])]))
                lines.append("")
        else:
            lines.append("_本次没有候选凭证。_")
            lines.append("")
        lines.append("**差异**")
        lines.append("")
        if run["differences"]:
            lines.append(_table(
                ["kind", "标识", "说明", "值"],
                [[item.get("kind"),
                  item.get("detailId") or item.get("code"),
                  item.get("message") or item.get("note"),
                  item.get("roundingDelta") or ""]
                 for item in run["differences"]]))
        else:
            lines.append("_没有尾差或异常问题。_")
        lines.append("")
        lines.append("**待确认 / 下一步**")
        lines.append("")
        if run["pending"]:
            for item in run["pending"]:
                lines.append("- `%s`：%s" % (item.get("kind"), item.get("message")))
        else:
            lines.append("_无。_")
        lines.append("")
        lines.append("**证据索引（executionRecord.evidence）**")
        lines.append("")
        if run["evidence"]:
            lines.append(_table(["role", "sha256"],
                                [[item.get("role"), item.get("sha256")]
                                 for item in run["evidence"]]))
        else:
            lines.append("_没有证据条目。_")
        lines.append("")
        lines.append("**原始文件**")
        lines.append("")
        lines.append(_table(["role", "path", "sha256", "size"],
                            [[item["role"], item["path"], item["sha256"],
                              item["size"]] for item in run["rawFiles"]]))
        lines.append("")

    lines.append("## 6. 不适用动作与外部职责")
    lines.append("")
    if pack["notApplicable"]:
        lines.append(_table(
            ["动作", "名称", "原因"],
            [[item.get("actionId"), item.get("action"), item.get("reason")]
             for item in pack["notApplicable"]]))
    else:
        lines.append("_无。_")
    lines.append("")
    lines.append("## 7. 证据索引（全部已声明原始文件，%d 个）"
                 % len(pack["evidenceIndex"]))
    lines.append("")
    lines.append(_table(
        ["runId", "role", "path", "sha256", "size"],
        [[item["runId"], item["role"], item["path"], item["sha256"],
          item["size"]]
         for item in pack["evidenceIndex"]]))
    lines.append("")
    lines.append("## 8. 宿主组织“已确认入账”的证据索引（离线工具不生成）")
    lines.append("")
    lines.append("离线交付包**不包含**“已确认入账”运行。宿主若另行取得授权的独立"
                 "权威来源确认，应按 `posting-evidence-template.md` 与 "
                 "`templates/host-posting-evidence.json` 单独填写证据索引，"
                 "至少包含：外部对象/凭证号/来源定位、权威状态、企业/账套/币种/期间、"
                 "时间、范围，以及与候选的逐项核对结果。")
    lines.append("")
    lines.append("该证据文件由宿主维护，不由本工具生成或校验；本工具不写回任何冻结状态。")
    lines.append("")
    lines.append("## 9. 边界与限制")
    lines.append("")
    lines.append("- 本报告是**展示**，不是记账凭证、不是申报表、不是结账结果。")
    lines.append("- 候选凭证不能作为正式凭证；预测余额与快照不是正式事实。")
    lines.append("- 展示层不重复计算：金额与状态均引用引擎输出，仅做字段搬移与状态推导。")
    lines.append("- 离线转换/核对**永不**声称“已确认入账”；该状态只由宿主另行组织。")
    lines.append("- 正式入账、审核、结账、导入都不在本能力范围内。")
    lines.append("- 未知目标系统字段或辅助核算维度一律提示并阻断导入，"
                 "不得宣称可安全导入（见 `adapter-interface.md`）。")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Render a read-only delivery pack from raw module outputs.")
    parser.add_argument("--manifest", required=True,
                        help="delivery manifest JSON")
    parser.add_argument("--out", required=True,
                        help="output directory for delivery-pack.json and report")
    args = parser.parse_args(argv)

    pack, base = build_pack(args.manifest)
    os.makedirs(args.out, exist_ok=True)
    pack_path = os.path.join(args.out, "delivery-pack.json")
    with open(pack_path, "w", encoding="utf-8") as handle:
        json.dump(pack, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    report_path = os.path.join(args.out, "delivery-report.md")
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write(render_report(pack))
    evidence_path = os.path.join(args.out, "evidence-index.json")
    with open(evidence_path, "w", encoding="utf-8") as handle:
        json.dump({"schemaVersion": "efs/delivery-evidence-index/v1",
                   "scope": "raw-engine-files-only",
                   "files": pack["evidenceIndex"],
                   "hostPostingEvidence": {
                       "generated": False,
                       "template": "posting-evidence-template.md",
                   }},
                  handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    print("delivery pack: %s" % os.path.relpath(pack_path, os.getcwd()))
    print("delivery report: %s" % os.path.relpath(report_path, os.getcwd()))
    print("evidence index: %s" % os.path.relpath(evidence_path, os.getcwd()))
    print("runs=%d states=%s" % (
        len(pack["runs"]),
        ",".join(sorted({run["displayState"] for run in pack["runs"]}))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
