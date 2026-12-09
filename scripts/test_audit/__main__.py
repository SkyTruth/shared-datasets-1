"""Test-suite audit: find tests whose removal loses no measured detection.

Every test run, mutated or not, happens in a macOS sandbox without network or credentials (sandbox.py). This
process prepares the work directory, plans the runs and analyses their results; it never runs a test itself.
Procedure and limits: .claude/skills/test-suite-audit/SKILL.md.

    uv run python -m scripts.test_audit setup [--work-dir DIR] [--base REV] [--workers N] [--tool PATH ...]
    uv run python -m scripts.test_audit proof     --work-dir DIR
    uv run python -m scripts.test_audit inventory --work-dir DIR [--paths PATH ...]
    uv run python -m scripts.test_audit mutants   --work-dir DIR --targets ID [ID ...] [--granularity case|function]
    uv run python -m scripts.test_audit run       --work-dir DIR
    uv run python -m scripts.test_audit select    --work-dir DIR [--keep ID ...]
    uv run python -m scripts.test_audit confirm   --work-dir DIR --patch FILE
    uv run python -m scripts.test_audit timing    --work-dir DIR --patch FILE [--runs N]
"""
from __future__ import annotations

import argparse
import collections
import functools
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

from scripts.ci_toolchain import TOOLCHAIN
from scripts.test_audit import sandbox
from scripts.test_audit.mutants import body_lines, candidates

REPO = Path(__file__).resolve().parents[2]
MAX_WORKERS = 8
COVERAGE = "coverage==7.18.0"
QUICK_BUDGET = 25.0  # seconds of outside tests tried per mutant before the target round
NODE_LIMIT = 200_000  # branch-and-bound nodes per component before the greedy answer stands
function_id = sandbox.function_id


def git(*arguments: str, cwd: Path = REPO, check: bool = True) -> str:
    return subprocess.run([*sandbox.GIT, "-C", str(cwd), *arguments], capture_output=True, text=True,
                          check=check).stdout.strip()


def jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def write(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=1))


