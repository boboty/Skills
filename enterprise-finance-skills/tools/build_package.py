#!/usr/bin/env python3
"""Build, verify and self-check an independent enterprise-month-end package.

The build is intentionally boring and reproducible. It copies the five
independent professional entries, their module scripts, the shared month-end
code and a fixed copy of ``efs_core`` into ``scripts/``; copies the module
references and the contract closure into ``references/``; and writes a manifest
that records the skill version, every module version, the public-layer and
contract versions, and one SHA-256 per payload file.

The package is only thin wiring: the five modules keep their own entry points
and are invoked separately. There is no combined dispatcher and no automatic
posting, closing or checking step.

Layout under the output root (the parent directory carries the skill version)::

    <output>/<skillVersion>/enterprise-month-end/
        SKILL.md
        manifest.json
        SHA256SUMS
        scripts/        entry, depreciation, assembly, result, snapshot, efs_core/
        references/     contracts/ + module docs + input templates

A build never overwrites an existing package: an identical package is reported
as unchanged, a different one is a hard error so older packages keep working.

Commands::

    python3 tools/build_package.py build     [--output DIR] [--version V]
    python3 tools/build_package.py build     --dev [--output DIR] [--version V]
    python3 tools/build_package.py verify    --package DIR
    python3 tools/build_package.py selfcheck [--output DIR] [--version V] [--dev]

``--dev`` builds a lightweight development package into an isolated directory
(default ``build/dev``) and may safely rebuild the same version in place.  The
formal ``dist/<version>/`` output keeps the immutable-package rule: an existing
different package is never overwritten.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SUBPROJECT = os.path.dirname(HERE)
SKILL_DIR = os.path.join(SUBPROJECT, "skills", "enterprise-month-end")
SCRIPTS_SRC = os.path.join(SKILL_DIR, "scripts")
REFERENCES_SRC = os.path.join(SKILL_DIR, "references")
CONTRACTS_SRC = os.path.join(SUBPROJECT, "contracts", "v1")
EXAMPLES_SRC = os.path.join(SUBPROJECT, "examples", "assets", "v1")

SKILL_NAME = "enterprise-month-end"
CONTRACT_VERSION = "v1"
MANIFEST_VERSION = "efs/month-end-package/v1"
DEFAULT_SKILL_VERSION = "2.2.0-rc1"
# Formal immutable package root; a development build must never land here.
FORMAL_OUTPUT_ROOT = os.path.join(SUBPROJECT, "dist")
# Isolated development/test package root (git-ignored via ``build/``).
DEV_OUTPUT_ROOT = os.path.join(SUBPROJECT, "build", "dev")

# T2 introduces the lightweight batch entry.  When that file is actually
# present, the installed fixed-asset module reports the version it exposes
# (backward-compatible 1.1.0); a source tree without it keeps the legacy version
# so old replay fixtures and packages stay valid.
BATCH_MODULE = "depreciation_batch"

# Each professional entry can carry its own batch implementation.  When the
# batch file is present the installed module reports that batch version and the
# manifest advertises the commands the entry actually exposes; a source tree
# without it keeps the legacy version and command list so old record/replay
# fixtures and packages stay valid.
BATCH_MODULES = {
    "depreciation": "depreciation_batch",
    "amortization": "amortization_batch",
    "payroll_engine": "payroll_batch",
    "periodic_accrual_engine": "periodic_batch",
    "profit_close": "profit_close_batch",
}
BATCH_COMMANDS = {
    "depreciation_batch": ("basis", "depreciate"),
    "amortization_batch": ("basis", "amortize"),
    "payroll_batch": ("basis", "accrue"),
    "periodic_batch": ("basis", "accrue"),
    "profit_close_batch": ("basis", "close"),
}

# The independent professional entries that share this installed Skill package.
# (module import name, entry point relative to the package root)
MODULE_ENTRIES = (
    ("depreciation", "scripts/enterprise_month_end.py"),
    ("amortization", "scripts/amortization_cli.py"),
    ("payroll_engine", "scripts/payroll_accrual.py"),
    ("periodic_accrual_engine", "scripts/periodic_accrual.py"),
    ("profit_close", "scripts/profit_close.py"),
)
ENTRY_RELATIVE = MODULE_ENTRIES[0][1]

ROOT_MODULES = ("month_end_assembly.py", "month_end_result.py", "month_end_snapshot.py")
# Copy every professional module script: the payload must be a closed
# dependency set for all five entries, not just the original depreciation one.
SCRIPT_MODULES = tuple(
    sorted(name for name in os.listdir(SCRIPTS_SRC) if name.endswith(".py"))
)
PACKAGE_ROOT_FILES = ("SKILL.md",)

# The contracts that this Skill actually consumes. month-end-result refers to
# voucher and execution-record; the rest are self-contained. The closure is
# resolved from the JSON itself rather than assumed.
CONTRACT_ROOTS = (
    "company.schema.json",
    "accounting-policy.schema.json",
    "chart-of-accounts.schema.json",
    "accounting-period.schema.json",
    "voucher.schema.json",
    "execution-record.schema.json",
    "month-end-result.schema.json",
)

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


class BuildError(Exception):
    pass


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _write_bytes(path, data):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def _detect_mode(path):
    return "100755" if os.stat(path).st_mode & 0o100 else "100644"


def _load_json(path):
    with open(path, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def _external_refs(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str) and not item.startswith("#"):
                yield item.split("#", 1)[0]
            else:
                for ref in _external_refs(item):
                    yield ref
    elif isinstance(value, list):
        for item in value:
            for ref in _external_refs(item):
                yield ref


def contract_closure():
    """Return ``{name: bytes}`` for the local contract closure."""
    pending = list(CONTRACT_ROOTS)
    seen = {}
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        path = os.path.join(CONTRACTS_SRC, name)
        if not os.path.isfile(path):
            raise BuildError("contract is missing: %s" % name)
        with open(path, "rb") as handle:
            payload = handle.read()
        seen[name] = payload
        for ref in _external_refs(_load_json(path)):
            if ref not in seen:
                pending.append(ref)
    return seen


def _batch_versions():
    """Return ``{entry module: batch module}`` for the batch files present."""
    saved = list(sys.path)
    for path in reversed((SCRIPTS_SRC, SUBPROJECT)):
        if path not in sys.path:
            sys.path.insert(0, path)
    try:
        found = {}
        for module_name in BATCH_MODULES:
            batch_name = BATCH_MODULES[module_name]
            if os.path.isfile(os.path.join(SCRIPTS_SRC, batch_name + ".py")):
                found[module_name] = __import__(batch_name)
        return found
    finally:
        sys.path[:] = saved


def _source_versions():
    saved = list(sys.path)
    for path in reversed((SCRIPTS_SRC, SUBPROJECT)):
        if path not in sys.path:
            sys.path.insert(0, path)
    try:
        import efs_core

        batch_versions = _batch_versions()
        modules = []
        for module_name, entry in MODULE_ENTRIES:
            module = __import__(module_name)
            batch = batch_versions.get(module_name)
            modules.append(
                {
                    "module": module.MODULE,
                    "moduleVersion": (
                        batch.MODULE_VERSION if batch is not None
                        else module.MODULE_VERSION
                    ),
                    "entryPoint": entry,
                }
            )
    finally:
        sys.path[:] = saved
    return {
        "efsCoreVersion": efs_core.__version__,
        "module": modules[0]["module"],
        "moduleVersion": modules[0]["moduleVersion"],
        "modules": modules,
    }


def _batch_module():
    """Return the installed batch module, or ``None`` when it is absent."""
    if not os.path.isfile(os.path.join(SCRIPTS_SRC, BATCH_MODULE + ".py")):
        return None
    saved = list(sys.path)
    for path in reversed((SCRIPTS_SRC, SUBPROJECT)):
        if path not in sys.path:
            sys.path.insert(0, path)
    try:
        return __import__(BATCH_MODULE)
    finally:
        sys.path[:] = saved


def _commands():
    """List the entry commands the package actually exposes."""
    commands = ["run", "verify", "publish"]
    seen = set(commands)
    batch_versions = _batch_versions()
    for module_name in BATCH_MODULES:
        if module_name not in batch_versions:
            continue
        batch_name = BATCH_MODULES[module_name]
        for command in BATCH_COMMANDS[batch_name]:
            if command not in seen:
                commands.append(command)
                seen.add(command)
    return commands


def _iter_files(root):
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames if name not in ("__pycache__",)
        )
        for name in sorted(filenames):
            if name == ".DS_Store" or name.endswith(".pyc"):
                continue
            yield os.path.join(directory, name)


def _manifest_payload(package_dir, versions, skill_version):
    files = []
    for path in _iter_files(package_dir):
        relative = os.path.relpath(path, package_dir).replace(os.sep, "/")
        if relative in ("manifest.json", "SHA256SUMS"):
            continue
        files.append(
            {
                "path": relative,
                "sha256": _sha256_file(path),
                "size": os.path.getsize(path),
                "mode": _detect_mode(path),
            }
        )
    files.sort(key=lambda item: item["path"])
    closure = contract_closure()
    return {
        "schemaVersion": MANIFEST_VERSION,
        "skill": SKILL_NAME,
        "skillVersion": skill_version,
        # Legacy single-module fields kept for the original EFS-02 consumer.
        "module": versions["module"],
        "moduleVersion": versions["moduleVersion"],
        "entryPoint": ENTRY_RELATIVE,
        # Every independent professional entry carried by this package.
        "modules": versions["modules"],
        "efsCoreVersion": versions["efsCoreVersion"],
        "contractVersion": CONTRACT_VERSION,
        "python": ">=3.9",
        "contractClosure": sorted(closure),
        "commands": _commands(),
        "files": files,
    }


def _sums_text(manifest, package_dir):
    digests = {item["path"]: item["sha256"] for item in manifest["files"]}
    digests["manifest.json"] = _sha256_file(os.path.join(package_dir, "manifest.json"))
    return "".join("%s  %s\n" % (digests[path], path) for path in sorted(digests))


def _stage(staging_dir, skill_version, versions):
    package_dir = os.path.join(staging_dir, SKILL_NAME)
    os.makedirs(package_dir)
    for name in PACKAGE_ROOT_FILES:
        shutil.copy2(os.path.join(SKILL_DIR, name), os.path.join(package_dir, name))
    scripts = os.path.join(package_dir, "scripts")
    os.makedirs(scripts)
    for name in ROOT_MODULES:
        shutil.copy2(
            os.path.join(SUBPROJECT, name), os.path.join(scripts, name)
        )
    for name in SCRIPT_MODULES:
        shutil.copy2(os.path.join(SCRIPTS_SRC, name), os.path.join(scripts, name))
    shutil.copytree(
        os.path.join(SUBPROJECT, "efs_core"),
        os.path.join(scripts, "efs_core"),
        ignore=IGNORE,
    )
    references = os.path.join(package_dir, "references")
    shutil.copytree(REFERENCES_SRC, references, ignore=IGNORE)
    contracts = os.path.join(references, "contracts")
    os.makedirs(contracts)
    for name, payload in sorted(contract_closure().items()):
        _write_bytes(os.path.join(contracts, name), payload)
    manifest = _manifest_payload(package_dir, versions, skill_version)
    manifest_path = os.path.join(package_dir, "manifest.json")
    _write_bytes(
        manifest_path,
        (
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8"),
    )
    _write_bytes(
        os.path.join(package_dir, "SHA256SUMS"),
        _sums_text(manifest, package_dir).encode("utf-8"),
    )
    return package_dir, manifest


def _smoke_entries(package_dir):
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    for _module_name, entry_relative in MODULE_ENTRIES:
        entry = os.path.join(package_dir, entry_relative)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", entry, "--help"],
            cwd=package_dir,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if result.returncode != 0:
            raise BuildError(
                "packaged entry %s did not start: rc=%d stderr=%s"
                % (entry_relative, result.returncode, result.stderr.strip())
            )


def build(output_root, version=DEFAULT_SKILL_VERSION, dev=False):
    """Build one versioned package and return ``(status, package_dir, manifest)``."""
    output_root = os.path.abspath(output_root)
    if dev and output_root == os.path.abspath(FORMAL_OUTPUT_ROOT):
        raise BuildError(
            "a development build must not write the formal dist root; "
            "choose another --output directory"
        )
    os.makedirs(output_root, exist_ok=True)
    final_parent = os.path.join(output_root, version)
    final_package = os.path.join(final_parent, SKILL_NAME)
    versions = _source_versions()
    if os.path.isdir(final_package) and not dev:
        problems = verify_package(final_package)
        if problems:
            raise BuildError(
                "an existing package at %s is different or broken; it is kept "
                "unchanged: %s" % (final_package, "; ".join(problems[:3]))
            )
    staging = os.path.join(output_root, ".staging-%d" % os.getpid())
    if os.path.exists(staging):
        shutil.rmtree(staging)
    try:
        staged_package, manifest = _stage(staging, version, versions)
        _smoke_entries(staged_package)
        if dev:
            # Development builds rebuild the same isolated version in place:
            # stage fully, swap atomically, then drop the previous copy.
            if os.path.exists(final_parent):
                backup = final_parent + ".old-%d" % os.getpid()
                if os.path.exists(backup):
                    shutil.rmtree(backup)
                os.replace(final_parent, backup)
                try:
                    os.replace(staging, final_parent)
                except OSError:
                    os.replace(backup, final_parent)
                    raise
                shutil.rmtree(backup, ignore_errors=True)
                return "rebuilt", final_package, manifest
        if os.path.isdir(final_package):
            existing = _load_json(os.path.join(final_package, "manifest.json"))
            expected = {
                key: manifest[key]
                for key in (
                    "skill",
                    "skillVersion",
                    "module",
                    "moduleVersion",
                    "modules",
                    "efsCoreVersion",
                    "contractVersion",
                    "entryPoint",
                    "contractClosure",
                    "files",
                )
            }
            actual = {key: existing.get(key) for key in expected}
            if actual != expected:
                raise BuildError(
                    "the existing package at %s differs from the current source; "
                    "remove it or build another version" % final_package
                )
            return "unchanged", final_package, existing
        if os.path.exists(final_parent):
            raise BuildError("the version directory already exists: %s" % final_parent)
        os.replace(staging, final_parent)
    finally:
        if os.path.exists(staging):
            shutil.rmtree(staging, ignore_errors=True)
    return "built", final_package, manifest


def verify_package(package_dir):
    """Return a list of problems; an empty list means the package is intact."""
    problems = []
    package_dir = os.path.abspath(package_dir)
    manifest_path = os.path.join(package_dir, "manifest.json")
    if not os.path.isfile(manifest_path):
        return ["manifest.json is missing"]
    try:
        manifest = _load_json(manifest_path)
    except (OSError, ValueError) as error:
        return ["manifest.json is unreadable: %s" % error]
    if manifest.get("schemaVersion") != MANIFEST_VERSION:
        problems.append("unexpected manifest schemaVersion")
    for field in (
        "skill",
        "skillVersion",
        "module",
        "moduleVersion",
        "efsCoreVersion",
        "contractVersion",
    ):
        if not manifest.get(field):
            problems.append("manifest is missing %s" % field)
    expected = set()
    for item in manifest.get("files", []):
        relative = item.get("path")
        expected.add(relative)
        path = os.path.join(package_dir, relative)
        if not os.path.isfile(path):
            problems.append("missing file: %s" % relative)
            continue
        if _sha256_file(path) != item.get("sha256"):
            problems.append("digest mismatch: %s" % relative)
        if os.path.getsize(path) != item.get("size"):
            problems.append("size mismatch: %s" % relative)
    actual = set()
    for path in _iter_files(package_dir):
        relative = os.path.relpath(path, package_dir).replace(os.sep, "/")
        if relative in ("manifest.json", "SHA256SUMS"):
            continue
        actual.add(relative)
    for relative in sorted(expected - actual):
        if relative not in ("manifest.json", "SHA256SUMS"):
            problems.append("listed file is absent: %s" % relative)
    for relative in sorted(actual - expected):
        problems.append("unexpected file: %s" % relative)
    modules = manifest.get("modules")
    if modules is not None:
        if not isinstance(modules, list) or not modules:
            problems.append("manifest modules must be a non-empty array")
        else:
            for index, spec in enumerate(modules):
                if not isinstance(spec, dict):
                    problems.append("manifest modules[%d] is not an object" % index)
                    continue
                for field in ("module", "moduleVersion", "entryPoint"):
                    if not spec.get(field):
                        problems.append(
                            "manifest modules[%d] is missing %s" % (index, field)
                        )
                relative = spec.get("entryPoint")
                if relative and relative not in expected:
                    problems.append(
                        "module entry point is not a manifest file: %s" % relative
                    )
    sums_path = os.path.join(package_dir, "SHA256SUMS")
    if not os.path.isfile(sums_path):
        problems.append("SHA256SUMS is missing")
    else:
        with open(sums_path, "r", encoding="utf-8") as handle:
            listed = {}
            for line in handle:
                line = line.rstrip("\n")
                if not line:
                    continue
                digest, _, name = line.partition("  ")
                listed[name] = digest
        for item in manifest.get("files", []):
            relative = item.get("path")
            if listed.get(relative) != item.get("sha256"):
                problems.append("SHA256SUMS mismatch: %s" % relative)
    contracts = os.path.join(package_dir, "references", "contracts")
    closure = manifest.get("contractClosure") or []
    available = set(os.listdir(contracts)) if os.path.isdir(contracts) else set()
    for name in closure:
        if name not in available:
            problems.append("contract closure entry is missing: %s" % name)
    for name in sorted(available):
        if not name.endswith(".schema.json"):
            continue
        for ref in _external_refs(_load_json(os.path.join(contracts, name))):
            if ref not in available:
                problems.append("%s references a missing contract %s" % (name, ref))
    entry = os.path.join(package_dir, ENTRY_RELATIVE)
    if not os.path.isfile(entry):
        problems.append("entry point is missing")
    return problems


def _run_entry(entry, arguments, cwd):
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", entry] + list(arguments),
        cwd=cwd,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def selfcheck(output_root, version=DEFAULT_SKILL_VERSION, dev=False):
    """Build, then run the installed package on fictional material copies."""
    status, package_dir, _manifest = build(output_root, version, dev=dev)
    problems = verify_package(package_dir)
    if problems:
        raise BuildError("package verify failed: %s" % "; ".join(problems))
    entry = os.path.join(package_dir, ENTRY_RELATIVE)
    temporary = tempfile.mkdtemp(prefix="efs02-selfcheck-")
    report = {"status": status, "package": package_dir, "checks": []}
    try:
        materials = os.path.join(temporary, "materials")
        shutil.copytree(EXAMPLES_SRC, materials, ignore=IGNORE)
        unrelated = os.path.join(temporary, "unrelated")
        os.makedirs(unrelated)
        store = os.path.join(materials, "snapshot-store")

        verify = _run_entry(
            entry, ["verify", "--materials", materials, "--store", store], unrelated
        )
        report["checks"].append(
            {
                "name": "verify-fictional-example",
                "returncode": verify.returncode,
                "stdout": verify.stdout.strip(),
                "stderr": verify.stderr.strip(),
            }
        )
        if verify.returncode != 0 or "EFS-02 verify: OK" not in verify.stdout:
            raise BuildError("installed verify failed: %s" % verify.stderr.strip())

        fresh_store = os.path.join(temporary, "fresh-store")
        out = os.path.join(temporary, "out")
        run = _run_entry(
            entry,
            [
                "run",
                "--materials",
                materials,
                "--store",
                fresh_store,
                "--opening",
                os.path.join(materials, "opening-snapshot.json"),
                "--opening-confirmation",
                os.path.join(materials, "opening-confirmation.json"),
                "--out",
                out,
                "--execution-id",
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "--started-at",
                "2026-12-31T10:00:00Z",
            ],
            unrelated,
        )
        report["checks"].append(
            {
                "name": "run-fresh-store",
                "returncode": run.returncode,
                "stdout": run.stdout.strip(),
                "stderr": run.stderr.strip(),
            }
        )
        if run.returncode != 0:
            raise BuildError("installed run failed: %s" % run.stderr.strip())
        for name in ("month-end-result.json", "execution-record.json", "summary.txt"):
            if not os.path.isfile(os.path.join(out, name)):
                raise BuildError("installed run did not write %s" % name)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build or verify the enterprise-month-end package.")
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build")
    build_parser.add_argument("--output", default=None)
    build_parser.add_argument("--version", default=DEFAULT_SKILL_VERSION)
    build_parser.add_argument(
        "--dev",
        action="store_true",
        help="build into the isolated development root and allow safe rebuilds",
    )
    verify_parser = sub.add_parser("verify")
    verify_parser.add_argument("--package", required=True)
    check_parser = sub.add_parser("selfcheck")
    check_parser.add_argument("--output", default=None)
    check_parser.add_argument("--version", default=DEFAULT_SKILL_VERSION)
    check_parser.add_argument(
        "--dev",
        action="store_true",
        help="build/self-check the isolated development package",
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            output_root = args.output or (
                DEV_OUTPUT_ROOT if args.dev else FORMAL_OUTPUT_ROOT
            )
            status, package, manifest = build(
                output_root, args.version, dev=args.dev
            )
            print(
                "package %s: %s (%s)"
                % (status, package, manifest["skillVersion"])
            )
            print(
                "skill=%s modules=%d legacy=%s/%s efs_core=%s contracts=%s files=%d"
                % (
                    manifest["skill"],
                    len(manifest.get("modules") or []),
                    manifest["module"],
                    manifest["moduleVersion"],
                    manifest["efsCoreVersion"],
                    manifest["contractVersion"],
                    len(manifest["files"]),
                )
            )
            return 0
        if args.command == "verify":
            problems = verify_package(args.package)
            if problems:
                for problem in problems:
                    print("PACKAGE_PROBLEM: %s" % problem)
                return 1
            print("package verify: OK")
            return 0
        output_root = args.output or (
            DEV_OUTPUT_ROOT if args.dev else FORMAL_OUTPUT_ROOT
        )
        report = selfcheck(output_root, args.version, dev=args.dev)
        for check in report["checks"]:
            print(
                "selfcheck %s: rc=%d %s"
                % (check["name"], check["returncode"], check["stdout"])
            )
        print("selfcheck: OK (%s)" % report["package"])
        return 0
    except BuildError as error:
        print("BUILD_FAILED: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
