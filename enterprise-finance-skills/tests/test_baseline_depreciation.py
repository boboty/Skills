"""EFS-R01-T4 acceptance on the approved Baseline-0 five-asset workbook.

The suite replays the task contract's §5 scenario matrix (S1–S8) through the
real public entry point, one process per host turn, and adds the acceptance
terms the T4 task definition requires on top of §5:

* an effective-period change must not rewrite history (periods before the new
  ``effectivePeriod`` keep the confirmed basis), must be used from the month it
  takes effect, and must keep a confirmed external book opening
  (``book_confirmed``) apart from a rule-projected one (``projected``);
* a replacement installation must read the same external state without losing
  or rewriting what the previous installation remembered.

Materials live in ``tests/fixtures/baseline_zero``: a text-shaped sanitized copy
of the approved workbook (five asset rows plus the total row, every amount,
term, residual rate, purchase period and posting account preserved). The
independent DSH + DeepSeek host run uses the sanitized workbook itself; this
suite never opens the original business file and never reads ``scripts/*.py``
source to derive expectations.

What this module does not do: it does not simulate the host session and does not
decide PASS. The black-box host behaviour (no source reads, no hand-computed
identifiers, no split single-asset calls) is judged by a real independent
session, not here.
"""

import decimal
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts", "enterprise_month_end.py")
BUILD_TOOL = os.path.join(ROOT, "tools", "build_package.py")
FIXTURE_DIR = os.path.join(ROOT, "tests", "fixtures", "baseline_zero")
FIXTURE = os.path.join(FIXTURE_DIR, "baseline-zero.tsv")
FIXTURE_README = os.path.join(FIXTURE_DIR, "README.md")

# The approved sanitized workbook this fixture was derived from. The original
# business workbook is deliberately absent from the repository and is never
# read by these checks; only this provenance anchor is asserted.
APPROVED_WORKBOOK_SHA256 = (
    "cc4c8b0b4dea12275f276d859637bf3ce6a2d6db56df431460cdaf714a9346c4"
)

COMPANY = "demo-01"
LEDGER = "ledger-001"
CURRENCY = "CNY"
EXPENSE_ACCOUNT = "560207"
ACCUMULATED_ACCOUNT = "160201"
TARGET_PERIOD = "2026-11"
PACKAGE_VERSION = "2.2.0-rc1"

POLICY = {
    "scale": 2,
    "rounding": "HALF_UP",
    "depreciationMethod": "STRAIGHT_LINE",
    "startRule": "MONTH_AFTER_IN_SERVICE",
    "endRule": "DISPOSAL_MONTH",
}

# §5.1/S1 accepted results for the sanitized workbook under standard
# straight-line depreciation (the original sheet totals 797.37).
BASELINE_TOTAL_DEPRECIATION = "797.36"
BASELINE_ORIGINAL_TOTAL = "797.37"


def _invoke(args, cwd, entry=ENTRY):
    """Run the real entry point in an isolated interpreter from ``cwd``."""
    command = [sys.executable, "-I", "-B", "-S", entry] + list(args)
    return subprocess.run(
        command,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        encoding="utf-8",
    )


def _read_json(path):
    with io.open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path, payload):
    with io.open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return path


def _bytes(path):
    with io.open(path, "rb") as handle:
        return handle.read()


def _money(value):
    return decimal.Decimal(value or "0")


def _load_fixture():
    with io.open(FIXTURE, encoding="utf-8") as handle:
        lines = [line for line in handle.read().splitlines() if line.strip()]
    header = lines[0].split("\t")
    records = [dict(zip(header, line.split("\t"))) for line in lines[1:]]
    return header, records[:-1], records[-1]


def _asset_from_row(row, **overrides):
    """Translate one sanitized workbook row into one batch asset row.

    ``已计提期限（月）`` is the target month's closing count and
    ``期初累计折旧金额`` is the previous month-end (opening) book cumulative, so
    the row maps onto ``monthsBasis=CLOSING`` with no host-side "minus one".
    """
    purchase = row["资产购买期间"]
    asset = {
        "assetId": row["资产编码"],
        "assetName": row["资产名"],
        "originalCost": row["原值金额"],
        "usefulLifeMonths": int(row["折旧期限（月）"]),
        "inServicePeriod": "%s-%s" % (purchase[:4], purchase[4:6]),
        "residualRate": row["资产残值率（%）"],
        "expenseAccountCode": row["资产费用科目编码"],
        "accumulatedDepreciationCode": row["资产折旧科目编码"],
        "monthsDepreciated": int(row["已计提期限（月）"]),
        "monthsBasis": "CLOSING",
        "monthsPeriod": TARGET_PERIOD,
        "baselineCumulativeDepreciation": row["期初累计折旧金额"],
        "baselineSource": "book_confirmed",
    }
    asset.update(overrides)
    return asset


def _document(
    assets,
    company=COMPANY,
    ledger=LEDGER,
    period=TARGET_PERIOD,
    effective_period=None,
    accounts=True,
):
    document = {
        "schemaVersion": "efs/asset-basis/v1",
        "companyId": company,
        "ledgerId": ledger,
        "currency": CURRENCY,
        "periodId": period,
        "policy": dict(POLICY),
        "assets": assets,
    }
    if effective_period:
        document["effectivePeriod"] = effective_period
    if accounts:
        document["accounts"] = [
            {"code": EXPENSE_ACCOUNT, "name": "管理费用—折旧费"},
            {"code": ACCUMULATED_ACCOUNT, "name": "累计折旧"},
        ]
    return document


def _text_files(directory):
    for base, _dirs, names in os.walk(directory):
        for name in names:
            if os.path.splitext(name)[1].lower() in (".json", ".md", ".csv"):
                yield os.path.join(base, name)