@functools.lru_cache(maxsize=None)
def source(revision: str, name: str) -> str:
    """The file at the base commit; empty for files a test created, which get no mutants."""
    done = subprocess.run(["git", "-C", str(REPO), "show", f"{revision}:{name}"], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else ""


def load(work_dir: str) -> dict:
    work = Path(work_dir).resolve()
    layout = json.loads((work / "audit.json").read_text())
    home = Path.home()
    layout["credentials"] = {name: {"directory": directory, "present": (home / name).exists()}
                             for names, directory in ((sandbox.CREDENTIAL_DIRS, True), (sandbox.CREDENTIAL_FILES, False))
                             for name in names}
    return layout


def clone_path(layout: dict, index: int) -> Path:
    return Path(layout["rw"]) / "clones" / f"w{index}"


def sandboxed(layout: dict, name: str, specs: list[dict], total: int = 0) -> None:
    """One sandboxed worker per spec; each proves isolation before it runs anything. Waits for all of them."""
    rw = Path(layout["rw"])
    processes = []
    for spec in specs:
        index = spec["index"]
        spec = {"layout": layout, "label": f"{name}-{index}", "clone": str(clone_path(layout, index)),
                "base": layout["base"], "ssh_agent": os.environ.get("SSH_AUTH_SOCK", ""), **spec}
        plan = Path(layout["work"]) / "plans" / f"{name}-{index}.json"
        write(plan, spec)
        processes.append((index, sandbox.launch(layout, plan, rw / "logs" / f"worker-{name}-{index}.out")))
    started = last = time.time()
    try:
        while any(process.poll() is None for _, process in processes):
            time.sleep(5)
            if total and time.time() - last > 120:
                last = time.time()
                done = sum(len(jsonl(path)) for path in (rw / "results").glob(f"{name}-*.jsonl"))
                print(f"  {name}: {done}/{total} after {time.time() - started:.0f}s", flush=True)
    except KeyboardInterrupt:
        for _, process in processes:
            process.terminate()
        sys.exit(f"{name}: interrupted; workers reset their clones")
    failed = [index for index, process in processes if process.returncode]
    for index in failed:
        print(f"--- worker {name}-{index}:", *(rw / "logs" / f"worker-{name}-{index}.out").read_text().splitlines()[-15:], sep="\n")
    if failed:
        sys.exit(f"{name}: worker(s) {failed} failed")
    print(f"{name}: {len(specs)} worker(s) passed the isolation proof and finished in {time.time() - started:.0f}s", flush=True)


def balanced(items: list, cost, workers: int) -> list[list]:
    """Longest first onto the least loaded worker; deterministic for a given input."""
    loads, buckets = [0.0] * workers, [[] for _ in range(workers)]
    for item in sorted(items, key=lambda item: (-cost(item), json.dumps(item, sort_keys=True))):
        index = loads.index(min(loads))
        buckets[index].append(item)
        loads[index] += cost(item)
    return buckets


# --------------------------------------------------------------------------------------------------------- setup

def setup(args) -> None:
    if not 2 <= args.workers <= MAX_WORKERS:
        sys.exit(f"--workers must be between 2 and {MAX_WORKERS}")
    root = Path(os.environ.get("SHARED_DATASETS_WORKDIR") or Path(os.environ.get("TMPDIR") or "/tmp") / "shared-datasets-1")
    work = Path(args.work_dir or root / "_scratch" / f"test-audit-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}").resolve()
    if work.is_relative_to(REPO) or work.parent == Path.home().resolve():
        sys.exit(f"{work}: the work directory must be outside the repository and not directly in the home directory")
    if work.exists() and any(work.iterdir()):
        sys.exit(f"{work} is not empty")
    rw, iso, venv = work / "rw", work / "iso", work / "venv"
    for directory in (rw / "clones", rw / "runs", rw / "results", rw / "logs", rw / "coverage", rw / "uv-cache",
                      iso / "shims", iso / "gcloud-empty", iso / "gh-empty", work / "bin", work / "plans"):
        directory.mkdir(parents=True, exist_ok=True)
    layout = {
        "work": str(work), "rw": str(rw), "iso": str(iso), "bin": str(work / "bin"), "profile": str(iso / "profile.sb"),
        "python": str(venv / "bin" / "python"), "python_version": TOOLCHAIN["python"], "repo": str(REPO),
        "git_common": str(Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()),
        "user_temp": str(Path(subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True,
                                             check=True).stdout.strip()).resolve()),
        "base": git("rev-parse", "--verify", f"{args.base}^{{commit}}"), "workers": args.workers,
    }
    (iso / "profile.sb").write_text(sandbox.profile())
    for name in sandbox.SHIMS:
        (iso / "shims" / name).write_text(sandbox.shim(name, str(rw / "logs" / "shims.tsv")))
        (iso / "shims" / name).chmod(0o755)
    for tool in args.tool:
        shutil.copy2(tool, work / "bin" / Path(tool).name)
    # Building through the sandbox's uv cache lets tests that run `uv sync --frozen` work offline inside it.
    print(f"building the audit virtualenv from uv.lock in {venv}", flush=True)
    uv = {**{name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}, "UV_CACHE_DIR": str(rw / "uv-cache")}
    subprocess.run(["uv", "sync", "--frozen", "--python", TOOLCHAIN["python"]], cwd=REPO, check=True,
                   env={**uv, "UV_PROJECT_ENVIRONMENT": str(venv)})
    subprocess.run(["uv", "pip", "install", "--quiet", "--python", layout["python"], COVERAGE], cwd=REPO, check=True, env=uv)
    (site_packages,) = venv.glob("lib/python*/site-packages")
    shutil.copy2(Path(__file__).with_name("site_hooks.py"), site_packages / "test_audit_site.py")
    (site_packages / "test_audit_site.pth").write_text("import test_audit_site\n")
    origin = git("remote", "get-url", "origin", check=False)
    for index in range(args.workers):
        destination = clone_path(layout, index)
        subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", "--origin", "source",
                        layout["git_common"], str(destination)], check=True)
        git("fetch", "--quiet", "source", "+refs/remotes/origin/*:refs/remotes/origin/*", cwd=destination)
        git("remote", "remove", "source", cwd=destination)
        if origin:
            git("remote", "add", "origin", origin, cwd=destination)
        git("config", "core.hooksPath", "/dev/null", cwd=destination)
        git("checkout", "--quiet", "--detach", layout["base"], cwd=destination)
    write(work / "audit.json", layout)
    print(f"work directory: {work}\nbase: {layout['base']}")
    proof(argparse.Namespace(work_dir=str(work)))


