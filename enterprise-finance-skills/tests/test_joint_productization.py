"""R09 joint productization acceptance across the five professional modules.

Every enterprise, ledger, account, amount and period here is **fictional**; no
real company data is used.  Each check drives the real installed entry in a
fresh ``python3 -I -B -S`` process from an unrelated working directory, so the
test exercises the same host-facing path a real session uses: one batch JSON,
one first call that remembers reusable facts and computes, ``--state`` reuse in
a new process, ``basis`` revisions with an explicit effective period, candidate
vouchers and the never-posted boundary.

The fourteen joint acceptance points are covered by the ``test_`` methods in
:class:`JointProductizationTest` and by the in-process rerun of the existing
fixed-asset S1-S8 acceptance suite.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
SKILL = os.path.dirname(SCRIPTS)
REFERENCES = os.path.join(SKILL, "references")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from efs_core import __version__ as EFS_CORE_VERSION  # noqa: E402
from efs_core.voucher import parse_voucher  # noqa: E402

COMPANY = "demo-r09-01"
ALT_COMPANY = "demo-r09-02"
LEDGER = "r09-ledger-001"
ALT_LEDGER = "r09-ledger-002"
CURRENCY = "CNY"
PERIOD = "2026-11"
NEXT_PERIOD = "2026-12"

#: module key -> script, product verb, result file and state directory name.
MODULES = {
    "depreciation": {
        "script": "enterprise_month_end.py",
        "verb": "depreciate",
        "result": "depreciation-batch-result.json",
        "state": "fixed-asset-depreciation",
        "detail_key": "assetId",
        "period_field": "periodDepreciation",
        "cumulative_field": "closingCumulative",
    },
    "amortization": {
        "script": "amortization_cli.py",
        "verb": "amortize",
        "result": "amortization-batch-result.json",
        "state": "generic-amortization",
        "detail_key": "objectId",
        "period_field": "periodAmortization",
        "cumulative_field": "closingCumulative",
    },
    "payroll": {
        "script": "payroll_accrual.py",
        "verb": "accrue",
        "result": "payroll-batch-result.json",
        "state": "payroll-accrual",
        "detail_key": "detailId",
        "period_field": "amount",
        "cumulative_field": None,
    },
    "periodic": {
        "script": "periodic_accrual.py",
        "verb": "accrue",
        "result": "periodic-batch-result.json",
        "state": "periodic-expense-accrual",
        "detail_key": "itemId",
        "period_field": "periodAccrual",
        "cumulative_field": "cumulativeAccrued",
    },
    "profit_close": {
        "script": "profit_close.py",
        "verb": "close",
        "result": "profit-close-batch-result.json",
        "state": "profit-close",
        "detail_key": "accountCode",
        "period_field": "closingAmount",
        "cumulative_field": None,
    },
}

DEPRECIATION_EXPENSE = "6602"
DEPRECIATION_ACCUMULATED = "1602"
AMORTIZATION_EXPENSE = "6602"
AMORTIZATION_ACCUMULATED_OPS = "1702"
AMORTIZATION_ACCUMULATED_ADMIN = "1703"
PAYROLL_WAGE = "2201"
PAYROLL_SOCIAL = "2202"
PAYROLL_FUND = "2203"
PERIODIC_EXPENSE = "6602"
PERIODIC_ACCRUAL = "2241"
PROFIT_ACCOUNT = "4103"


# ---------------------------------------------------------------------------
# process / file helpers
# ---------------------------------------------------------------------------


def _environment():
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    return environment


def _run(entry, arguments, cwd):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", entry] + list(arguments),
        cwd=cwd,
        env=_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _write(path, value):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False)
        handle.write("\n")


def _load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def _dec(value):
    return Decimal(str(value))


def _sum_decimals(values):
    total = Decimal("0")
    for value in values:
        total += _dec(value)
    return total


def _walk_keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            for nested in _walk_keys(item):
                yield nested
    elif isinstance(value, list):
        for item in value:
            for nested in _walk_keys(item):
                yield nested


def _has_posted_true(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "posted" and item is True:
                return True
            if _has_posted_true(item):
                return True
    elif isinstance(value, list):
        for item in value:
            if _has_posted_true(item):
                return True
    return False


def _detail_by(result, key, expected):
    for detail in result.get("details", []):
        if detail.get(key) == expected:
            return detail
    return None


def _voucher_side(voucher, side):
    return _sum_decimals(
        [entry["amount"] for entry in voucher["entries"] if entry["side"] == side]
    )


# ---------------------------------------------------------------------------
# fictional batch documents
# ---------------------------------------------------------------------------


def _depreciation_assets():
    # A-001..A-004 mirror the fictional workbook used by the accepted S1-S8
    # baseline: the 2026-11 period depreciates 658.89 in total.
    return [
        {
            "assetId": "A-001",
            "assetName": "虚构生产设备",
            "originalCost": "10000.00",
            "usefulLifeMonths": 36,
            "inServicePeriod": "2024-01",
            "monthsDepreciated": 34,
            "baselineCumulativeDepreciation": "8708.37",
            "baselineSource": "book_confirmed",
            "residualRate": "5",
            "expenseAccountCode": DEPRECIATION_EXPENSE,
            "accumulatedDepreciationCode": DEPRECIATION_ACCUMULATED,
        },
        {
            "assetId": "A-002",
            "assetName": "虚构办公家具",
            "originalCost": "6000.00",
            "usefulLifeMonths": 60,
            "inServicePeriod": "2026-09",
            "monthsDepreciated": 2,
            "baselineCumulativeDepreciation": "95.00",
            "baselineSource": "book_confirmed",
            "residualValue": "300.00",
            "expenseAccountCode": DEPRECIATION_EXPENSE,
            "accumulatedDepreciationCode": DEPRECIATION_ACCUMULATED,
        },
        {
            "assetId": "A-003",
            "assetName": "虚构运输车辆",
            "originalCost": "3600.00",
            "usefulLifeMonths": 12,
            "inServicePeriod": "2026-06",
            "monthsDepreciated": 5,
            "baselineCumulativeDepreciation": "1200.00",
            "baselineSource": "book_confirmed",
            "residualRate": "0",
            "expenseAccountCode": DEPRECIATION_EXPENSE,
            "accumulatedDepreciationCode": DEPRECIATION_ACCUMULATED,
        },
        {
            "assetId": "A-004",
            "assetName": "虚构已提足资产",
            "originalCost": "1200.00",
            "usefulLifeMonths": 12,
            "inServicePeriod": "2024-01",
            "monthsDepreciated": 12,
            "baselineCumulativeDepreciation": "1200.00",
            "baselineSource": "book_confirmed",
            "residualRate": "0",
            "expenseAccountCode": DEPRECIATION_EXPENSE,
            "accumulatedDepreciationCode": DEPRECIATION_ACCUMULATED,
        },
    ]


def depreciation_document(period=PERIOD, assets=None, effective=None):
    document = {
        "schemaVersion": "efs/asset-basis/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "accounts": [
            {"code": DEPRECIATION_ACCUMULATED, "name": "虚构累计折旧"},
            {"code": DEPRECIATION_EXPENSE, "name": "虚构管理费用-折旧"},
        ],
        "policy": {
            "scale": 2,
            "rounding": "HALF_UP",
            "depreciationMethod": "STRAIGHT_LINE",
            "startRule": "MONTH_AFTER_IN_SERVICE",
            "endRule": "DISPOSAL_MONTH",
        },
        "assets": list(assets if assets is not None else _depreciation_assets()),
    }
    if effective is not None:
        document["effectivePeriod"] = effective
    return document


def _amortization_items():
    # 2026-11: I-001 1000.00 + D-001 500.00 = 1500.00 (public doc example shape).
    return [
        {
            "objectId": "I-001",
            "objectName": "虚构软件著作权",
            "category": "INTANGIBLE_ASSET",
            "usage": "operations",
            "originalAmount": "36000.00",
            "residualValue": "0.00",
            "termMonths": 36,
            "inServicePeriod": "2026-01",
            "baselineCumulativeAmortization": "9000.00",
            "baselineSource": "book_confirmed",
        },
        {
            "objectId": "D-001",
            "objectName": "虚构装修费",
            "category": "LONG_TERM_DEFERRED_EXPENSE",
            "usage": "admin",
            "originalAmount": "12000.00",
            "residualValue": "0.00",
            "termMonths": 24,
            "inServicePeriod": "2026-06",
            "baselineCumulativeAmortization": "2000.00",
            "baselineSource": "book_confirmed",
        },
    ]


def amortization_document(period=PERIOD, items=None, effective=None):
    document = {
        "schemaVersion": "efs/amortization-basis/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "policy": {
            "scale": 2,
            "rounding": "HALF_UP",
            "amortizationMethod": "STRAIGHT_LINE",
            "startRule": "MONTH_AFTER_IN_SERVICE",
            "endRule": "MATURITY_MONTH",
            "usageAccounts": [
                {
                    "usage": "operations",
                    "expenseAccountCode": AMORTIZATION_EXPENSE,
                    "accumulatedAmortizationCode": AMORTIZATION_ACCUMULATED_OPS,
                },
                {
                    "usage": "admin",
                    "expenseAccountCode": AMORTIZATION_EXPENSE,
                    "accumulatedAmortizationCode": AMORTIZATION_ACCUMULATED_ADMIN,
                },
            ],
        },
        "accounts": [
            {"code": AMORTIZATION_ACCUMULATED_OPS, "name": "虚构累计摊销"},
            {"code": AMORTIZATION_ACCUMULATED_ADMIN, "name": "虚构长期待摊费用"},
            {"code": AMORTIZATION_EXPENSE, "name": "虚构管理费用"},
        ],
        "items": list(items if items is not None else _amortization_items()),
    }
    if effective is not None:
        document["effectivePeriod"] = effective
    return document


def _payroll_rows():
    return [
        {
            "departmentId": "dept-prod",
            "departmentName": "虚构生产部",
            "expenseNature": "PRODUCTION",
            "expenseAccountCode": "5101",
            "grossWages": "120000.00",
            "employerSocialInsurance": "19200.00",
            "employerHousingFund": "9600.00",
            "personalSocialInsurance": "12600.00",
            "personalHousingFund": "9600.00",
        },
        {
            "departmentId": "dept-admin",
            "departmentName": "虚构行政部",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "6602",
            "grossWages": "50000.00",
            "employerSocialInsurance": "8000.00",
            "employerHousingFund": "4000.00",
            "personalSocialInsurance": "5250.00",
            "personalHousingFund": "4000.00",
        },
        {
            "departmentId": "dept-sales",
            "departmentName": "虚构销售部",
            "expenseNature": "SELLING",
            "expenseAccountCode": "6601",
            "grossWages": "20000.00",
            "employerSocialInsurance": "3200.00",
            "employerHousingFund": "1600.00",
            "personalSocialInsurance": "2100.00",
            "personalHousingFund": "1600.00",
        },
    ]


def payroll_document(period=PERIOD, rows=None, reusable=True):
    document = {
        "schemaVersion": "efs/payroll-batch/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "allocations": list(rows if rows is not None else _payroll_rows()),
    }
    if reusable:
        document["policy"] = {"scale": 2, "rounding": "HALF_UP"}
        document["accounts"] = [
            {"code": PAYROLL_WAGE},
            {"code": PAYROLL_SOCIAL},
            {"code": PAYROLL_FUND},
            {"code": "5101"},
            {"code": "6601"},
            {"code": "6602"},
        ]
        document["accountMapping"] = {
            "wagePayableCode": PAYROLL_WAGE,
            "socialInsurancePayableCode": PAYROLL_SOCIAL,
            "housingFundPayableCode": PAYROLL_FUND,
        }
    return document


def _periodic_items():
    return [
        {
            "itemId": "rent-001",
            "itemName": "虚构办公租金",
            "expenseScope": "虚构办公场地月度租金",
            "nature": "ACCRUAL",
            "startPeriod": "2026-01",
            "endPeriod": "2026-12",
            "frequency": "MONTHLY",
            "amountPerOccurrence": "1200.00",
            "expenseAccountCode": PERIODIC_EXPENSE,
            "accrualAccountCode": PERIODIC_ACCRUAL,
            "reversalPolicy": "NONE",
        },
        {
            "itemId": "ins-001",
            "itemName": "虚构季度保险",
            "expenseScope": "虚构季度保险费",
            "nature": "ACCRUAL",
            "startPeriod": "2026-01",
            "endPeriod": "2026-12",
            "frequency": "QUARTERLY",
            "amountPerOccurrence": "900.00",
            "expenseAccountCode": PERIODIC_EXPENSE,
            "accrualAccountCode": PERIODIC_ACCRUAL,
            "reversalPolicy": "MANUAL_ONLY",
        },
    ]


def periodic_document(period=PERIOD, items=None, effective=None):
    document = {
        "schemaVersion": "efs/periodic-accrual-basis/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "policy": {"scale": 2, "rounding": "HALF_UP"},
        "accounts": [
            {"code": PERIODIC_EXPENSE, "name": "虚构管理费用"},
            {"code": PERIODIC_ACCRUAL, "name": "虚构其他应付款"},
        ],
        "items": list(items if items is not None else _periodic_items()),
    }
    if effective is not None:
        document["effectivePeriod"] = effective
    return document


def _profit_close_accounts():
    return [
        {"code": "1001", "name": "虚构库存现金", "category": "balanceSheet"},
        {"code": PROFIT_ACCOUNT, "name": "虚构本年利润", "category": "balanceSheet"},
        {
            "code": "6001",
            "name": "虚构主营业务收入",
            "category": "revenue",
            "abnormalDirection": "mirror",
        },
        {
            "code": "6401",
            "name": "虚构主营业务成本",
            "category": "expense",
            "abnormalDirection": "block",
        },
        {
            "code": "6602",
            "name": "虚构管理费用",
            "category": "expense",
            "abnormalDirection": "block",
        },
    ]


def _profit_close_balances(period=PERIOD):
    if period == NEXT_PERIOD:
        return [
            {"accountCode": "1001", "side": "debit", "amount": "4000.00"},
            {"accountCode": "6401", "side": "debit", "amount": "600.00"},
            {"accountCode": "6602", "side": "debit", "amount": "250.00"},
            {"accountCode": "6001", "side": "credit", "amount": "1400.00"},
            {"accountCode": PROFIT_ACCOUNT, "side": "credit", "amount": "3450.00"},
        ]
    return [
        {"accountCode": "1001", "side": "debit", "amount": "3000.00"},
        {"accountCode": "6401", "side": "debit", "amount": "500.00"},
        {"accountCode": "6602", "side": "debit", "amount": "200.00"},
        {"accountCode": "6001", "side": "credit", "amount": "1200.00"},
        {"accountCode": PROFIT_ACCOUNT, "side": "credit", "amount": "2500.00"},
    ]


def profit_close_document(period=PERIOD, balances=None, reusable=True):
    document = {
        "schemaVersion": "efs/profit-close-batch/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "balances": list(
            balances if balances is not None else _profit_close_balances(period)
        ),
    }
    if reusable:
        document["policy"] = {"scale": 2, "rounding": "HALF_UP"}
        document["profitAccountCode"] = PROFIT_ACCOUNT
        document["accounts"] = _profit_close_accounts()
    return document


_BUILDERS = {
    "depreciation": depreciation_document,
    "amortization": amortization_document,
    "payroll": payroll_document,
    "periodic": periodic_document,
    "profit_close": profit_close_document,
}


def _write_inputs(directory):
    os.makedirs(directory, exist_ok=True)
    paths = {}
    for key, builder in _BUILDERS.items():
        path = os.path.join(directory, key + ".json")
        _write(path, builder())
        paths[key] = path
    return paths


def _invoke(
    module_key,
    period,
    out,
    cwd,
    state=None,
    input_path=None,
    save=False,
    company=COMPANY,
    ledger=LEDGER,
):
    meta = MODULES[module_key]
    argv = [meta["verb"], "--period", period, "--out", out]
    if state:
        argv += ["--state", state]
    if input_path:
        argv += ["--input", input_path]
    if save:
        argv.append("--save-basis")
    if company is not None:
        argv += ["--company", company]
    if ledger is not None:
        argv += ["--ledger", ledger]
    return _run(os.path.join(SCRIPTS, meta["script"]), argv, cwd)


def _basis_path(state, module_key, company=COMPANY, ledger=LEDGER):
    meta = MODULES[module_key]
    return os.path.join(state, company, ledger, meta["state"], "basis.json")


# ---------------------------------------------------------------------------
# shared first-run fixture
# ---------------------------------------------------------------------------


class JointProductizationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="efs-r09-joint-")
        cls.state = os.path.join(cls.root, "state")
        cls.inputs_dir = os.path.join(cls.root, "inputs")
        cls.inputs = _write_inputs(cls.inputs_dir)
        cls.cwd_a = os.path.join(cls.root, "cwd-a")
        cls.cwd_b = os.path.join(cls.root, "cwd-b")
        os.makedirs(cls.cwd_a)
        os.makedirs(cls.cwd_b)
        cls.outs = {}
        cls.calls = []
        cls.results = {}
        for module_key in MODULES:
            out = os.path.join(cls.root, "outs", module_key)
            os.makedirs(out)
            cls.outs[module_key] = out
            completed = _invoke(
                module_key,
                PERIOD,
                out,
                cls.cwd_a,
                state=cls.state,
                input_path=cls.inputs[module_key],
                save=True,
            )
            cls.calls.append(completed)
            if completed.returncode != 0:
                raise AssertionError(
                    "%s first call failed: rc=%d stderr=%s"
                    % (module_key, completed.returncode, completed.stderr.strip())
                )
            cls.results[module_key] = _load(
                os.path.join(out, MODULES[module_key]["result"])
            )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def _new_root(self, prefix="efs-r09-test-"):
        root = tempfile.mkdtemp(prefix=prefix)
        self.addCleanup(shutil.rmtree, root, True)
        return root

    # -- point 1: one product philosophy ----------------------------------

    def test_01_unified_product_documentation_contract(self):
        with open(os.path.join(SKILL, "SKILL.md"), "r", encoding="utf-8") as handle:
            skill = handle.read()
        with open(os.path.join(REFERENCES, "README.md"), "r", encoding="utf-8") as handle:
            readme = handle.read()

        for token in (
            "固定资产折旧",
            "无形资产",
            "工资",
            "周期费用",
            "损益结转",
            "记住可复用业务事实",
            "执行专业规则",
            "交付本轮业务结果",
            "--save-basis",
            "--state",
            "posted=false",
            "生效期",
            "不读",
            "不手算",
            "一次",
        ):
            self.assertIn(token, skill, "SKILL.md misses %r" % token)

        for filename in (
            "batch-basis-and-depreciation.md",
            "batch-amortization.md",
            "batch-payroll-accrual.md",
            "batch-periodic-accrual.md",
            "batch-profit-close.md",
        ):
            self.assertIn(filename, skill, "SKILL.md does not index " + filename)
            self.assertIn(filename, readme, "references/README.md does not index " + filename)
            path = os.path.join(REFERENCES, filename)
            self.assertTrue(os.path.isfile(path), path)
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            for token in ("--save-basis", "--state", "basis", "posted", "生效期"):
                self.assertIn(token, text, "%s misses %r" % (filename, token))

        for token in ("posted=false", "未入账", "真实", "五个"):
            self.assertIn(token, readme, "references/README.md misses %r" % token)

        # RC-1: the frozen-v1 vs module-batch voucher boundary is explicit and
        # per module, so a host cannot route a profit-close voucher to the
        # frozen v1 parser.
        for token in (
            "efs/payroll-batch-voucher/v1",
            "efs/profit-close-batch-voucher/v1",
            "voucher-v1.json",
            "EFS_STRUCT_UNKNOWN_FIELD",
        ):
            self.assertIn(
                token, skill, "SKILL.md misses voucher-contract token %r" % token
            )
        self.assertIn("efs/profit-close-batch-voucher/v1", readme)

        # RC-1 (r2): payroll's explicit "reuse previous standard" exception is
        # stated consistently in both overview docs, and the legacy delivery
        # output doc is not presented as the batch output table.
        for document, name in (
            (skill, "SKILL.md"),
            (readme, "references/README.md"),
        ):
            self.assertIn("--reuse-previous-standard", document, name)
            self.assertIn("显式声明沿用", document, name)
        self.assertIn("批量输出以各模块", skill)
        self.assertNotIn(
            "金额类依据（工资、余额）每月必须提供本期数据", skill
        )

        # RC-1 (r3): the generic call shapes must carry the per-module
        # arguments/actions instead of a one-size-fits-all example.
        for document, name in (
            (skill, "SKILL.md"),
            (readme, "references/README.md"),
        ):
            # depreciation/amortization/periodic basis supports add; wage and
            # profit close do not.
            self.assertIn("--action init|add|update|show", document, name)
            self.assertIn("--action init|update|show", document, name)
            self.assertIn("没有 `add`", document, name)
            # wage and profit close next-period calls carry their own input.
            self.assertIn("--input <本期工资表>.json", document, name)
            self.assertIn("--input <本期余额表>.json", document, name)
            # multi-ledger state requires explicit company/ledger in examples.
            self.assertIn(
                "--company <companyId> --ledger <ledgerId>", document, name
            )
        self.assertIn("工资金额不会自动复用", skill)
        self.assertIn("上月已登记工资金额", readme)
        self.assertIn("init/show", readme)
        # frozen v1 has no posted field; wage/profit batch candidates do.
        self.assertIn("绝不出现 `posted=true`", skill)
        self.assertIn("工资/损益批量候选凭证显式带 `posted=false`", skill)
        self.assertIn("冻结 `efs/voucher/v1`", skill)

        # RC-1 (r6/r7): no generic "single ledger lets you omit" rule; the
        # docs must state per-module rules, must not shorten continuation to
        # "only --state/--period", and must scope auto-location to the count of
        # ledgers registered for the current module.
        for document, name in (
            (skill, "SKILL.md"),
            (readme, "references/README.md"),
        ):
            self.assertIn(
                "折旧、摊销**必须显式 `--company/--ledger`", document, name
            )
            self.assertIn("本模块仅一个已登记账套时", document, name)
            self.assertIn("本模块有多个已登记", document, name)
            self.assertIn("`basis show` 必须显式账套", document, name)
            self.assertIn("`companyId`/`ledgerId`", document, name)
            self.assertIn("不重传 `--input`", document, name)
            self.assertNotIn("状态根下只有**一个**账套时可省略", document, name)
            self.assertNotIn("单账套可省略", document, name)
            self.assertNotIn("只给 `--state`", document, name)
            self.assertNotIn("只需 `--state`", document, name)
            self.assertNotIn("只需 `--period`", document, name)
        self.assertNotIn("`init` 可由 `periodId` 推得", readme)
        self.assertIn("周期计提按各事项", readme)
        self.assertIn("startPeriod", readme)

        # RC-1 (r8): the module field docs must not claim a partial parameter
        # set is enough; periodic auto-location counts the current module's
        # registered ledgers, not all ledgers under the state root.
        module_docs = {}
        for name in (
            "batch-basis-and-depreciation.md",
            "batch-amortization.md",
            "batch-periodic-accrual.md",
            "batch-payroll-accrual.md",
            "batch-profit-close.md",
        ):
            with open(
                os.path.join(REFERENCES, name), "r", encoding="utf-8"
            ) as handle:
                module_docs[name] = handle.read()
        for name in (
            "batch-basis-and-depreciation.md",
            "batch-amortization.md",
        ):
            text = module_docs[name]
            self.assertIn("不重传 `--input`", text, name)
            self.assertIn(
                "--state --company --ledger --period --out", text, name
            )
            self.assertNotIn(
                "只需 `--state --company --ledger --period`", text, name
            )
        periodic_doc = module_docs["batch-periodic-accrual.md"]
        self.assertIn("本模块仅一个已登记账套时", periodic_doc)
        self.assertIn("本模块有多个", periodic_doc)
        self.assertIn("不重传 `--input`", periodic_doc)
        self.assertNotIn("只需 `--period --state`", periodic_doc)
        self.assertNotIn("只给 `--period --state`", periodic_doc)
        self.assertNotIn("同一 state 根下有多个账套时必须", periodic_doc)
        for name in (
            "batch-payroll-accrual.md",
            "batch-profit-close.md",
        ):
            self.assertNotIn(
                "只需 `--period --state`", module_docs[name], name
            )

        # RC-1 (r9): every continuation example that writes
        # "--period --state" (in the module docs or the shared overviews) must
        # also carry --out in the same sentence; the old auto-location
        # paragraph said "命令为 --period --state" without --out.
        documents = dict(module_docs)
        documents["SKILL.md"] = skill
        documents["references/README.md"] = readme
        for name, text in documents.items():
            for match in re.finditer(r"--period --state", text):
                window = text[match.end() : match.end() + 90]
                self.assertIn(
                    "--out",
                    window,
                    name + " continuation example is missing --out",
                )
        self.assertIn("完整命令为 `--period --state ... --out`", periodic_doc)

    # -- point 2: minimal necessary input --------------------------------

    def test_02_minimal_inputs_need_no_governance_materials(self):
        self.assertEqual(len(self.inputs), 5)
        for path in self.inputs.values():
            self.assertTrue(os.path.isfile(path))
        for _directory, _dirnames, filenames in os.walk(self.inputs_dir):
            for name in filenames:
                self.assertNotIn(
                    name,
                    ("review.json", "history.json", "opening-confirmation.json"),
                    "unexpected governance material: " + name,
                )
        for module_key in MODULES:
            self.assertEqual(self.results[module_key]["status"], "computed")
            self.assertTrue(self.results[module_key]["details"])

    # -- point 3: host never reads source --------------------------------

    def test_03_host_runs_from_unrelated_cwd(self):
        self.assertFalse(os.path.abspath(self.cwd_a).startswith(os.path.abspath(SKILL)))
        self.assertFalse(os.path.abspath(self.cwd_b).startswith(os.path.abspath(SKILL)))
        for module_key, completed in zip(MODULES, self.calls):
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertFalse(os.path.isabs(MODULES[module_key]["script"]))

        # A host in a different unrelated cwd still runs a documented one-off
        # path without reading a single script.
        root = self._new_root()
        out = os.path.join(root, "oneoff")
        completed = _invoke(
            "amortization",
            PERIOD,
            out,
            self.cwd_b,
            input_path=self.inputs["amortization"],
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = _load(os.path.join(out, "amortization-batch-result.json"))
        self.assertEqual(result["status"], "computed")

    # -- point 4: no manual hashes or internal identifiers --------------

    def test_04_host_computes_no_hash_or_internal_id(self):
        forbidden_input_keys = {
            "businessId",
            "executionId",
            "voucherId",
            "contentSha256",
            "sha256",
            "digest",
            "basisDigest",
        }
        for path in self.inputs.values():
            document = _load(path)
            keys = set(_walk_keys(document))
            self.assertFalse(
                keys & forbidden_input_keys,
                "%s carries host-supplied internal identifiers" % path,
            )

        generated_keys = {
            "businessId",
            "executionId",
            "voucherId",
            "basisDigest",
            "digest",
            "contentSha256",
        }
        for module_key in MODULES:
            result = self.results[module_key]
            keys = set(_walk_keys(result))
            self.assertTrue(
                keys & generated_keys,
                "%s result has no program-generated identifier/digest" % module_key,
            )

    # -- point 5: one batch call per module -----------------------------

    def test_05_one_batch_call_processes_the_whole_batch(self):
        self.assertEqual(len(self.calls), 5)
        expected_rows = {
            "depreciation": 4,
            "amortization": 2,
            "payroll": 3,
            "periodic": 2,
            "profit_close": 3,
        }
        for module_key, expected in expected_rows.items():
            result = self.results[module_key]
            business_rows = [
                detail
                for detail in result["details"]
                if detail.get(MODULES[module_key]["detail_key"]) is not None
            ]
            if module_key == "payroll":
                departments = {
                    detail.get("departmentId") for detail in result["details"]
                }
                self.assertGreaterEqual(len(departments), expected)
            else:
                self.assertGreaterEqual(
                    len(business_rows),
                    expected,
                    "%s did not process the whole batch in one call" % module_key,
                )
            if module_key != "payroll":
                self.assertEqual(len(result["candidateVouchers"]) >= 1, True)

    # -- point 6: reusable facts survive a new process ------------------

    def test_06_reusable_facts_across_sessions_and_cwd(self):
        root = self._new_root("efs-r09-reuse-")
        state = os.path.join(root, "state")
        inputs = _write_inputs(os.path.join(root, "inputs"))
        cwd_a = os.path.join(root, "cwd-a")
        cwd_b = os.path.join(root, "cwd-b")
        os.makedirs(cwd_a)
        os.makedirs(cwd_b)
        outs = os.path.join(root, "outs")

        first_results = {}
        for module_key in MODULES:
            out = os.path.join(outs, module_key + "-first")
            completed = _invoke(
                module_key,
                PERIOD,
                out,
                cwd_a,
                state=state,
                input_path=inputs[module_key],
                save=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            first_results[module_key] = _load(
                os.path.join(out, MODULES[module_key]["result"])
            )

        for module_key in MODULES:
            out = os.path.join(outs, module_key + "-second")
            if module_key == "payroll":
                extra = os.path.join(root, "payroll-2026-12.json")
                _write(
                    extra,
                    payroll_document(period=NEXT_PERIOD, rows=_payroll_rows(), reusable=False),
                )
                completed = _invoke(
                    module_key, NEXT_PERIOD, out, cwd_b, state=state, input_path=extra
                )
            elif module_key == "profit_close":
                extra = os.path.join(root, "profit-close-2026-12.json")
                _write(
                    extra,
                    profit_close_document(period=NEXT_PERIOD, reusable=False),
                )
                completed = _invoke(
                    module_key, NEXT_PERIOD, out, cwd_b, state=state, input_path=extra
                )
            else:
                completed = _invoke(
                    module_key, NEXT_PERIOD, out, cwd_b, state=state
                )
            self.assertEqual(
                completed.returncode, 0, module_key + " second: " + completed.stderr
            )
            second = _load(os.path.join(out, MODULES[module_key]["result"]))
            self.assertEqual(second["status"], "computed")

            basis = _basis_path(state, module_key)
            self.assertTrue(os.path.isfile(basis), basis)
            stored = _load(basis)
            self.assertEqual(stored["companyId"], COMPANY)
            self.assertEqual(stored["ledgerId"], LEDGER)

            cumulative_field = MODULES[module_key]["cumulative_field"]
            if cumulative_field is not None:
                for detail in first_results[module_key]["details"]:
                    key = detail.get(MODULES[module_key]["detail_key"])
                    if key is None:
                        continue
                    later = _detail_by(
                        second, MODULES[module_key]["detail_key"], key
                    )
                    self.assertIsNotNone(later, key)
                    self.assertGreaterEqual(
                        _dec(later[cumulative_field]),
                        _dec(detail[cumulative_field]),
                    )

    # -- point 7: ledger and module isolation ---------------------------

    def test_07_ledgers_and_professional_actions_are_isolated(self):
        root = self._new_root("efs-r09-isolation-")
        state = os.path.join(root, "state")
        cwd = os.path.join(root, "cwd")
        os.makedirs(cwd)
        document = depreciation_document()
        base = os.path.join(root, "base.json")
        _write(base, document)
        alt = dict(document)
        alt["companyId"] = ALT_COMPANY
        alt["ledgerId"] = ALT_LEDGER
        alt_path = os.path.join(root, "alt.json")
        _write(alt_path, alt)

        for company, ledger, path, name in (
            (COMPANY, LEDGER, base, "base"),
            (ALT_COMPANY, ALT_LEDGER, alt_path, "alt"),
        ):
            out = os.path.join(root, "out-" + name)
            completed = _invoke(
                "depreciation",
                PERIOD,
                out,
                cwd,
                state=state,
                input_path=path,
                save=True,
                company=company,
                ledger=ledger,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

        first = _basis_path(state, "depreciation", COMPANY, LEDGER)
        second = _basis_path(state, "depreciation", ALT_COMPANY, ALT_LEDGER)
        self.assertTrue(os.path.isfile(first))
        self.assertTrue(os.path.isfile(second))
        self.assertEqual(_load(first)["companyId"], COMPANY)
        self.assertEqual(_load(second)["companyId"], ALT_COMPANY)

        # The shared first-run fixture keeps five independent module states.
        for module_key in MODULES:
            path = _basis_path(self.state, module_key)
            self.assertTrue(os.path.isfile(path), path)

    # -- point 8: recompute never advances the cumulative ---------------

    def test_08_recompute_does_not_advance_cumulative(self):
        root = self._new_root("efs-r09-recompute-")
        state = os.path.join(root, "state")
        cwd = os.path.join(root, "cwd")
        os.makedirs(cwd)
        document = periodic_document(period="2026-01")
        path = os.path.join(root, "periodic-2026-01.json")
        _write(path, document)

        first_out = os.path.join(root, "first")
        completed = _invoke(
            "periodic",
            "2026-01",
            first_out,
            cwd,
            state=state,
            input_path=path,
            save=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        first = _load(os.path.join(first_out, "periodic-batch-result.json"))
        basis_before = _read_bytes(_basis_path(state, "periodic"))

        second_out = os.path.join(root, "second")
        completed = _invoke(
            "periodic", "2026-01", second_out, cwd, state=state
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        second = _load(os.path.join(second_out, "periodic-batch-result.json"))

        for detail in first["details"]:
            again = _detail_by(second, "itemId", detail["itemId"])
            self.assertIsNotNone(again)
            self.assertEqual(again["cumulativeAccrued"], detail["cumulativeAccrued"])
            self.assertEqual(again["periodAccrual"], detail["periodAccrual"])

        self.assertEqual(_read_bytes(_basis_path(state, "periodic")), basis_before)
        runs = os.path.join(
            state, COMPANY, LEDGER, "periodic-expense-accrual", "runs"
        )
        self.assertEqual(sorted(os.listdir(runs)), ["2026-01.json"])

    # -- point 9: parameter changes carry an effective period -----------

    def test_09_parameter_change_requires_explicit_effective_period(self):
        root = self._new_root("efs-r09-effective-")
        state = os.path.join(root, "state")
        cwd = os.path.join(root, "cwd")
        os.makedirs(cwd)
        path = os.path.join(root, "periodic-2026-01.json")
        _write(path, periodic_document(period="2026-01"))
        completed = _invoke(
            "periodic", "2026-01", os.path.join(root, "jan-first"), cwd,
            state=state, input_path=path, save=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

        update = {
            "schemaVersion": "efs/periodic-accrual-basis/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2026-02",
            "effectivePeriod": "2026-02",
            "items": [{"itemId": "rent-001", "amountPerOccurrence": "1500.00"}],
        }
        update_path = os.path.join(root, "update.json")
        _write(update_path, update)
        completed = _run(
            os.path.join(SCRIPTS, "periodic_accrual.py"),
            ["basis", "--action", "update", "--state", state, "--input", update_path],
            cwd,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

        jan_out = os.path.join(root, "jan-after")
        completed = _invoke("periodic", "2026-01", jan_out, cwd, state=state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        january = _load(os.path.join(jan_out, "periodic-batch-result.json"))
        self.assertEqual(
            _detail_by(january, "itemId", "rent-001")["periodAccrual"], "1200.00"
        )

        feb_out = os.path.join(root, "feb")
        completed = _invoke("periodic", "2026-02", feb_out, cwd, state=state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        february = _load(os.path.join(feb_out, "periodic-batch-result.json"))
        rent = _detail_by(february, "itemId", "rent-001")
        self.assertEqual(rent["periodAccrual"], "1500.00")
        self.assertEqual(rent["cumulativeAccrued"], "2700.00")

        # A revision without an effective period is rejected and leaves the
        # stored basis untouched.
        basis_before = _read_bytes(_basis_path(state, "periodic"))
        invalid = dict(update)
        invalid.pop("effectivePeriod")
        invalid["items"] = [{"itemId": "rent-001", "amountPerOccurrence": "1600.00"}]
        invalid_path = os.path.join(root, "invalid.json")
        _write(invalid_path, invalid)
        completed = _run(
            os.path.join(SCRIPTS, "periodic_accrual.py"),
            ["basis", "--action", "update", "--state", state, "--input", invalid_path],
            cwd,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(_read_bytes(_basis_path(state, "periodic")), basis_before)

    # -- point 10: details, totals and vouchers agree -------------------

    def test_10_details_totals_and_vouchers_agree(self):
        for module_key in MODULES:
            result = self.results[module_key]
            voucher_debit = Decimal("0")
            voucher_credit = Decimal("0")
            for voucher in result["candidateVouchers"]:
                voucher_debit += _voucher_side(voucher, "debit")
                voucher_credit += _voucher_side(voucher, "credit")
                self.assertEqual(
                    _voucher_side(voucher, "debit"),
                    _voucher_side(voucher, "credit"),
                    module_key + " voucher not balanced",
                )

            if module_key == "depreciation":
                detail_total = _sum_decimals(
                    [d["periodDepreciation"] for d in result["details"]]
                )
                self.assertEqual(
                    detail_total, _dec(result["totals"]["totalPeriodDepreciation"])
                )
                self.assertEqual(voucher_debit, detail_total)
            elif module_key == "amortization":
                detail_total = _sum_decimals(
                    [d["periodAmortization"] for d in result["details"]]
                )
                self.assertEqual(
                    detail_total, _dec(result["totals"]["totalPeriodAmortization"])
                )
                self.assertEqual(voucher_debit, detail_total)
            elif module_key == "periodic":
                detail_total = _sum_decimals(
                    [d["periodAccrual"] for d in result["details"]]
                )
                self.assertEqual(
                    detail_total, _dec(result["totals"]["totalPeriodAccrual"])
                )
                self.assertEqual(voucher_debit, detail_total)
            elif module_key == "payroll":
                totals = result["totals"]
                expected = (
                    _dec(totals["gross"])
                    + _dec(totals["employerSocialInsurance"])
                    + _dec(totals["employerHousingFund"])
                )
                self.assertEqual(_dec(totals["expenseTotal"]), expected)
                self.assertEqual(voucher_debit, expected)
            elif module_key == "profit_close":
                totals = result["totals"]
                self.assertTrue(totals["balanced"])
                self.assertEqual(voucher_debit, voucher_credit)
                self.assertEqual(
                    voucher_debit, _dec(totals["totalDebit"])
                )
                revenue = _sum_decimals(
                    [
                        d["closingAmount"]
                        for d in result["details"]
                        if d.get("classification") == "revenue"
                    ]
                )
                expense = _sum_decimals(
                    [
                        d["closingAmount"]
                        for d in result["details"]
                        if d.get("classification") == "expense"
                    ]
                )
                self.assertEqual(revenue, _dec(totals["revenueTotal"]))
                self.assertEqual(expense, _dec(totals["expenseTotal"]))

            for name in ("summary.md", "details.csv"):
                path = os.path.join(self.outs[module_key], name)
                self.assertTrue(os.path.isfile(path), path)

    # -- point 11: partial failure never emits a partial batch voucher --

    def test_11_partial_failure_has_no_incomplete_batch_voucher(self):
        root = self._new_root("efs-r09-partial-")
        state = os.path.join(root, "state")
        cwd = os.path.join(root, "cwd")
        os.makedirs(cwd)

        cases = {}

        bad_asset = {
            "assetId": "A-900",
            "assetName": "虚构异常资产",
            "originalCost": "1000.00",
            "usefulLifeMonths": 12,
            "inServicePeriod": "2024-01",
            "monthsDepreciated": 12,
            "baselineCumulativeDepreciation": "1200.00",
            "baselineSource": "book_confirmed",
            "residualRate": "0",
            "expenseAccountCode": DEPRECIATION_EXPENSE,
            "accumulatedDepreciationCode": DEPRECIATION_ACCUMULATED,
        }
        cases["depreciation"] = depreciation_document(
            assets=_depreciation_assets() + [bad_asset]
        )

        bad_amortization = dict(_amortization_items()[0])
        bad_amortization["objectId"] = "R-001"
        bad_amortization["originalAmount"] = "36000.00"
        bad_amortization["residualValue"] = "36000.00"
        bad_amortization["baselineCumulativeAmortization"] = "0.00"
        cases["amortization"] = amortization_document(
            items=_amortization_items() + [bad_amortization]
        )

        bad_row = dict(_payroll_rows()[0])
        bad_row["departmentId"] = "dept-bad"
        bad_row["expenseAccountCode"] = "9999"
        cases["payroll"] = payroll_document(rows=_payroll_rows() + [bad_row])

        bad_item = dict(_periodic_items()[1])
        bad_item["itemId"] = "bad-001"
        bad_item["startPeriod"] = "2026-10"
        bad_item["endPeriod"] = "2026-12"
        bad_item["frequency"] = "MONTHLY"
        bad_item["amountPerOccurrence"] = "100.00"
        bad_item["accrualAccountCode"] = PERIODIC_EXPENSE
        cases["periodic"] = periodic_document(
            items=_periodic_items() + [bad_item]
        )

        unclassified = profit_close_document()
        unclassified["balances"] = [
            (
                {
                    "accountCode": PROFIT_ACCOUNT,
                    "side": "credit",
                    "amount": "2510.00",
                }
                if row["accountCode"] == PROFIT_ACCOUNT
                else row
            )
            for row in unclassified["balances"]
        ] + [{"accountCode": "9999", "side": "debit", "amount": "10.00"}]
        cases["profit_close"] = unclassified

        for module_key, document in cases.items():
            out = os.path.join(root, "out-" + module_key)
            path = os.path.join(root, module_key + ".json")
            _write(path, document)
            completed = _invoke(
                module_key,
                PERIOD,
                out,
                cwd,
                state=state,
                input_path=path,
                save=True,
            )
            self.assertEqual(
                completed.returncode, 0, module_key + ": " + completed.stderr
            )
            result = _load(os.path.join(out, MODULES[module_key]["result"]))
            self.assertIn(
                result["status"], ("partial_blocked", "blocked"), module_key
            )
            self.assertEqual(result["candidateVouchers"], [], module_key)
            for name in ("voucher.json", "vouchers.json"):
                self.assertFalse(
                    os.path.isfile(os.path.join(out, name)),
                    module_key + " wrote an incomplete " + name,
                )

        # A valid close followed by a blocked re-run for the same period and
        # output directory removes the previous vouchers: a blocked batch never
        # leaves stale candidate vouchers behind.
        stale_out = os.path.join(root, "out-profit-close-stale")
        good_path = os.path.join(root, "profit-close-good.json")
        _write(good_path, profit_close_document(period=PERIOD))
        completed = _invoke(
            "profit_close",
            PERIOD,
            stale_out,
            cwd,
            state=state,
            input_path=good_path,
            save=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        good_result = _load(
            os.path.join(stale_out, "profit-close-batch-result.json")
        )
        self.assertEqual(good_result["status"], "computed")
        self.assertTrue(good_result["candidateVouchers"])
        self.assertTrue(
            os.path.isfile(os.path.join(stale_out, "voucher.json"))
            or os.path.isfile(os.path.join(stale_out, "vouchers.json"))
        )

        blocked_path = os.path.join(root, "profit-close-blocked.json")
        _write(blocked_path, cases["profit_close"])
        completed = _invoke(
            "profit_close",
            PERIOD,
            stale_out,
            cwd,
            state=state,
            input_path=blocked_path,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        blocked = _load(os.path.join(stale_out, "profit-close-batch-result.json"))
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["candidateVouchers"], [])
        for name in ("voucher.json", "vouchers.json"):
            self.assertFalse(os.path.isfile(os.path.join(stale_out, name)))

    # -- point 12: candidates are never treated as posted ---------------

    def test_12_candidate_vouchers_are_never_posted(self):
        for module_key in MODULES:
            result = self.results[module_key]
            self.assertIn("posted", result)
            self.assertIs(result["posted"], False, module_key)
            self.assertFalse(
                _has_posted_true(result), module_key + " claims a posting"
            )
            for voucher in result["candidateVouchers"]:
                self.assertEqual(voucher["status"], "candidate")
                self.assertFalse(
                    _has_posted_true(voucher), module_key + " voucher posted"
                )

        payroll_result = self.results["payroll"]
        for name in ("voucher.json", "vouchers.json"):
            path = os.path.join(self.outs["payroll"], name)
            if os.path.isfile(path):
                payload = _load(path)
                vouchers = payload if isinstance(payload, list) else [payload]
                for voucher in vouchers:
                    self.assertIs(voucher["posted"], False)
                    self.assertFalse(_has_posted_true(voucher))

        closing = self.results["profit_close"]
        for name in ("voucher.json", "vouchers.json"):
            path = os.path.join(self.outs["profit_close"], name)
            if os.path.isfile(path):
                payload = _load(path)
                vouchers = payload if isinstance(payload, list) else [payload]
                for voucher in vouchers:
                    self.assertIs(voucher["posted"], False)

    # -- point 13: existing fixed-asset S1-S8 stay green ----------------

    def test_13_fixed_asset_s1_to_s8_remain_green(self):
        from tests import test_baseline_depreciation as baseline

        expected_methods = (
            "test_02_s1_first_import_and_current_month",
            "test_03_s2_next_month_in_a_new_session",
            "test_04_s3_add_new_asset_and_block_conflicting_ids",
            "test_05_s4_start_month_inclusion_and_final_month_tail",
            "test_06_s5_recomputing_a_month_never_accumulates",
            "test_07_s6_amounts_balance_and_nothing_is_posted",
            "test_08_s7_ledgers_are_strictly_isolated",
            "test_09_s8a_partial_failure_blocks_vouchers",
            "test_10_s8b_missing_accounts_compute_then_complete",
        )
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromModule(baseline)
        identifiers = []

        def collect(item):
            if isinstance(item, unittest.TestSuite):
                for child in item:
                    collect(child)
            else:
                identifiers.append(item.id())

        collect(suite)
        for method in expected_methods:
            self.assertTrue(
                any(identifier.endswith(method) for identifier in identifiers),
                "baseline scenario missing: " + method,
            )

        result = unittest.TestResult()
        suite.run(result)
        self.assertEqual(result.failures, [])
        self.assertEqual(result.errors, [])
        self.assertGreaterEqual(result.testsRun, len(expected_methods))

    # -- point 14: public contract and correct computation regression ---

    def test_14_public_contract_and_computation_regression(self):
        self.assertEqual(EFS_CORE_VERSION, "1.0.0")

        # The frozen v1 parser still reads the candidate vouchers produced by
        # the batch paths that emit the frozen contract.
        for module_key in ("depreciation", "amortization", "periodic"):
            path = os.path.join(self.outs[module_key], "voucher.json")
            self.assertTrue(os.path.isfile(path), path)
            parsed = parse_voucher(_load(path))
            self.assertEqual(parsed.to_dict()["schemaVersion"], "efs/voucher/v1")

        payroll_v1 = None
        for name in ("voucher-v1.json", "vouchers-v1.json"):
            path = os.path.join(self.outs["payroll"], name)
            if os.path.isfile(path):
                payroll_v1 = _load(path)
                break
        self.assertIsNotNone(payroll_v1)
        payroll_vouchers = payroll_v1 if isinstance(payroll_v1, list) else [payroll_v1]
        for voucher in payroll_vouchers:
            parsed = parse_voucher(voucher)
            self.assertEqual(parsed.to_dict()["schemaVersion"], "efs/voucher/v1")

        # The profit-close batch uses its own documented batch voucher contract
        # while remaining a never-posted candidate.
        for voucher in self.results["profit_close"]["candidateVouchers"]:
            self.assertEqual(
                voucher["schemaVersion"], "efs/profit-close-batch-voucher/v1"
            )
            self.assertIs(voucher["posted"], False)


if __name__ == "__main__":
    unittest.main()