class BaselineZeroAcceptance(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="efs-t4-baseline-")
        cls.header, cls.rows, cls.total = _load_fixture()

        # S1: one batch document, one call, remembered and computed.
        cls.import_state = os.path.join(cls.root, "state-import")
        cls.import_out = os.path.join(cls.root, "out-import")
        cls.import_input = _write_json(
            os.path.join(cls.root, "baseline-import.json"),
            _document(
                [
                    dict(_asset_from_row(row), externalCurrentDepreciation=row["本月折旧"])
                    for row in cls.rows
                ]
            ),
        )
        cls.import_process = _invoke(
            [
                "depreciate",
                "--period",
                TARGET_PERIOD,
                "--input",
                cls.import_input,
                "--save-basis",
                "--state",
                cls.import_state,
                "--out",
                cls.import_out,
            ],
            cls.root,
        )
        cls.import_result = None
        result_path = os.path.join(cls.import_out, "depreciation-batch-result.json")
        if os.path.exists(result_path):
            cls.import_result = _read_json(result_path)

        cls._package = None

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(dir=self.root, prefix="case-")

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    # -- helpers ---------------------------------------------------------

    def first_import_result(self):
        self.assertEqual(
            self.import_process.returncode,
            0,
            "first import failed: %s" % self.import_process.stderr,
        )
        self.assertIsNotNone(
            self.import_result,
            "first import produced no batch result: %s" % self.import_process.stderr,
        )
        return self.import_result

    def fresh_state(self, name="state"):
        target = os.path.join(self.work, name)
        shutil.copytree(self.import_state, target)
        return target

    def basis_path(self, state, company=COMPANY, ledger=LEDGER):
        return os.path.join(
            state, company, ledger, "fixed-asset-depreciation", "basis.json"
        )

    def run_path(self, state, period, company=COMPANY, ledger=LEDGER):
        return os.path.join(
            state, company, ledger, "fixed-asset-depreciation", "runs", period + ".json"
        )

    def compute(self, state, period, out_name, company=COMPANY, ledger=LEDGER, entry=ENTRY):
        out = os.path.join(self.work, out_name)
        process = _invoke(
            [
                "depreciate",
                "--period",
                period,
                "--state",
                state,
                "--company",
                company,
                "--ledger",
                ledger,
                "--out",
                out,
            ],
            self.work,
            entry=entry,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return out, _read_json(os.path.join(out, "depreciation-batch-result.json"))

    def detail(self, result, asset_id):
        for item in result["details"]:
            if item["assetId"] == asset_id:
                return item
        self.fail("asset %s is missing from the batch result" % asset_id)

    def voucher_entries(self, voucher):
        return {
            (entry["side"], entry["accountCode"]): entry["amount"]
            for entry in voucher["entries"]
        }

    def assert_no_posted_claim(self, directory):
        for path in _text_files(directory):
            with io.open(path, encoding="utf-8") as handle:
                text = handle.read()
            compact = "".join(text.split()).lower()
            with self.subTest(path=path):
                self.assertNotIn('"posted":true', compact)
                self.assertNotIn("已入账", text)
                self.assertNotIn("虚构", text)

    # -- Baseline-0 fixture ----------------------------------------------

    def test_01_fixture_preserves_approved_baseline(self):
        self.assertEqual(
            self.header,
            [
                "资产编码",
                "资产名",
                "折旧期限（月）",
                "已计提期限（月）",
                "资产折旧方法",
                "资产残值率（%）",
                "原值金额",
                "期初累计折旧金额",
                "本月折旧",
                "期末累计折旧/摊销",
                "净值",
                "资产购买期间",
                "资产费用科目编码",
                "资产折旧科目编码",
                "资产数量",
            ],
        )
        # Personal, place, category and model columns were removed by the
        # approved sanitization; none of them may creep back in.
        for removed in ("管理部门", "使用人员名称", "资产存放地点名称", "资产规格型号"):
            self.assertNotIn(removed, self.header)

        self.assertEqual([row["资产编码"] for row in self.rows], ["000010", "000017", "000018", "000019", "000020"])
        self.assertEqual(len(self.rows), 5)
        self.assertEqual(self.total["资产编码"], "合计：")
        for row in self.rows:
            self.assertTrue(row["资产名"].startswith("样例办公设备 "))
            self.assertEqual(row["资产折旧方法"], "年限平均")
            self.assertEqual(row["资产费用科目编码"], EXPENSE_ACCOUNT)
            self.assertEqual(row["资产折旧科目编码"], ACCUMULATED_ACCOUNT)

        # The total row is the workbook arithmetic, and the per-row identity
        # closing = opening + current still holds on the sanitized text.
        self.assertEqual(_money(self.total["原值金额"]), sum((_money(row["原值金额"]) for row in self.rows), decimal.Decimal(0)))
        self.assertEqual(_money(self.total["期初累计折旧金额"]), sum((_money(row["期初累计折旧金额"]) for row in self.rows), decimal.Decimal(0)))
        self.assertEqual(_money(self.total["本月折旧"]), sum((_money(row["本月折旧"]) for row in self.rows), decimal.Decimal(0)))
        self.assertEqual(_money(self.total["期末累计折旧/摊销"]), sum((_money(row["期末累计折旧/摊销"]) for row in self.rows), decimal.Decimal(0)))
        self.assertEqual(_money(self.total["净值"]), sum((_money(row["净值"]) for row in self.rows), decimal.Decimal(0)))
        self.assertEqual(int(self.total["资产数量"]), sum(int(row["资产数量"]) for row in self.rows))
        for row in self.rows:
            self.assertEqual(_money(row["期末累计折旧/摊销"]), _money(row["期初累计折旧金额"]) + _money(row["本月折旧"]))
            self.assertEqual(_money(row["净值"]), _money(row["原值金额"]) - _money(row["期末累计折旧/摊销"]))

        # Approved accounting facts that the acceptance numbers rest on.
        self.assertEqual(self.total["原值金额"], "38358.86")
        self.assertEqual(self.total["期初累计折旧金额"], "31324.85")
        self.assertEqual(self.total["本月折旧"], BASELINE_ORIGINAL_TOTAL)
        self.assertEqual(self.total["期末累计折旧/摊销"], "32122.22")
        self.assertEqual(self.total["净值"], "6236.64")
        self.assertEqual(self.total["资产数量"], "16")
        self.assertEqual([row["资产编码"] for row in self.rows if _money(row["本月折旧"]) == 0], ["000010", "000017"])

        with io.open(FIXTURE_README, encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn(APPROVED_WORKBOOK_SHA256, readme)
        self.assertIn("未读、未复制原始工作簿", readme)

    # -- S1 ---------------------------------------------------------------

    def test_02_s1_first_import_and_current_month(self):
        result = self.first_import_result()
        process = self.import_process
        self.assertEqual(process.stderr, "")
        self.assertIn("status=computed", process.stdout)
        self.assertIn("voucher=candidate", process.stdout)
        self.assertIn("assets=5", process.stdout)
        self.assertIn("total=%s" % BASELINE_TOTAL_DEPRECIATION, process.stdout)

        # One batch document carrying every row; the five rows were not split.
        document = _read_json(self.import_input)
        self.assertEqual(len(document["assets"]), 5)
        self.assertEqual(document["periodId"], TARGET_PERIOD)

        self.assertEqual(result["schemaVersion"], "efs/depreciation-batch-result/v1")
        self.assertEqual(result["moduleVersion"], "1.1.0")
        self.assertEqual(result["periodId"], TARGET_PERIOD)
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertIs(result["posted"], False)
        self.assertEqual(result["blockedAssets"], [])
        self.assertEqual(result["notEffectiveAssetIds"], [])

        totals = result["totals"]
        self.assertEqual(totals["assetCount"], 5)
        self.assertEqual(totals["accruedCount"], 3)
        self.assertEqual(totals["noDepreciationCount"], 2)
        self.assertEqual(totals["blockedCount"], 0)
        self.assertEqual(totals["totalPeriodDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        self.assertEqual(totals["coveredDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        self.assertEqual(totals["uncoveredAssetIds"], [])

        # Two fully depreciated assets stay at zero; the three live assets keep
        # the workbook's terms and amounts.
        for asset_id in ("000010", "000017"):
            item = self.detail(result, asset_id)
            self.assertEqual(item["periodDepreciation"], "0.00")
            self.assertEqual(item["status"], "no-depreciation")
            self.assertEqual(item["openingBasis"], "book_confirmed")
            self.assertEqual(item["baselinePeriod"], "2026-10")
            self.assertEqual(item["closingMonthsDepreciated"], item["usefulLifeMonths"])
            self.assertEqual(_money(item["closingCumulative"]), _money(item["depreciableBase"]))

        item = self.detail(result, "000018")
        self.assertEqual(item["periodDepreciation"], "116.39")
        self.assertEqual(item["openingCumulative"], "3840.87")
        self.assertEqual(item["closingCumulative"], "3957.26")
        self.assertEqual(item["depreciableBase"], "4190.09")

        item = self.detail(result, "000019")
        self.assertEqual(item["periodDepreciation"], "115.83")
        self.assertEqual(item["openingCumulative"], "3359.07")
        self.assertEqual(item["closingCumulative"], "3474.90")

        # 000020: the confirmed book opening (16389.13) is kept verbatim, never
        # replaced by the theoretical 16389.06, and the 0.07 disclosure is made
        # without folding it into this month.
        item = self.detail(result, "000020")
        self.assertEqual(item["openingCumulative"], "16389.13")
        self.assertEqual(item["theoreticalOpeningCumulative"], "16389.06")
        self.assertEqual(item["priorScheduleDelta"], "0.07")
        self.assertEqual(item["depreciableBase"], "20345.13")
        self.assertEqual(item["residualValue"], "1070.80")
        self.assertEqual(item["monthlyDepreciation"], "565.14")
        self.assertEqual(item["periodDepreciation"], "565.14")
        self.assertEqual(item["closingCumulative"], "16954.27")
        self.assertEqual(item["netBookValue"], "4461.66")
        self.assertEqual(item["openingMonthsDepreciated"], 29)
        self.assertEqual(item["closingMonthsDepreciated"], 30)
        self.assertEqual(item["openingBasis"], "book_confirmed")
        self.assertTrue(any(w["code"] == "EFS_ASSET_PRIOR_SCHEDULE_DIFF" for w in item["diagnostics"]))

        # The original workbook's current depreciation is compared, not used as
        # an input: 797.37 vs 797.36 with 000020's 0.01 current-period gap.
        comparison = result["externalComparison"]
        self.assertIs(comparison["provided"], True)
        self.assertEqual(comparison["totalComputed"], BASELINE_TOTAL_DEPRECIATION)
        self.assertEqual(comparison["totalExternal"], BASELINE_ORIGINAL_TOTAL)
        self.assertEqual(comparison["difference"], "-0.01")
        by_asset = {entry["assetId"]: entry for entry in comparison["items"]}
        self.assertEqual(by_asset["000020"]["externalCurrentDepreciation"], "565.15")
        self.assertEqual(by_asset["000020"]["computedPeriodDepreciation"], "565.14")
        self.assertEqual(by_asset["000020"]["difference"], "-0.01")
        self.assertEqual(by_asset["000018"]["difference"], "0.00")

        # One balanced candidate voucher on the workbook's own account pair.
        self.assertEqual(len(result["candidateVouchers"]), 1)
        voucher = result["candidateVouchers"][0]
        self.assertEqual(voucher["schemaVersion"], "efs/voucher/v1")
        self.assertEqual(voucher["status"], "candidate")
        self.assertEqual(voucher["periodId"], TARGET_PERIOD)
        self.assertIn("固定资产折旧", voucher["summary"])
        self.assertNotIn("虚构", voucher["summary"])
        self.assertEqual(
            self.voucher_entries(voucher),
            {
                ("debit", EXPENSE_ACCOUNT): BASELINE_TOTAL_DEPRECIATION,
                ("credit", ACCUMULATED_ACCOUNT): BASELINE_TOTAL_DEPRECIATION,
            },
        )
        self.assertEqual(
            sorted(entry["assetId"] for entry in result["voucherTrace"]),
            ["000018", "000019", "000020"],
        )

        # Outputs and remembered basis.
        outputs = sorted(os.listdir(self.import_out))
        self.assertEqual(
            outputs,
            sorted(
                [
                    "depreciation-batch-result.json",
                    "summary.md",
                    "details.csv",
                    "voucher.json",
                ]
            ),
        )
        self.assertEqual(_read_json(os.path.join(self.import_out, "voucher.json")), voucher)
        basis = _read_json(self.basis_path(self.import_state))
        self.assertEqual(basis["companyId"], COMPANY)
        self.assertEqual(basis["ledgerId"], LEDGER)
        self.assertEqual(basis["currency"], CURRENCY)
        self.assertEqual(len(basis["assets"]), 5)
        for record in basis["assets"]:
            self.assertEqual(len(record["revisions"]), 1)
        remembered = {record["assetId"]: record["revisions"][0] for record in basis["assets"]}
        self.assertEqual(remembered["000020"]["baselinePeriod"], "2026-10")
        self.assertEqual(remembered["000020"]["baselineCumulativeDepreciation"], "16389.13")
        self.assertEqual(remembered["000020"]["baselineMonthsDepreciated"], 29)
        self.assertEqual(remembered["000010"]["baselineMonthsDepreciated"], 60)
        self.assertEqual(remembered["000018"]["baselineMonthsDepreciated"], 33)
        for record in basis["assets"]:
            for revision in record["revisions"]:
                self.assertEqual(revision["effectivePeriod"], TARGET_PERIOD)

        with io.open(os.path.join(self.import_out, "summary.md"), encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn(BASELINE_TOTAL_DEPRECIATION, summary)
        self.assertIn("未入账", summary)
        self.assertIn("000020", summary)
        self.assert_no_posted_claim(self.import_out)
        self.assert_no_posted_claim(self.import_state)

    # -- S2 ---------------------------------------------------------------

    def test_03_s2_next_month_in_a_new_session(self):
        result = self.first_import_result()
        state = self.fresh_state()
        before_basis = _read_json(self.basis_path(state))
        out, december = self.compute(state, "2026-12", "out-2026-12")

        self.assertEqual(december["ledgerId"], LEDGER)
        self.assertEqual(december["status"], "computed")
        self.assertEqual(december["voucherStatus"], "candidate")
        self.assertEqual(december["totals"]["assetCount"], 5)
        self.assertEqual(december["totals"]["totalPeriodDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        self.assertEqual(len(december["candidateVouchers"]), 1)
        self.assertEqual(
            self.voucher_entries(december["candidateVouchers"][0]),
            {
                ("debit", EXPENSE_ACCOUNT): BASELINE_TOTAL_DEPRECIATION,
                ("credit", ACCUMULATED_ACCOUNT): BASELINE_TOTAL_DEPRECIATION,
            },
        )

        # A new session re-reads the remembered basis: every opening is now a
        # rule projection, and 000020's opening equals the November closing.
        for item in december["details"]:
            self.assertEqual(item["openingBasis"], "projected")
            self.assertEqual(item["baselinePeriod"], "2026-10")
        item = self.detail(december, "000020")
        self.assertEqual(item["openingCumulative"], "16954.27")
        self.assertEqual(item["periodDepreciation"], "565.14")
        self.assertEqual(item["closingCumulative"], "17519.41")
        # The 0.07 historical schedule difference travels with the confirmed
        # opening; it is disclosed, never folded into the current month.
        self.assertEqual(item["priorScheduleDelta"], "0.07")
        codes = {warning["code"] for warning in december["warnings"]}
        self.assertIn("EFS_ASSET_OPENING_PROJECTED", codes)

        # The projected state is disclosed as an estimate, not a posted balance.
        with io.open(os.path.join(out, "summary.md"), encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn("projected", summary)
        self.assertIn("不是外部财务系统最新过账余额", summary)
        self.assertIn("未入账", summary)

        # The new month is remembered as a run without touching the basis.
        self.assertEqual(_read_json(self.basis_path(state)), before_basis)
        stored = _read_json(self.run_path(state, "2026-12"))
        self.assertEqual(stored["totals"], december["totals"])
        self.assertIs(stored["posted"], False)
        self.assert_no_posted_claim(out)

        # The remembered November run still matches the first import totals.
        stored_november = _read_json(self.run_path(state, "2026-11"))
        self.assertEqual(stored_november["totals"], result["totals"])
        self.assertEqual(stored_november["voucherStatus"], "candidate")
        self.assertIs(stored_november["posted"], False)

    # -- S3 ---------------------------------------------------------------

    def test_04_s3_add_new_asset_and_block_conflicting_ids(self):
        state = self.fresh_state()
        add_input = _write_json(
            os.path.join(self.work, "add.json"),
            _document(
                [
                    {
                        "assetId": "000030",
                        "assetName": "新增办公电脑",
                        "originalCost": "12000.00",
                        "usefulLifeMonths": 36,
                        "inServicePeriod": "2026-12",
                        "residualRate": "5",
                        "expenseAccountCode": EXPENSE_ACCOUNT,
                        "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT,
                        "monthsDepreciated": 0,
                        "monthsBasis": "CLOSING",
                        "monthsPeriod": "2026-12",
                        "baselineCumulativeDepreciation": "0.00",
                        "baselineSource": "initial_zero",
                    }
                ],
                period="2026-12",
                effective_period="2026-12",
                accounts=False,
            ),
        )
        added = _invoke(
            ["basis", "--action", "add", "--state", state, "--input", add_input],
            self.work,
        )
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn("assets=6", added.stdout)
        self.assertIn("written", added.stdout)

        # Replaying the same facts is idempotent, not a second registration.
        replay = _invoke(
            ["basis", "--action", "add", "--state", state, "--input", add_input],
            self.work,
        )
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertIn("unchanged (idempotent)", replay.stdout)

        basis = _read_json(self.basis_path(state))
        self.assertEqual(len(basis["assets"]), 6)
        by_id = {record["assetId"]: record for record in basis["assets"]}
        self.assertEqual(by_id["000030"]["revisions"][0]["effectivePeriod"], "2026-12")
        self.assertEqual(by_id["000030"]["revisions"][0]["baselineSource"], "initial_zero")
        self.assertEqual(by_id["000030"]["revisions"][0]["residualValue"], "600.00")
        # The five remembered rows keep their single confirmed revision.
        for asset_id in ("000010", "000017", "000018", "000019", "000020"):
            self.assertEqual(len(by_id[asset_id]["revisions"]), 1)

        conflict_input = _write_json(
            os.path.join(self.work, "add-conflict.json"),
            _document(
                [
                    {
                        "assetId": "000030",
                        "assetName": "新增办公电脑",
                        "originalCost": "9999.00",
                        "usefulLifeMonths": 36,
                        "inServicePeriod": "2026-12",
                        "residualRate": "5",
                        "expenseAccountCode": EXPENSE_ACCOUNT,
                        "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT,
                        "monthsDepreciated": 0,
                        "monthsBasis": "CLOSING",
                        "monthsPeriod": "2026-12",
                        "baselineCumulativeDepreciation": "0.00",
                        "baselineSource": "initial_zero",
                    }
                ],
                period="2026-12",
                effective_period="2026-12",
                accounts=False,
            ),
        )
        conflict = _invoke(
            ["basis", "--action", "add", "--state", state, "--input", conflict_input],
            self.work,
        )
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("EFS_BATCH_CONFLICT", conflict.stderr)
        self.assertIn("originalCost", conflict.stderr)
        self.assertIn("decision=rejected", conflict.stdout)

        # The refused write did not change what was remembered.
        self.assertEqual(_read_json(self.basis_path(state)), basis)
        self.assertEqual(len(_read_json(self.basis_path(state))["assets"]), 6)

    # -- S4 ---------------------------------------------------------------

    def test_05_s4_start_month_inclusion_and_final_month_tail(self):
        state = self.fresh_state()
        add_input = _write_json(
            os.path.join(self.work, "add.json"),
            _document(
                [
                    {
                        "assetId": "000030",
                        "assetName": "新增办公电脑",
                        "originalCost": "12000.00",
                        "usefulLifeMonths": 36,
                        "inServicePeriod": "2026-12",
                        "residualRate": "5",
                        "expenseAccountCode": EXPENSE_ACCOUNT,
                        "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT,
                        "monthsDepreciated": 0,
                        "monthsBasis": "CLOSING",
                        "monthsPeriod": "2026-12",
                        "baselineCumulativeDepreciation": "0.00",
                        "baselineSource": "initial_zero",
                    }
                ],
                period="2026-12",
                effective_period="2026-12",
                accounts=False,
            ),
        )
        self.assertEqual(
            _invoke(
                ["basis", "--action", "add", "--state", state, "--input", add_input],
                self.work,
            ).returncode,
            0,
        )

        # Purchase month: remembered but not yet depreciating, and no amount is
        # pulled forward from the next month.
        december_out, december = self.compute(state, "2026-12", "out-2026-12")
        purchased = self.detail(december, "000030")
        self.assertEqual(purchased["status"], "no-depreciation")
        self.assertEqual(purchased["periodDepreciation"], "0.00")
        self.assertEqual(purchased["startMonth"], "2027-01")
        self.assertEqual(purchased["baselinePeriod"], "2026-11")
        self.assertEqual(december["totals"]["assetCount"], 6)
        self.assertEqual(december["totals"]["totalPeriodDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        december_voucher_total = self.voucher_entries(december["candidateVouchers"][0])[("debit", EXPENSE_ACCOUNT)]
        self.assertEqual(december_voucher_total, BASELINE_TOTAL_DEPRECIATION)

        # Next month it enters the detail, the total and the voucher.
        january_out, january = self.compute(state, "2027-01", "out-2027-01")
        started = self.detail(january, "000030")
        self.assertEqual(started["status"], "accrued")
        self.assertEqual(started["periodDepreciation"], "316.67")
        self.assertEqual(started["monthlyDepreciation"], "316.67")
        self.assertEqual(started["openingBasis"], "projected")
        self.assertEqual(january["totals"]["totalPeriodDepreciation"], "1114.08")
        self.assertEqual(
            self.voucher_entries(january["candidateVouchers"][0]),
            {("debit", EXPENSE_ACCOUNT): "1114.08", ("credit", ACCUMULATED_ACCOUNT): "1114.08"},
        )
        self.assertEqual(
            [entry["assetId"] for entry in january["voucherTrace"]],
            ["000018", "000019", "000020", "000030"],
        )

        # The historical final period of 000018 tops up the remaining 0.05 so
        # the closing cumulative lands exactly on the depreciable base.
        final = self.detail(january, "000018")
        self.assertTrue(final["isFinalMonth"])
        self.assertEqual(final["remainingMonths"], 0)
        self.assertEqual(final["periodDepreciation"], "116.44")
        self.assertEqual(final["tailTopUp"], "0.05")
        self.assertEqual(_money(final["closingCumulative"]), _money(final["depreciableBase"]))
        self.assertEqual(final["closingCumulative"], "4190.09")
        self.assert_no_posted_claim(december_out)
        self.assert_no_posted_claim(january_out)

    # -- S5 ---------------------------------------------------------------

    def test_06_s5_recomputing_a_month_never_accumulates(self):
        state = self.fresh_state()
        basis_before = _bytes(self.basis_path(state))

        first_out, first = self.compute(state, "2026-12", "out-first")
        first_bytes = _bytes(os.path.join(first_out, "depreciation-batch-result.json"))
        run_after_first = _read_json(self.run_path(state, "2026-12"))

        second_out, second = self.compute(state, "2026-12", "out-second")
        second_bytes = _bytes(os.path.join(second_out, "depreciation-batch-result.json"))
        run_after_second = _read_json(self.run_path(state, "2026-12"))

        self.assertEqual(first_bytes, second_bytes)
        self.assertEqual(first, second)
        self.assertEqual(run_after_first, run_after_second)
        self.assertEqual(_bytes(self.basis_path(state)), basis_before)
        self.assertEqual(second["totals"]["totalPeriodDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        self.assertEqual(self.detail(second, "000020")["openingCumulative"], "16954.27")

        # Recomputing November from the same remembered state also reproduces
        # the first import byte for byte.
        november_out, november = self.compute(state, "2026-11", "out-november")
        repeated_out, repeated = self.compute(state, "2026-11", "out-november-again")
        self.assertEqual(
            _bytes(os.path.join(november_out, "depreciation-batch-result.json")),
            _bytes(os.path.join(repeated_out, "depreciation-batch-result.json")),
        )
        self.assertEqual(november, repeated)
        self.assertEqual(november["totals"], self.first_import_result()["totals"])
        # The one-off import was handed the workbook's current-month column for
        # review; the remembered replay has no external figure and must land on
        # exactly the same computed amounts.
        imported = self.first_import_result()
        self.assertEqual(november["totals"], imported["totals"])
        for item in november["details"]:
            reference = self.detail(imported, item["assetId"])
            for key in (
                "openingCumulative",
                "monthlyDepreciation",
                "periodDepreciation",
                "closingCumulative",
                "netBookValue",
                "openingBasis",
                "baselinePeriod",
                "priorScheduleDelta",
            ):
                self.assertEqual(item[key], reference[key], "%s changed for %s" % (key, item["assetId"]))
        self.assertIs(november["externalComparison"]["provided"], False)
        self.assertEqual(_bytes(self.basis_path(state)), basis_before)

    # -- S6 ---------------------------------------------------------------

    def test_07_s6_amounts_balance_and_nothing_is_posted(self):
        state = self.fresh_state()
        out, december = self.compute(state, "2026-12", "out-2026-12")

        detail_sum = sum(
            (_money(item["periodDepreciation"]) for item in december["details"]),
            decimal.Decimal(0),
        )
        self.assertEqual(detail_sum, _money(december["totals"]["totalPeriodDepreciation"]))
        self.assertEqual(
            detail_sum,
            sum((_money(item["periodDepreciation"]) for item in december["details"] if item["status"] == "accrued"), decimal.Decimal(0)),
        )

        voucher = december["candidateVouchers"][0]
        debit = sum((_money(entry["amount"]) for entry in voucher["entries"] if entry["side"] == "debit"), decimal.Decimal(0))
        credit = sum((_money(entry["amount"]) for entry in voucher["entries"] if entry["side"] == "credit"), decimal.Decimal(0))
        self.assertEqual(debit, credit)
        self.assertEqual(debit, detail_sum)
        self.assertEqual(_money(voucher["entries"][0]["amount"]), detail_sum)

        # Trace and groups re-add to the same amount.
        trace_total = sum((_money(item["amount"]) for item in december["voucherTrace"]), decimal.Decimal(0))
        self.assertEqual(trace_total, detail_sum)
        self.assertEqual(len(december["voucherGroups"]), 1)
        self.assertEqual(december["voucherGroups"][0]["amount"], BASELINE_TOTAL_DEPRECIATION)

        # The stored run repeats the same status and stays a candidate.
        stored = _read_json(self.run_path(state, "2026-12"))
        self.assertEqual(stored["totals"], december["totals"])
        self.assertEqual(stored["voucherStatus"], "candidate")
        self.assertIs(stored["posted"], False)
        self.assertEqual(stored["candidateVouchers"], december["candidateVouchers"])

        # S1, S2 and S4 outputs and stored runs never claim a posting.
        for directory in (self.import_out, out, self.import_state, state):
            self.assert_no_posted_claim(directory)
        with io.open(os.path.join(out, "summary.md"), encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn("未入账", summary)
        self.assertIn("正式过账由外部财务系统完成", summary)

    # -- S7 ---------------------------------------------------------------

    def test_08_s7_ledgers_are_strictly_isolated(self):
        state = self.fresh_state()
        ledger_one_basis = _bytes(self.basis_path(state))
        ledger_one_run = _bytes(self.run_path(state, "2026-11"))

        # Same enterprise, second ledger, same asset code 000018 but different
        # cost and term.
        second_ledger = _write_json(
            os.path.join(self.work, "ledger-002.json"),
            _document(
                [
                    {
                        "assetId": "000018",
                        "assetName": "隔离样例设备",
                        "originalCost": "1200.00",
                        "usefulLifeMonths": 24,
                        "inServicePeriod": "2026-10",
                        "residualValue": "0.00",
                        "expenseAccountCode": EXPENSE_ACCOUNT,
                        "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT,
                        "monthsDepreciated": 1,
                        "monthsBasis": "CLOSING",
                        "monthsPeriod": "2026-11",
                        "baselineCumulativeDepreciation": "0.00",
                        "baselineSource": "initial_zero",
                    }
                ],
                ledger="ledger-002",
            ),
        )
        init_second = _invoke(
            ["basis", "--action", "init", "--state", state, "--input", second_ledger],
            self.work,
        )
        self.assertEqual(init_second.returncode, 0, init_second.stderr)
        self.assertIn("ledger=ledger-002 assets=1", init_second.stdout)

        second_out, second = self.compute(
            state, "2026-11", "out-ledger-002", ledger="ledger-002"
        )
        self.assertEqual(second["ledgerId"], "ledger-002")
        self.assertEqual(second["totals"]["assetCount"], 1)
        self.assertEqual(second["totals"]["totalPeriodDepreciation"], "50.00")
        self.assertEqual(self.detail(second, "000018")["originalCost"], "1200.00")
        self.assertEqual(self.detail(second, "000018")["periodDepreciation"], "50.00")

        # Different enterprise, same ledger id and same asset code, different
        # cost: a third totally separate directory.
        third = _write_json(
            os.path.join(self.work, "company-002.json"),
            _document(
                [
                    {
                        "assetId": "000018",
                        "assetName": "跨企业同名设备",
                        "originalCost": "600.00",
                        "usefulLifeMonths": 12,
                        "inServicePeriod": "2026-10",
                        "residualValue": "0.00",
                        "expenseAccountCode": EXPENSE_ACCOUNT,
                        "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT,
                        "monthsDepreciated": 1,
                        "monthsBasis": "CLOSING",
                        "monthsPeriod": "2026-11",
                        "baselineCumulativeDepreciation": "0.00",
                        "baselineSource": "initial_zero",
                    }
                ],
                company="demo-02",
                ledger="ledger-001",
            ),
        )
        self.assertEqual(
            _invoke(
                ["basis", "--action", "init", "--state", state, "--input", third],
                self.work,
            ).returncode,
            0,
        )
        third_out, third_result = self.compute(
            state, "2026-11", "out-demo-02", company="demo-02"
        )
        self.assertEqual(third_result["companyId"], "demo-02")
        self.assertEqual(third_result["totals"]["totalPeriodDepreciation"], "50.00")
        self.assertEqual(self.detail(third_result, "000018")["originalCost"], "600.00")

        # Three independent stores, and the untouched baseline store is intact.
        for company, ledger in (("demo-01", "ledger-001"), ("demo-01", "ledger-002"), ("demo-02", "ledger-001")):
            self.assertTrue(os.path.isfile(self.basis_path(state, company, ledger)))
            self.assertTrue(os.path.isfile(self.run_path(state, "2026-11", company, ledger)))
        self.assertEqual(_bytes(self.basis_path(state)), ledger_one_basis)
        self.assertEqual(_bytes(self.run_path(state, "2026-11")), ledger_one_run)
        self.assertEqual(len(_read_json(self.basis_path(state))["assets"]), 5)
        self.assertEqual(len(_read_json(self.basis_path(state, "demo-01", "ledger-002"))["assets"]), 1)
        self.assertEqual(len(_read_json(self.basis_path(state, "demo-02", "ledger-001"))["assets"]), 1)
        self.assert_no_posted_claim(second_out)
        self.assert_no_posted_claim(third_out)

    # -- S8 ---------------------------------------------------------------

    def test_09_s8a_partial_failure_blocks_vouchers(self):
        state = self.fresh_state()
        ledger_one_basis = _bytes(self.basis_path(state))
        document = _document(
            [
                _asset_from_row(self.rows[2]),
                {
                    "assetId": "000099",
                    "assetName": "超提测试资产",
                    "originalCost": "1000.00",
                    "usefulLifeMonths": 12,
                    "inServicePeriod": "2024-01",
                    "residualValue": "0.00",
                    "expenseAccountCode": EXPENSE_ACCOUNT,
                    "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT,
                    "monthsDepreciated": 12,
                    "monthsBasis": "CLOSING",
                    "monthsPeriod": TARGET_PERIOD,
                    "baselineCumulativeDepreciation": "1200.00",
                    "baselineSource": "book_confirmed",
                },
            ],
            ledger="ledger-003",
        )
        init_path = _write_json(os.path.join(self.work, "blocked.json"), document)
        self.assertEqual(
            _invoke(["basis", "--action", "init", "--state", state, "--input", init_path], self.work).returncode,
            0,
        )

        out, result = self.compute(state, TARGET_PERIOD, "out-blocked", ledger="ledger-003")
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["voucherStatus"], "blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(result["voucherTrace"], [])
        self.assertEqual(result["voucherGroups"], [])
        self.assertEqual(result["blockedAssets"][0]["assetId"], "000099")
        self.assertEqual(result["blockedAssets"][0]["error"]["code"], "EFS_ASSET_STATE_INVALID")
        self.assertEqual(result["totals"]["assetCount"], 1)
        self.assertEqual(result["totals"]["blockedCount"], 1)
        self.assertEqual(result["totals"]["coveredDepreciation"], "116.39")
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "116.39")
        self.assertEqual(result["totals"]["uncoveredAssetIds"], ["000099"])
        self.assertEqual(len(result["details"]), 1)
        self.assertEqual(self.detail(result, "000018")["periodDepreciation"], "116.39")

        # No voucher file is produced, and no partial voucher is smuggled in.
        self.assertFalse(os.path.exists(os.path.join(out, "voucher.json")))
        self.assertEqual(_read_json(os.path.join(out, "depreciation-batch-result.json"))["candidateVouchers"], [])
        with io.open(os.path.join(out, "summary.md"), encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn("partial_blocked", summary)
        self.assertIn("000099", summary)
        self.assert_no_posted_claim(out)
        self.assertEqual(_bytes(self.basis_path(state)), ledger_one_basis)

    def test_10_s8b_missing_accounts_compute_then_complete(self):
        state = self.fresh_state()
        document = _document(
            [
                _asset_from_row(self.rows[2], expenseAccountCode=None, accumulatedDepreciationCode=None),
                _asset_from_row(self.rows[3], expenseAccountCode=None, accumulatedDepreciationCode=None),
            ],
            ledger="ledger-004",
            accounts=False,
        )
        init_path = _write_json(os.path.join(self.work, "no-accounts.json"), document)
        self.assertEqual(
            _invoke(["basis", "--action", "init", "--state", state, "--input", init_path], self.work).returncode,
            0,
        )

        first_out, incomplete = self.compute(state, TARGET_PERIOD, "out-no-accounts", ledger="ledger-004")
        self.assertEqual(incomplete["status"], "computed")
        self.assertEqual(incomplete["voucherStatus"], "accounts_incomplete")
        self.assertEqual(incomplete["candidateVouchers"], [])
        self.assertFalse(os.path.exists(os.path.join(first_out, "voucher.json")))
        self.assertEqual(
            [entry["assetId"] for entry in incomplete["missingAccounts"]],
            ["000018", "000019"],
        )
        for entry in incomplete["missingAccounts"]:
            self.assertEqual(
                entry["missing"],
                ["expenseAccountCode", "accumulatedDepreciationCode"],
            )
        # Depreciation itself is complete and matches the account-complete run.
        self.assertEqual(incomplete["totals"]["totalPeriodDepreciation"], "232.22")
        self.assertEqual(self.detail(incomplete, "000018")["periodDepreciation"], "116.39")
        self.assertEqual(self.detail(incomplete, "000019")["periodDepreciation"], "115.83")
        self.assertEqual(self.detail(incomplete, "000018")["openingCumulative"], "3840.87")

        # Fill only the two account codes, in place in the same effective
        # month, keeping the confirmed opening basis untouched.
        fix = _write_json(
            os.path.join(self.work, "accounts.json"),
            _document(
                [
                    {"assetId": "000018", "expenseAccountCode": EXPENSE_ACCOUNT, "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT},
                    {"assetId": "000019", "expenseAccountCode": EXPENSE_ACCOUNT, "accumulatedDepreciationCode": ACCUMULATED_ACCOUNT},
                ],
                ledger="ledger-004",
                effective_period=TARGET_PERIOD,
                accounts=False,
            ),
        )
        updated = _invoke(
            ["basis", "--action", "update", "--state", state, "--input", fix],
            self.work,
        )
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn("assets=2", updated.stdout)

        second_out, complete = self.compute(state, TARGET_PERIOD, "out-accounts", ledger="ledger-004")
        self.assertEqual(complete["status"], "computed")
        self.assertEqual(complete["voucherStatus"], "candidate")
        self.assertEqual(complete["missingAccounts"], [])
        self.assertEqual(len(complete["candidateVouchers"]), 1)
        self.assertEqual(complete["totals"], incomplete["totals"])
        self.assertEqual(
            self.voucher_entries(complete["candidateVouchers"][0]),
            {("debit", EXPENSE_ACCOUNT): "232.22", ("credit", ACCUMULATED_ACCOUNT): "232.22"},
        )
        for asset_id in ("000018", "000019"):
            before = self.detail(incomplete, asset_id)
            after = self.detail(complete, asset_id)
            for key in (
                "openingCumulative",
                "openingBasis",
                "baselinePeriod",
                "monthlyDepreciation",
                "periodDepreciation",
                "closingCumulative",
                "netBookValue",
            ):
                self.assertEqual(before[key], after[key], "%s changed for %s" % (key, asset_id))
        self.assertTrue(os.path.isfile(os.path.join(second_out, "voucher.json")))
        self.assert_no_posted_claim(second_out)

    # -- Acceptance term: effective-period change keeps history -------------

    def test_11_effective_period_change_protects_history_and_marks_basis(self):
        state = self.fresh_state()
        november_dir, november_before = self.compute(state, "2026-11", "out-nov-before")
        november_bytes = _bytes(os.path.join(november_dir, "depreciation-batch-result.json"))
        november_run = _bytes(self.run_path(state, "2026-11"))

        # Re-confirmed external book balance at 2026-11 month end, effective
        # from 2026-12.
        update = _write_json(
            os.path.join(self.work, "new-baseline.json"),
            _document(
                [
                    {
                        "assetId": "000020",
                        "monthsDepreciated": 30,
                        "monthsBasis": "CLOSING",
                        "monthsPeriod": "2026-11",
                        "baselinePeriod": "2026-11",
                        "baselineCumulativeDepreciation": "16954.27",
                        "baselineSource": "book_confirmed",
                    }
                ],
                effective_period="2026-12",
            ),
        )
        updated = _invoke(
            ["basis", "--action", "update", "--state", state, "--input", update],
            self.work,
        )
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn("written", updated.stdout)

        # Both versions are kept; the confirmed one is not overwritten.
        basis = _read_json(self.basis_path(state))
        by_id = {record["assetId"]: record for record in basis["assets"]}
        revisions = by_id["000020"]["revisions"]
        self.assertEqual(len(revisions), 2)
        self.assertEqual(
            [(r["effectivePeriod"], r["baselinePeriod"], r["baselineCumulativeDepreciation"], r["baselineMonthsDepreciated"]) for r in revisions],
            [
                ("2026-11", "2026-10", "16389.13", 29),
                ("2026-12", "2026-11", "16954.27", 30),
            ],
        )
        for asset_id in ("000010", "000017", "000018", "000019"):
            self.assertEqual(len(by_id[asset_id]["revisions"]), 1)
        self.assertEqual(by_id["000018"]["revisions"][0]["baselineCumulativeDepreciation"], "3840.87")

        # History before the effective period is byte-identical.
        nov_after_dir, november_after = self.compute(state, "2026-11", "out-nov-after")
        self.assertEqual(
            _bytes(os.path.join(nov_after_dir, "depreciation-batch-result.json")),
            november_bytes,
        )
        self.assertEqual(november_after["totals"], november_before["totals"])
        self.assertEqual(_bytes(self.run_path(state, "2026-11")), november_run)
        self.assertEqual(self.detail(november_after, "000020")["openingCumulative"], "16389.13")

        # From the effective month the confirmed book opening is used directly.
        december_dir, december = self.compute(state, "2026-12", "out-2026-12")
        item = self.detail(december, "000020")
        self.assertEqual(item["openingBasis"], "book_confirmed")
        self.assertEqual(item["baselinePeriod"], "2026-11")
        self.assertEqual(item["openingCumulative"], "16954.27")
        self.assertEqual(item["periodDepreciation"], "565.14")
        self.assertEqual(item["effectivePeriod"], "2026-12")
        self.assertEqual(item["priorScheduleDelta"], "0.07")
        others = [detail for detail in december["details"] if detail["assetId"] != "000020"]
        for detail in others:
            self.assertEqual(detail["openingBasis"], "projected")
        self.assertEqual(december["totals"]["totalPeriodDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        self.assert_not_projected_warning(december, "000020")

        # The month after that is a projection again.
        january_dir, january = self.compute(state, "2027-01", "out-2027-01")
        item = self.detail(january, "000020")
        self.assertEqual(item["openingBasis"], "projected")
        self.assertEqual(item["openingCumulative"], "17519.41")
        self.assertEqual(item["periodDepreciation"], "565.14")
        self.assertEqual(item["baselinePeriod"], "2026-11")
        self.assertEqual(january["totals"]["totalPeriodDepreciation"], "797.41")
        self.assertIn(
            "000020",
            next(
                warning["message"]
                for warning in january["warnings"]
                if warning["code"] == "EFS_ASSET_OPENING_PROJECTED"
            ),
        )
        self.assert_no_posted_claim(november_dir)
        self.assert_no_posted_claim(december_dir)
        self.assert_no_posted_claim(january_dir)

    def assert_not_projected_warning(self, result, asset_id):
        for warning in result["warnings"]:
            if warning["code"] == "EFS_ASSET_OPENING_PROJECTED":
                self.assertNotIn(asset_id, warning["message"])

    # -- Acceptance term: replacement installation keeps the same state -----

    @classmethod
    def build_package(cls):
        if cls._package is None:
            output = os.path.join(cls.root, "package-root")
            process = _invoke(
                [
                    "build",
                    "--dev",
                    "--output",
                    output,
                    "--version",
                    PACKAGE_VERSION,
                ],
                cls.root,
                entry=BUILD_TOOL,
            )
            cls._package = (output, process)
        return cls._package

    def test_12_replacement_install_reads_the_same_external_state(self):
        output, build = self.build_package()
        self.assertEqual(build.returncode, 0, build.stderr)
        package = os.path.join(output, PACKAGE_VERSION, "enterprise-month-end")
        installed_entry = os.path.join(package, "scripts", "enterprise_month_end.py")
        self.assertTrue(os.path.isfile(installed_entry))
        self.assertTrue(os.path.isdir(os.path.join(package, "scripts", "efs_core")))
        self.assertTrue(os.path.isfile(os.path.join(package, "manifest.json")))
        self.assertTrue(os.path.isfile(os.path.join(package, "SHA256SUMS")))
        manifest = _read_json(os.path.join(package, "manifest.json"))
        self.assertEqual(manifest["skillVersion"], PACKAGE_VERSION)
        # Business memory never travels inside the installation.
        names = {os.path.basename(path) for path in _text_files(package)}
        self.assertNotIn("basis.json", names)
        self.assertNotIn("2026-11.json", names)
        self.assertFalse(os.path.exists(os.path.join(package, "fixed-asset-depreciation")))

        # The previous installation remembered 2026-11 in an external state.
        state = self.fresh_state("replacement-state")
        basis_before = _bytes(self.basis_path(state))
        november_run = _bytes(self.run_path(state, "2026-11"))

        # The replacement computes the next month from that untouched state.
        installed_out, installed = self.compute(
            state, "2026-12", "out-installed", entry=installed_entry
        )
        self.assertEqual(installed["totals"]["totalPeriodDepreciation"], BASELINE_TOTAL_DEPRECIATION)
        self.assertEqual(installed["voucherStatus"], "candidate")
        self.assertEqual(self.detail(installed, "000020")["openingCumulative"], "16954.27")

        # Same facts as the source-tree installation: byte-identical output.
        source_out, source = self.compute(state, "2026-12", "out-source")
        self.assertEqual(source, installed)
        self.assertEqual(
            _bytes(os.path.join(source_out, "depreciation-batch-result.json")),
            _bytes(os.path.join(installed_out, "depreciation-batch-result.json")),
        )

        # Nothing the old installation remembered was lost or rewritten.
        self.assertEqual(_bytes(self.basis_path(state)), basis_before)
        self.assertEqual(_bytes(self.run_path(state, "2026-11")), november_run)
        self.assertTrue(os.path.isfile(self.run_path(state, "2026-12")))
        self.assertEqual(len(_read_json(self.basis_path(state))["assets"]), 5)

        # And the state stays usable for the following month.
        next_out, next_month = self.compute(
            state, "2027-01", "out-installed-next", entry=installed_entry
        )
        self.assertEqual(next_month["totals"]["totalPeriodDepreciation"], "797.41")
        self.assertEqual(self.detail(next_month, "000020")["openingBasis"], "projected")
        self.assert_no_posted_claim(installed_out)
        self.assert_no_posted_claim(next_out)


if __name__ == "__main__":
    unittest.main()