def proof(args) -> None:
    layout = load(args.work_dir)
    sandboxed(layout, "proof", [{"index": index, "mode": "proof"} for index in range(layout["workers"])])
    record = json.loads((Path(layout["rw"]) / "logs" / "proof-proof-0.json").read_text())
    for name, (ok, detail) in record["checks"].items():
        print(f"  {'pass' if ok else 'FAIL'}  {name}  {detail}")
    print(f"{len(record['checks'])} checks passed in each of {layout['workers']} workers")


# ----------------------------------------------------------------------------------------------------- inventory

def read_report(path: Path) -> tuple[dict[str, dict], list[str]]:
    cases, broken = {}, []
    for row in jsonl(path):
        if row["when"] == "collect":
            broken.append(row["nodeid"])
            continue
        case = cases.setdefault(row["nodeid"], {"seconds": 0.0, "outcome": "passed"})
        case["seconds"] = round(case["seconds"] + row["duration"], 4)
        if row["outcome"] == "failed":
            case["outcome"] = "failed"
        elif row["outcome"] == "skipped" and case["outcome"] == "passed":
            case["outcome"] = "skipped"
    return cases, broken


def inventory(args) -> None:
    layout = load(args.work_dir)
    rw, workers = Path(layout["rw"]), layout["workers"]
    sandboxed(layout, "baseline", [{"index": 0, "mode": "pytest", "args": [*args.paths, "-n", "4", "--max-worker-restart", "0"],
                                    "out": str(rw / "results" / "baseline.jsonl"), "summary": str(rw / "results" / "baseline.json")}])
    cases, broken = read_report(rw / "results" / "baseline.jsonl")
    file_seconds = collections.Counter()
    for node, case in cases.items():
        file_seconds[node.split("::")[0]] += case["seconds"]
    items = list(enumerate(sorted(file_seconds)))
    buckets = balanced(items, lambda item: file_seconds[item[1]], workers)
    sandboxed(layout, "coverage", [{"index": index, "mode": "coverage", "items": bucket,
                                    "done": str(rw / "results" / f"coverage-{index}.jsonl")} for index, bucket in enumerate(buckets)],
              total=len(items))
    sandboxed(layout, "merge", [{"index": 0, "mode": "merge", "items": items, "out": str(rw / "results" / "lines.json")}])
    merged = json.loads((rw / "results" / "lines.json").read_text())
    by_function = collections.defaultdict(set)
    for name, rows in merged["lines"].items():
        inside = body_lines(source(layout["base"], name))
        for line, labels in rows.items():
            if int(line) in inside:
                for label in labels:
                    if label in cases:
                        by_function[function_id(label)].add((name, int(line)))
    owners = collections.Counter(site for sites in by_function.values() for site in sites)
    spawns = collections.Counter()
    for label, count in merged["unmeasured_spawns"].items():
        spawns[function_id(label)] += count
    functions = {}
    for node, case in sorted(cases.items()):
        row = functions.setdefault(function_id(node), {"cases": 0, "seconds": 0.0, "failing_cases": 0})
        row["cases"] += 1
        row["seconds"] = round(row["seconds"] + case["seconds"], 4)
        row["failing_cases"] += case["outcome"] == "failed"
    for name, row in functions.items():
        sites = by_function.get(name, set())
        row.update(product_lines=len(sites), unique_lines=sum(owners[site] == 1 for site in sites),
                   unmeasured_python_spawns=spawns.get(name, 0))
    coverage_runs = [row for index in range(workers) for row in jsonl(rw / "results" / f"coverage-{index}.jsonl")]
    summary = {"functions": len(functions), "cases": len(cases), "case_seconds": round(sum(c["seconds"] for c in cases.values()), 1),
               "baseline_failing_cases": sorted(node for node, case in cases.items() if case["outcome"] == "failed"),
               "collection_errors": broken, "covered_body_lines": len(owners),
               "functions_without_product_lines": sum(not row["product_lines"] for row in functions.values()),
               "coverage_runs_not_ok": [row["item"] for row in coverage_runs if row["status"] != "ok"],
               "unverified_copies": merged["unverified_copies"], "unreadable_data_files": merged["unreadable_data_files"]}
    write(Path(layout["work"]) / "inventory.json", {"base": layout["base"], "summary": summary, "functions": functions, "cases": cases})
    print(json.dumps({key: value if not isinstance(value, list) or len(value) < 12 else f"{len(value)} items"
                      for key, value in summary.items()}, indent=1))


# ------------------------------------------------------------------------------------------------------- mutants

def mutants(args) -> None:
    layout = load(args.work_dir)
    work = Path(layout["work"])
    inventory_data = json.loads((work / "inventory.json").read_text())
    cases = inventory_data["cases"]
    failing = {node for node, case in cases.items() if case["outcome"] == "failed"}
    unit = (lambda node: node) if args.granularity == "case" else function_id
    targets: set[str] = set()
    for spec in args.targets:
        matched = {node for node in cases if node == spec or function_id(node) == spec or node.startswith(spec + "::")}
        if not matched:
            sys.exit(f"{spec}: no collected test matches")
        targets |= matched
    held = sorted(targets & failing)
    targets -= failing
    lines = json.loads((Path(layout["rw"]) / "results" / "lines.json").read_text())["lines"]
    rows = []
    for name in sorted(lines):
        for site in candidates(source(layout["base"], name)):
            labels = {label for line in range(site["first"], site["last"] + 1) for label in lines[name].get(str(line), ())}
            files = sorted(label.removesuffix("::<process>") for label in labels if label.endswith("::<process>"))
            inside = {unit(label) for label in labels if label in targets}
            inside |= {unit(node) for node in targets if node.split("::")[0] in files}
            if inside:
                outside = sorted(label for label in labels if label in cases and label not in targets and label not in failing)
                rows.append({"key": f"{name}:{site['line']}:{site['operator']}:{site['start']}", "file": name, **site,
                             "inside": sorted(inside), "outside": outside, "outside_files": files})
    units = sorted({unit(node) for node in targets})
    covered = {name for row in rows for name in row["inside"]}
    for path in (Path(layout["rw"]) / "results").glob("*.jsonl"):
        if path.name.startswith(("quick-", "targets-", "rest-", "confirm-")):
            path.unlink()  # results of an earlier mutant set
    write(work / "mutants.json", {"granularity": args.granularity, "units": units, "target_cases": sorted(targets),
                                  "held_failing": held, "mutants": rows})
    print(f"target units={len(units)} cases={len(targets)} held (fail unmutated)={len(held)} mutants={len(rows)}")
    print("by operator:", dict(collections.Counter(row["operator"] for row in rows)))
    print("by file:", dict(collections.Counter(row["file"] for row in rows).most_common(12)))
    print(f"units covering no mutant ({len(set(units) - covered)}): review by hand, nothing measured detects through them")
    for name in sorted(set(units) - covered):
        print("  ", name)


# ----------------------------------------------------------------------------------------------- mutation rounds

class Audit:
    """Mutants, unit costs and round results for one work directory."""

    def __init__(self, layout: dict):
        self.layout = layout
        self.rw = Path(layout["rw"])
        work = Path(layout["work"])
        self.cases = json.loads((work / "inventory.json").read_text())["cases"]
        data = json.loads((work / "mutants.json").read_text())
        self.granularity, self.units, self.mutants = data["granularity"], set(data["units"]), data["mutants"]
        self.targets = set(data["target_cases"])
        self.failing = {node for node, case in self.cases.items() if case["outcome"] == "failed"}
        self.unit = (lambda node: node) if self.granularity == "case" else function_id
        self.cost = collections.Counter({node: case["seconds"] for node, case in self.cases.items()})
        if self.granularity == "function":  # a function unit costs its target cases; unparametrized ids already match
            for node in self.targets:
                if function_id(node) != node:
                    self.cost[function_id(node)] += self.cases[node]["seconds"]
        self.by_file = collections.defaultdict(list)
        for node in self.cases:
            if node not in self.targets and node not in self.failing:
                self.by_file[node.split("::")[0]].append(node)

    def results(self, name: str) -> dict[str, dict]:
        return {row["key"]: row for path in sorted(self.rw.glob(f"results/{name}-*.jsonl")) for row in jsonl(path)}

    def ordered(self, tests) -> list[str]:
        return sorted(set(tests), key=lambda test: (self.cost[test], test))

    def quick_tests(self, mutant: dict) -> list[str]:
        chosen, total = [], 0.0
        for test in self.ordered(mutant["outside"]):
            if chosen and total + self.cost[test] > QUICK_BUDGET:
                break
            chosen.append(test)
            total += self.cost[test]
        return chosen

    def rest_tests(self, mutant: dict) -> list[str]:
        """Outside tests not tried in the quick round, plus every outside test of files whose import executes the site."""
        rest = set(mutant["outside"]) | {node for test_file in mutant["outside_files"] for node in self.by_file[test_file]}
        return self.ordered(rest - set(self.quick_tests(mutant)))

    def outside_detected(self, record: dict | None) -> bool:
        if record is None or record["status"] == "invalid":
            return False
        return (record["status"] == "collection_error" or bool(set(record.get("failed", [])) - self.failing)
                or "failed" in record.get("alone", {}).values())

    def target_outcome(self, record: dict | None, mutant: dict) -> tuple[set[str], set[str]]:
        """(detecting units, units that time out alone)."""
        if record is None or record["status"] == "invalid":
            return set(), set()
        inside = set(mutant["inside"])
        detectors = set()
        for node in record.get("failed", []):
            if self.unit(node) in inside:
                detectors.add(self.unit(node))
            else:  # parametrize ids changed or a collection failure: every unit of that function or file
                detectors |= {name for name in inside if function_id(name) == function_id(node) or name.split("::")[0] == node}
        alone = record.get("alone", {})
        detectors |= {name for name, outcome in alone.items() if outcome == "failed"}
        return detectors & inside, {name for name, outcome in alone.items() if outcome == "timeout"} & inside

    def item(self, mutant: dict, tests: list[str], stop: bool) -> dict:
        expected = sum(self.cost[test] for test in tests)
        return {key: mutant[key] for key in ("key", "file", "start", "end", "replacement")} | {
            "tests": tests, "stop": stop, "timeout": round(120 + 4 * expected),
            "alone_timeouts": {test: round(60 + 10 * self.cost[test]) for test in tests}}

    def plan(self, name: str) -> list[dict]:
        """quick: outside tests within QUICK_BUDGET, stop at the first failure. targets: every covering target unit
        of mutants still undetected, no early stop. rest: the remaining outside tests of mutants a target detects."""
        quick, targets = self.results("quick"), self.results("targets")
        work = []
        for mutant in self.mutants:
            key = mutant["key"]
            if name == "quick":
                tests = self.quick_tests(mutant)
            elif quick.get(key, {}).get("status") == "invalid" or self.outside_detected(quick.get(key)):
                continue
            elif name == "targets":
                tests = sorted(mutant["inside"], key=lambda unit: (self.cost[unit], unit))
            else:
                tests = self.rest_tests(mutant) if any(self.target_outcome(targets.get(key), mutant)) else []
            if tests:  # an empty list would make pytest collect the whole suite
                work.append(self.item(mutant, tests, name != "targets"))
        return work

    def classify(self) -> list[dict]:
        quick, targets, rest = self.results("quick"), self.results("targets"), self.results("rest")
        records = []
        for mutant in self.mutants:
            key = mutant["key"]
            rows = [quick.get(key), targets.get(key), rest.get(key)]
            record = {"key": key, "inside": mutant["inside"]}
            if any(row and row["status"] == "invalid" for row in rows):
                record["class"] = "invalid"
            elif self.outside_detected(rows[0]) or self.outside_detected(rows[2]):
                first = next(row for row in (rows[0], rows[2]) if self.outside_detected(row))
                failed = sorted(set(first.get("failed", [])) - self.failing) or [
                    test for test, outcome in first.get("alone", {}).items() if outcome == "failed"]
                record.update({"class": "outside", "detector": (failed or ["<collection error>"])[0]})
            elif (self.quick_tests(mutant) and rows[0] is None) or rows[1] is None:
                record["class"] = "pending"
            else:
                detectors, hanging = self.target_outcome(rows[1], mutant)
                if (detectors or hanging) and rows[2] is None and self.rest_tests(mutant):
                    record["class"] = "pending"
                else:
                    record.update({"class": "target_only" if detectors or hanging else "undetected",
                                   "detectors": sorted(detectors), "hanging": sorted(hanging)})
            records.append(record)
        return records


def run_round(audit: Audit, name: str, work: list[dict], base: str) -> None:
    if not work:
        print(f"{name}: nothing to run")
        return
    buckets = balanced(work, lambda item: sum(audit.cost[test] for test in item["tests"]) + 1, audit.layout["workers"])
    sandboxed(audit.layout, name, [{"index": index, "mode": "mutants", "round": name, "base": base, "mutants": bucket,
                                    "out": str(audit.rw / "results" / f"{name}-{index}.jsonl")}
                                   for index, bucket in enumerate(buckets) if bucket], total=len(work))
    rows = audit.results(name)
    print(f"{name}: {len(work)} mutants;", dict(collections.Counter(rows[item["key"]]["status"] for item in work if item["key"] in rows)))


def events(layout: dict, rounds: tuple[str, ...]) -> dict:
    """Outbound attempts the site module and the shims recorded during these rounds' test runs (proofs excluded)."""
    logs = Path(layout["rw"]) / "logs"
    prefixes = tuple(f"{name}-" for name in rounds)
    kinds = collections.Counter(row["kind"] for path in logs.glob("events-*.jsonl") if not path.name.endswith("-proof.jsonl")
                                and path.name.removeprefix("events-").startswith(prefixes) for row in jsonl(path))
    shim_lines = (logs / "shims.tsv").read_text().splitlines() if (logs / "shims.tsv").exists() else []
    shims = collections.Counter(fields[1] for fields in (line.split("\t") for line in shim_lines)
                                if fields[2].startswith(prefixes) and not fields[2].endswith("-proof"))
    return {"recorded_attempts": dict(kinds), "refused_cli_calls": dict(shims)}


def run(args) -> None:
    audit = Audit(load(args.work_dir))
    for name in ("quick", "targets", "rest"):
        run_round(audit, name, audit.plan(name), audit.layout["base"])
    print("classes:", dict(collections.Counter(record["class"] for record in audit.classify())))
    print("outbound attempts, all refused by the sandbox:", events(audit.layout, ("quick", "targets", "rest")))


# ----------------------------------------------------------------------------------------------------- selection

def hitting_set(groups: list[frozenset], cost) -> tuple[set[str], bool]:
    """Lowest-cost set meeting every group: exact branch and bound per component, greedy past NODE_LIMIT."""
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))
    parent: dict[str, str] = {}

    def find(name):
        while parent.setdefault(name, name) != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for group in groups:
        for name in group:
            parent[find(name)] = find(next(iter(group)))
    components = collections.defaultdict(list)
    for group in groups:
        components[find(next(iter(group)))].append(group)
    chosen, exact = set(), True
    for component in components.values():
        greedy, open_groups = set(), list(component)
        while open_groups:
            best = min({name for group in open_groups for name in group},
                       key=lambda name: (cost(name) / sum(name in group for group in open_groups), name))
            greedy.add(best)
            open_groups = [group for group in open_groups if best not in group]
        state = {"cost": sum(map(cost, greedy)), "pick": greedy, "nodes": 0}

        def descend(remaining, picked, total):
            state["nodes"] += 1
            if total >= state["cost"] or state["nodes"] > NODE_LIMIT:
                return
            remaining = [group for group in remaining if not group & picked]
            if not remaining:
                state["cost"], state["pick"] = total, set(picked)
                return
            for name in sorted(min(remaining, key=len), key=lambda name: (cost(name), name)):
                descend(remaining, picked | {name}, total + cost(name))

        descend(component, frozenset(), 0.0)
        exact &= state["nodes"] <= NODE_LIMIT
        chosen |= state["pick"]
    return chosen, exact


def select(args) -> None:
    audit = Audit(load(args.work_dir))
    records = audit.classify()
    pending = [record["key"] for record in records if record["class"] == "pending"]
    if pending:
        sys.exit(f"{len(pending)} mutants have no complete result; rerun `run` first")
    keep = set()
    for spec in args.keep:
        matched = {unit for unit in audit.units if unit == spec or function_id(unit) == spec or unit.startswith(spec + "::")}
        if not matched:
            sys.exit(f"--keep {spec}: no target unit matches")
        keep |= matched
    must = keep | {name for record in records for name in record.get("hanging", ())}
    groups = {frozenset(record["detectors"]) for record in records if record["class"] == "target_only" and record["detectors"]}
    open_groups = [group for group in groups if not group & must]
    open_groups = [group for group in open_groups if not any(other < group for other in open_groups)]
    chosen, exact = hitting_set(open_groups, lambda name: audit.cost[name])
    kept = must | chosen
    removed = sorted(audit.units - kept)
    retained = {}
    for name in removed:
        target_only = [record for record in records if name in record.get("detectors", ())]
        retained[name] = {
            "target_only_mutants_it_detects": len(target_only),
            "now_detected_by": dict(collections.Counter(min(kept & set(record["detectors"]), key=lambda unit: (audit.cost[unit], unit))
                                                        for record in target_only).most_common()),
            "covered_mutants_detected_outside": sum(record["class"] == "outside" and name in record["inside"] for record in records)}
    covered = {name for record in records for name in record["inside"]}
    def seconds(names):
        return round(sum(audit.cost[name] for name in names), 3)

    report = {"granularity": audit.granularity, "exact": exact, "classes": dict(collections.Counter(r["class"] for r in records)),
              "units_before": len(audit.units), "kept": sorted(kept), "removed": removed,
              "seconds_before": seconds(audit.units), "seconds_kept": seconds(kept), "seconds_removed": seconds(removed),
              "kept_for_timeouts": sorted(must - keep), "kept_by_request": sorted(keep),
              "removed_covering_no_mutant": sorted(set(removed) - covered), "retained_by": retained, "records": records}
    write(Path(audit.layout["work"]) / "selection.json", report)
    print(json.dumps({key: report[key] for key in ("granularity", "exact", "classes", "units_before", "seconds_before",
                                                   "seconds_kept", "seconds_removed", "kept_for_timeouts")}, indent=1))
    print(f"kept {len(kept)}, removed {len(removed)} ({len(report['removed_covering_no_mutant'])} of them cover no mutant)")
    for name in removed:
        print("  remove", name, retained[name])


# -------------------------------------------------------------------------------------------- reduced tree checks

def reduced_tree(audit: Audit, patch: Path) -> str:
    """Apply the removal patch on the base commit in every worker clone; identical metadata gives one commit id."""
    environment = {**os.environ, "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}
    commits = set()
    for index in range(audit.layout["workers"]):
        clone = clone_path(audit.layout, index)
        git("reset", "-q", "--hard", audit.layout["base"], cwd=clone)
        subprocess.run([*sandbox.GIT, "-C", str(clone), "apply", "--index", str(patch.resolve())], check=True)
        subprocess.run([*sandbox.GIT, "-C", str(clone), "commit", "-q", "--no-verify", "-m", "test-audit reduced tree"],
                       check=True, env=environment)
        commits.add(git("rev-parse", "HEAD", cwd=clone))
        git("reset", "-q", "--hard", audit.layout["base"], cwd=clone)
    (commit,) = commits
    changed = set(git("diff", "--name-only", audit.layout["base"], commit, cwd=clone_path(audit.layout, 0)).splitlines())
    touched = changed & {mutant["file"] for mutant in audit.mutants}
    if touched:
        sys.exit(f"the patch changes mutated product files {sorted(touched)}; mutant offsets would not apply")
    return commit


def confirm(args) -> None:
    audit = Audit(load(args.work_dir))
    selection = json.loads((Path(audit.layout["work"]) / "selection.json").read_text())
    kept, removed = set(selection["kept"]), set(selection["removed"])
    commit = reduced_tree(audit, Path(args.patch))
    rw = audit.rw
    for path in rw.glob("results/confirm-*.jsonl"):
        path.unlink()  # an earlier patch
    sandboxed(audit.layout, "collect", [{"index": 0, "mode": "pytest", "base": commit, "args": ["tests", "--collect-only", "-q"],
                                         "out": str(rw / "results" / "collect.jsonl"), "summary": str(rw / "results" / "collect.json")}])
    collected = {line.strip() for line in (rw / "results" / "collect.out").read_text().splitlines() if line.startswith("tests/") and "::" in line}
    present = collected | {function_id(node) for node in collected}
    missing, remaining = sorted(kept - present), sorted(removed & present)
    if missing or remaining:
        sys.exit(f"the reduced tree does not match the selection: kept but not collected {missing[:10]}, "
                 f"removed but still collected {remaining[:10]}")
    work = []
    for record in selection["records"]:
        mutant = next(m for m in audit.mutants if m["key"] == record["key"])
        if record["class"] == "outside":
            tests = [record["detector"]] if record["detector"] != "<collection error>" else audit.quick_tests(mutant)[:1]
        elif record["class"] == "target_only":
            tests = audit.ordered(kept & set(record["detectors"])) or audit.ordered(kept & set(record["hanging"]))
        else:
            continue
        work.append(audit.item(mutant, tests, True))
    run_round(audit, "confirm", work, commit)
    results = audit.results("confirm")
    lost, ambiguous = [], []
    for item in work:
        row = results.get(item["key"])
        if row is None or not audit.outside_detected(row):
            (ambiguous if row and "timeout" in row.get("alone", {}).values() else lost).append(item["key"])
    report = {"reduced_commit": commit, "rerun": len(work), "detected": len(work) - len(lost) - len(ambiguous),
              "lost": lost, "ambiguous_timeouts": ambiguous}
    write(Path(audit.layout["work"]) / "confirmation.json", report)
    print(json.dumps(report, indent=1))
    if lost:
        sys.exit(f"{len(lost)} mutants are detected only by removed tests")


def timing(args) -> None:
    audit = Audit(load(args.work_dir))
    commit = reduced_tree(audit, Path(args.patch))
    rw, runs = audit.rw, []
    for number in range(1, args.runs + 1):
        for label, base, index in (("before", audit.layout["base"], 0), ("after", commit, 1)):
            name = f"timing-{label}{number}"
            sandboxed(audit.layout, name, [{"index": index, "mode": "pytest", "base": base,
                                            "args": ["tests", "-n", "4", "--max-worker-restart", "0"],
                                            "out": str(rw / "results" / f"{name}.jsonl"), "summary": str(rw / "results" / f"{name}.json")}])
            cases, _ = read_report(rw / "results" / f"{name}.jsonl")
            outcomes = collections.Counter(case["outcome"] for case in cases.values())
            runs.append({"run": name, **json.loads((rw / "results" / f"{name}.json").read_text()), "cases": len(cases),
                         **outcomes, "case_seconds": round(sum(case["seconds"] for case in cases.values()), 1)})
            print(runs[-1], flush=True)
    mean = {label: round(statistics.mean(row["wall"] for row in runs if row["run"].startswith(f"timing-{label}")), 1)
            for label in ("before", "after")}
    report = {"reduced_commit": commit, "runs": runs, "mean_wall": mean, "difference": round(mean["after"] - mean["before"], 1)}
    write(Path(audit.layout["work"]) / "timing.json", report)
    print(json.dumps({key: report[key] for key in ("mean_wall", "difference")}))


def main(argv=None) -> None:
    if sys.platform != "darwin" or not Path(sandbox.SANDBOX_EXEC).exists():
        sys.exit("test_audit runs only on macOS with /usr/bin/sandbox-exec; nothing was done")
    parser = argparse.ArgumentParser(prog="python -m scripts.test_audit", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("setup", help="work directory, virtualenv, sandbox files, clones, proof")
    command.add_argument("--work-dir")
    command.add_argument("--base", default="HEAD")
    command.add_argument("--workers", type=int, default=4)
    command.add_argument("--tool", action="append", default=[], help="executable copied to the sandbox PATH, e.g. terraform")
    command.set_defaults(handler=setup)
    for name, handler, help_text in (("proof", proof, "isolation proof in every worker"),
                                     ("inventory", inventory, "durations and per-test coverage of the whole suite"),
                                     ("mutants", mutants, "mutants on lines the target tests execute"),
                                     ("run", run, "sandboxed mutant rounds: quick, targets, rest"),
                                     ("select", select, "lowest-time kept set"),
                                     ("confirm", confirm, "rerun detected mutants on the reduced tree"),
                                     ("timing", timing, "interleaved full-suite runs before and after")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--work-dir", required=True)
        command.set_defaults(handler=handler)
        if name == "inventory":
            command.add_argument("--paths", nargs="+", default=["tests"])
        elif name == "mutants":
            command.add_argument("--targets", nargs="+", required=True, help="test files, functions or case ids")
            command.add_argument("--granularity", choices=("case", "function"), default="case")
        elif name == "select":
            command.add_argument("--keep", nargs="+", default=[], help="units kept by judgment")
        elif name in ("confirm", "timing"):
            command.add_argument("--patch", required=True, help="git diff from the base commit to the reduced tree")
            if name == "timing":
                command.add_argument("--runs", type=int, default=2)
    args = parser.parse_args(argv)
    args.handler(args)


if __name__ == "__main__":
    main()
