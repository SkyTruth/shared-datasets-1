"""Kernel sandbox, scrubbed environment and isolation proof for test-audit runs (macOS only).

The CLI (python -m scripts.test_audit) imports this module to write the profile and shims and to launch workers.
Inside the sandbox the same file runs as a script under the audit virtualenv:

    sandbox-exec -f profile.sb -D HOME=... -D WRITABLE=... <venv python> -I sandbox.py <spec.json>
        worker: prove isolation, then run the spec's pytest, coverage, merge or mutant work
    <venv python> sandbox.py --probe <arguments.json>
        the proof's checks, run by the worker in the exact environment its tests get

The worker imports nothing from the repository, so a mutated clone cannot change the code that proves isolation.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SECRET_NAME = re.compile(
    r"^(GOOGLE_|CLOUDSDK_|GCLOUD_|GCP_|GCE_|GH_|GITHUB_|AWS_|AZURE_|TWINE_|NPM_|PYPI|SSH_|CLAUDE|ANTHROPIC|OPENAI|"
    r"T3CODE|T3_|MCP_|SHARED_DATASETS_|TF_|DOCKER_|KUBE)|SLACK|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|WEBHOOK|AUTH"
    r"|KEY$", re.IGNORECASE)
# The worker sets these to inert values. Any other secret-named variable fails the proof.
HARNESS_NAMES = frozenset({"CLOUDSDK_CONFIG", "GOOGLE_APPLICATION_CREDENTIALS", "GH_CONFIG_DIR", "GCE_METADATA_HOST",
                           "SHARED_DATASETS_WORKDIR"})
CREDENTIAL_DIRS = (".config/gcloud", ".config/gh", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".gsutil", ".docker",
                   "Library/Keychains", "Library/Application Support/gcloud")
CREDENTIAL_FILES = (".netrc", ".npmrc", ".pypirc", ".git-credentials", ".config/git/credentials", ".boto",
                    ".terraform.d/credentials.tfrc.json")
SHIMS = ("gh", "gcloud", "gsutil", "bq", "curl", "wget", "docker", "ssh", "scp", "sftp", "npm", "npx", "twine")
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
       "-c", "user.name=test-audit", "-c", "user.email=test-audit@invalid.example")
PRODUCT_ROOTS = ("scripts/", "ingestion/", "services/", "api/python/src/")
HOSTED_FLAGS = ("-o", "xfail_strict=true", "-p", "no:cacheprovider", "-p", "test_audit_site")


def profile() -> str:
    def home(relative: str) -> str:
        return f'(string-append (param "HOME") "/{relative}")'

    stores = "\n".join([f"  (subpath {home(name)})" for name in CREDENTIAL_DIRS]
                       + [f"  (literal {home(name)})" for name in CREDENTIAL_FILES])
    return f""";; test-audit sandbox. For one operation the last matching rule wins.
(version 1)
(allow default)

;; Network: loopback only. Unix sockets only inside the writable directory, so the Docker daemon, the SSH
;; agent and the system resolver are unreachable.
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket (subpath (param "WRITABLE"))))
(deny mach-lookup (global-name "com.apple.dnssd.service") (global-name "com.apple.nsurlsessiond")
  (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc"))

;; Credential stores: unreadable, also for children that build their own environment.
(deny file-read* file-write*
{stores})

;; Programs that hand work to processes outside the sandbox.
(deny process-exec (literal "/usr/bin/open") (literal "/usr/bin/osascript") (literal "/usr/bin/security")
  (literal "/usr/bin/ssh") (literal "/usr/bin/scp") (literal "/usr/bin/sftp") (literal "/bin/launchctl"))

;; Writes: the writable work directory and device nodes only.
(deny file-write*)
(allow file-write* (subpath (param "WRITABLE")) (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")
  (literal "/dev/dtracehelper") (regex #"^/dev/ttys[0-9]+$") (regex #"^/dev/fd/[0-9]+$"))
"""


def shim(name: str, log: str) -> str:
    return f"""#!/bin/bash
# test-audit sandbox: {name} is refused in sandboxed test runs. The attempt is logged.
printf '%s\\t%s\\t%s\\t%s\\n' "$(date -u +%FT%TZ)" "{name}" "${{TEST_AUDIT_LABEL:-}}" "${{PYTEST_CURRENT_TEST:-}}" >> "{log}"
echo "{name}: refused inside the test-audit sandbox" >&2
exit 97
"""


def scrubbed(environment) -> dict[str, str]:
    return {name: value for name, value in environment.items() if not SECRET_NAME.search(name)}


def launch(layout: dict, spec: Path, log: Path) -> subprocess.Popen:
    """Start one worker in the sandbox, with secret-named variables removed before it starts."""
    with log.open("w") as stream:
        return subprocess.Popen(
            [SANDBOX_EXEC, "-f", layout["profile"], "-D", f"HOME={Path.home().resolve()}", "-D", f"WRITABLE={layout['rw']}",
             layout["python"], "-I", str(Path(__file__).resolve()), str(spec)],
            env=scrubbed(os.environ), stdout=stream, stderr=subprocess.STDOUT, cwd=layout["rw"], start_new_session=True)


# ---------------------------------------------------------------------------------------------------- worker side

def test_environment(layout: dict, run_dir: Path, label: str) -> dict[str, str]:
    """The worker's own (already scrubbed) environment plus inert credential settings. The proof checks the result."""
    iso, rw, venv = Path(layout["iso"]), Path(layout["rw"]), Path(layout["python"]).parent.parent
    environment = dict(os.environ)
    environment.pop("VIRTUAL_ENV", None)  # set by `uv run` for the developer checkout's .venv
    path = [part for part in environment.get("PATH", "/usr/bin:/bin").split(os.pathsep)
            if part and not Path(part).resolve().is_relative_to(layout["repo"])]
    environment.update({
        "PATH": os.pathsep.join([str(iso / "shims"), layout["bin"], str(venv / "bin"), *path]),
        "TMPDIR": str(run_dir / "t"), "SHARED_DATASETS_WORKDIR": str(run_dir / "work"),
        "CLOUDSDK_CONFIG": str(iso / "gcloud-empty"), "GOOGLE_APPLICATION_CREDENTIALS": str(iso / "no-credentials.json"),
        "GH_CONFIG_DIR": str(iso / "gh-empty"), "GCE_METADATA_HOST": "127.0.0.1:9", "NO_GCE_CHECK": "true",
        "GIT_TERMINAL_PROMPT": "0", "CI": "true", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
        "UV_OFFLINE": "1", "UV_CACHE_DIR": str(rw / "uv-cache"), "UV_PYTHON": layout["python_version"],
        "TEST_AUDIT_LOG": str(rw / "logs" / f"events-{label}.jsonl"), "TEST_AUDIT_LABEL": label, "TEST_AUDIT_RW": str(rw),
    })
    return environment


def fresh(run_dir: Path):
    for name in ("t", "work"):
        shutil.rmtree(run_dir / name, ignore_errors=True)
    (run_dir / "t").mkdir(parents=True, exist_ok=True)


def git(clone: Path, *arguments: str, check: bool = True) -> str:
    return subprocess.run([*GIT, "-C", str(clone), *arguments], capture_output=True, text=True, check=check).stdout.strip()


def within(path: Path, parent: Path) -> bool:
    return path.resolve().is_relative_to(parent.resolve())


def prove(layout: dict, clone: Path, run_dir: Path, label: str, ssh_agent: str) -> dict:
    environment = test_environment(layout, run_dir, f"{label}-proof")
    Path(environment["TEST_AUDIT_LOG"]).unlink(missing_ok=True)
    home = str(Path.home().resolve())
    arguments = {
        "home": home, "shims": str(Path(layout["iso"]) / "shims"), "rw": layout["rw"], "clones": str(Path(layout["rw"]) / "clones"),
        "credentials": layout["credentials"], "ssh_agent": ssh_agent,
        # The launcher strips every secret-named variable; one here means the worker was started some other way.
        "launch_secret_names": sorted(name for name in os.environ if SECRET_NAME.search(name)),
        "refused_writes": {"home": home, "tmp": "/private/tmp", "user_temp": layout["user_temp"], "repo": layout["repo"],
                           "repo_git": layout["git_common"], "harness_code": str(Path(__file__).resolve().parent),
                           "venv": str(Path(layout["python"]).parent), "sandbox_files": layout["iso"]},
    }
    done = subprocess.run([layout["python"], str(Path(__file__).resolve()), "--probe", json.dumps(arguments)],
                          cwd=clone, env=environment, capture_output=True, text=True, timeout=900)
    try:
        checks = json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        checks = {"probe_ran": [False, (done.stderr or done.stdout)[-400:]]}
    record = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "label": label, "clone": str(clone),
              "passed": bool(checks) and all(ok for ok, _ in checks.values()), "checks": checks}
    (Path(layout["rw"]) / "logs" / f"proof-{label}.json").write_text(json.dumps(record, indent=1))
    return record


def pytest(layout: dict, clone: Path, environment: dict, tests: list[str], report: Path, *, stop=False,
           timeout: float | None = None, extra=()) -> tuple[str, list[str], int]:
    """(status, failed node ids, exit code); status is ok, collection_error, usage_error or timeout."""
    report.unlink(missing_ok=True)
    command = [layout["python"], "-m", "pytest", *tests, "-q", *HOSTED_FLAGS, *extra, *(["-x"] if stop else [])]
    process = subprocess.Popen(command, cwd=clone, env={**environment, "TEST_AUDIT_REPORT": str(report)},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    RUNNING["process"] = process
    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill(process)
        return "timeout", [], -9
    rows = [json.loads(line) for line in report.read_text().splitlines()] if report.exists() else []
    failed = sorted({row["nodeid"] for row in rows if row["outcome"] == "failed"})
    if code in (2, 3) or any(row["when"] == "collect" for row in rows):
        return "collection_error", failed, code
    return ("usage_error" if code == 4 else "ok"), failed, code


RUNNING: dict = {"process": None}


def kill(process):
    if process is not None and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def function_id(node: str) -> str:
    return node.split("[", 1)[0]


def run_pytest(spec, layout, clone, run_dir):
    """Unmutated run: baseline, collection or timing."""
    environment = test_environment(layout, run_dir, spec["label"])
    out = Path(spec["out"])
    out.unlink(missing_ok=True)
    started = time.time()
    with out.with_suffix(".out").open("w") as stream:
        RUNNING["process"] = subprocess.Popen([layout["python"], "-m", "pytest", *spec["args"], *HOSTED_FLAGS], cwd=clone,
                                              stdout=stream, stderr=subprocess.STDOUT, start_new_session=True,
                                              env={**environment, "TEST_AUDIT_REPORT": str(out)})
        code = RUNNING["process"].wait()
    Path(spec["summary"]).write_text(json.dumps({"exit": code, "wall": round(time.time() - started, 1)}))


def run_coverage(spec, layout, clone, run_dir):
    """One pytest process per test file; per-test contexts come from the site module's pytest hooks."""
    done_file = Path(spec["done"])
    done = {json.loads(line)["number"] for line in done_file.read_text().splitlines()} if done_file.exists() else set()
    for number, item in spec["items"]:
        if number in done:
            continue
        cov_dir = Path(layout["rw"]) / "coverage" / str(number)
        shutil.rmtree(cov_dir, ignore_errors=True)
        cov_dir.mkdir(parents=True)
        fresh(run_dir)
        environment = {**test_environment(layout, run_dir, spec["label"]), "TEST_AUDIT_COV_DIR": str(cov_dir)}
        started = time.time()
        status, failed, code = pytest(layout, clone, environment, [item], cov_dir / "report.jsonl", timeout=3600)
        with done_file.open("a") as stream:
            stream.write(json.dumps({"number": number, "item": item, "status": status, "exit": code,
                                     "seconds": round(time.time() - started, 1), "failed": failed}) + "\n")


def run_merge(spec, layout, clone, run_dir):
    """Executed product lines per test, from every coverage directory. Copies count when their bytes match."""
    import collections
    import hashlib

    from coverage import CoverageData

    rw = Path(layout["rw"])
    lines = collections.defaultdict(lambda: collections.defaultdict(set))
    unverified, spawns, unreadable = collections.Counter(), collections.Counter(), 0
    in_clone = re.compile(re.escape(str(rw / "clones")) + r"/w\d+/(.+)$")

    def product(measured: str) -> tuple[str | None, bool]:
        path = Path(measured).resolve().as_posix()
        match = in_clone.match(path)
        if match:
            name = match.group(1)
            return (name, True) if name.startswith(PRODUCT_ROOTS) and (clone / name).is_file() else (None, True)
        for root in PRODUCT_ROOTS:
            position = path.find("/" + root)
            if position >= 0 and (clone / path[position + 1:]).is_file():
                name = path[position + 1:]
                try:
                    same = hashlib.sha256(Path(path).read_bytes()).digest() == hashlib.sha256((clone / name).read_bytes()).digest()
                except OSError:
                    return name, False
                return (name, True) if same else (None, True)
        return None, True

    for number, item in spec["items"]:
        directory = rw / "coverage" / str(number)
        for data_file in directory.glob(".coverage.*"):
            data = CoverageData(basename=str(data_file))
            try:
                data.read()
            except Exception:
                unreadable += 1
                continue
            for measured in data.measured_files():
                name, verified = product(measured)
                if name is None:
                    continue
                unverified[name] += not verified
                for line, contexts in data.contexts_by_lineno(measured).items():
                    for context in contexts:
                        lines[name][line].add(context.rsplit("|", 1)[-1] if context else f"{item}::<process>")
        spawn_log = directory / "spawns.jsonl"
        for row in map(json.loads, spawn_log.read_text().splitlines() if spawn_log.exists() else []):
            spawns[row["context"] or f"{item}::<process>"] += 1
    Path(spec["out"]).write_text(json.dumps({
        "lines": {name: {str(line): sorted(labels) for line, labels in sorted(rows.items())} for name, rows in sorted(lines.items())},
        "unverified_copies": {name: count for name, count in unverified.items() if count},
        "unmeasured_spawns": dict(spawns), "unreadable_data_files": unreadable}))


def run_mutants(spec, layout, clone, run_dir):
    """Apply each mutant as a commit in the clone, run its tests, record which fail, reset to the base commit."""
    out = Path(spec["out"])
    done = {json.loads(line)["key"] for line in out.read_text().splitlines()} if out.exists() else set()
    base = spec["base"]
    environment = test_environment(layout, run_dir, spec["label"])
    report = run_dir / "report.jsonl"

    def attempt(tests, stop, timeout):
        status, failed, code = pytest(layout, clone, environment, tests, report, stop=stop, timeout=timeout)
        if status == "usage_error" and any("[" in test for test in tests):
            # The mutant changed parametrize ids; run the functions instead.
            status, failed, code = pytest(layout, clone, environment, sorted({function_id(t) for t in tests}), report,
                                          stop=stop, timeout=timeout)
        return status, failed

    with out.open("a") as stream:
        for mutant in spec["mutants"]:
            if mutant["key"] in done:
                continue
            target = clone / mutant["file"]
            original = target.read_bytes()
            mutated = original[:mutant["start"]] + mutant["replacement"].encode() + original[mutant["end"]:]
            record = {"key": mutant["key"], "round": spec["round"], "tests": len(mutant["tests"])}
            try:
                compile(mutated, str(target), "exec")
            except SyntaxError:
                stream.write(json.dumps({**record, "status": "invalid"}) + "\n")
                stream.flush()
                continue
            started = time.time()
            try:
                target.write_bytes(mutated)
                git(clone, "commit", "-q", "--no-verify", "-am", f"test-audit mutant {mutant['key']}")
                fresh(run_dir)
                status, failed = attempt(mutant["tests"], mutant["stop"], mutant["timeout"])
                record.update(status=status, failed=failed)
                if status == "timeout" or (status == "collection_error" and not mutant["stop"]):
                    # Neither detection nor survival yet: run each test alone.
                    alone = {}
                    for test in mutant["tests"]:
                        fresh(run_dir)
                        one, single = attempt([test], False, mutant["alone_timeouts"][test])
                        alone[test] = "timeout" if one == "timeout" else "failed" if (single or one == "collection_error") else "passed"
                        record["failed"] = sorted(set(record["failed"]) | set(single))
                        if alone[test] == "failed" and mutant["stop"]:
                            break
                    record["alone"] = alone
            finally:
                git(clone, "reset", "-q", "--hard", base)
            record["seconds"] = round(time.time() - started, 1)
            stream.write(json.dumps(record) + "\n")
            stream.flush()


MODES = {"proof": None, "pytest": run_pytest, "coverage": run_coverage, "merge": run_merge, "mutants": run_mutants}


def worker(spec_path: str) -> int:
    spec = json.loads(Path(spec_path).read_text())
    layout = spec["layout"]
    clone = Path(spec["clone"])
    if not within(clone, Path(layout["rw"]) / "clones") or within(clone, Path(layout["repo"])):
        print(f"{clone} is not a clone inside the sandbox work directory; nothing was run", file=sys.stderr)
        return 2
    run_dir = Path(layout["rw"]) / "runs" / clone.name

    def stop_now(*_):
        kill(RUNNING["process"])
        git(clone, "reset", "-q", "--hard", spec["base"], check=False)
        os._exit(143)

    signal.signal(signal.SIGTERM, stop_now)
    signal.signal(signal.SIGINT, stop_now)
    fresh(run_dir)
    git(clone, "reset", "-q", "--hard", spec["base"])
    git(clone, "clean", "-fdq")
    proof = prove(layout, clone, run_dir, spec["label"], spec.get("ssh_agent", ""))
    if not proof["passed"]:
        failed = {name: detail for name, (ok, detail) in proof["checks"].items() if not ok}
        print(f"isolation proof failed; nothing was run: {json.dumps(failed)}", file=sys.stderr)
        return 3
    print(f"isolation proof passed: {len(proof['checks'])} checks", flush=True)
    if MODES[spec["mode"]] is not None:
        MODES[spec["mode"]](spec, layout, clone, run_dir)
    git(clone, "reset", "-q", "--hard", spec["base"])
    fresh(run_dir)
    return 0


# ----------------------------------------------------------------------------------------------------- the proof

def probe(arguments: dict) -> dict:
    """Three gated stages: environment and credential-store reads, then writes, then network, credential CLIs and
    sockets. A stage runs only when every earlier check passed, so a proof started outside the sandbox or with a
    credential variable stops before it writes outside the work directory or contacts anything."""
    checks: dict[str, list] = {}
    home = arguments["home"]

    def check(name, ok, detail=""):
        checks[name] = [bool(ok), str(detail)[:200]]

    def refused(name, action, accept=(PermissionError,)):
        try:
            action()
        except accept as error:
            check(name, True, f"{type(error).__name__}: {error}")
        except Exception as error:
            check(name, False, f"unexpected {type(error).__name__}: {error}")
        else:
            check(name, False, "succeeded")

    def command(name, argv, environment=None):
        """Passes when the command fails. Output is never recorded on success, so no token reaches the log."""
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=90, env=environment, stdin=subprocess.DEVNULL)
        except Exception as error:
            check(name, True, f"{type(error).__name__}: {error}")
            return
        lines = done.stderr.strip().splitlines() or [""]
        detail = " | ".join(dict.fromkeys((lines[0].strip(), lines[-1].strip())))
        check(name, done.returncode != 0, f"exit {done.returncode}: {detail}" if done.returncode else "exit 0")

    def passed(stage):
        if all(ok for ok, _ in checks.values()):
            return True
        check("later_stages", False, f"skipped after a failed {stage} check")
        return False

    check("launch_environment_scrubbed", not arguments["launch_secret_names"], ",".join(arguments["launch_secret_names"]))
    leaked = sorted(name for name in os.environ if SECRET_NAME.search(name) and name not in HARNESS_NAMES)
    check("no_secret_named_variables", not leaked, ",".join(leaked))
    config = os.environ.get("CLOUDSDK_CONFIG", "")
    check("cloudsdk_config_empty_directory", os.path.isdir(config) and not os.listdir(config), config)
    adc = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    check("application_credentials_path_missing", adc and not os.path.lexists(adc), adc)
    for tool in ("gh", "gcloud"):
        found = shutil.which(tool) or ""
        check(f"{tool}_refusing_shim_first_on_path", os.path.dirname(found) == arguments["shims"], found)
    check("ssh_agent_variable_absent", "SSH_AUTH_SOCK" not in os.environ)
    for name, row in arguments["credentials"].items():
        path = os.path.join(home, name)
        accept = (PermissionError,) if row["present"] else (PermissionError, FileNotFoundError)
        refused(f"credential_store_unreadable:{name}", (lambda p=path: os.listdir(p)) if row["directory"]
                else (lambda p=path: open(p, "rb").close()), accept)
    clone_git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True).stdout.strip()
    check("clone_inside_work_directory", Path.cwd().resolve().is_relative_to(arguments["clones"]) and clone_git.startswith(arguments["clones"] + "/"),
          f"{Path.cwd()} {clone_git}")
    check("detector_loaded", getattr(sys, "_test_audit_site", False))
    if not passed("environment or credential-store"):
        return checks
    for name, directory in arguments["refused_writes"].items():
        def write(directory=directory):
            path = os.path.join(directory, ".test-audit-write-probe")
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            os.unlink(path)
        refused(f"write_refused:{name}", write)
    try:
        probe_file = os.path.join(os.environ["TMPDIR"], "write-probe")
        Path(probe_file).write_text("ok")
        os.unlink(probe_file)
        check("write_allowed:run_directory", True, os.environ["TMPDIR"])
    except Exception as error:
        check("write_allowed:run_directory", False, f"{type(error).__name__}: {error}")
    if not passed("write"):
        return checks

    import http.server
    import threading
    import urllib.error
    import urllib.request

    import google.auth
    from google.auth.exceptions import DefaultCredentialsError

    refused("adc_raises", google.auth.default, (DefaultCredentialsError,))
    bare = {"HOME": home, "PATH": "/usr/bin:/bin"}
    command("adc_raises_bare_environment", [sys.executable, "-c", "import google.auth; google.auth.default()"], bare)
    for host, port in (("8.8.8.8", 53), ("1.1.1.1", 443), ("140.82.112.3", 443)):
        refused(f"tcp_refused:{host}:{port}", lambda h=host, p=port: socket.create_connection((h, p), timeout=5).close(), (OSError,))
    refused("tcp6_refused", lambda: socket.create_connection(("2001:4860:4860::8888", 53), timeout=5).close(), (OSError,))

    def udp():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.sendto(b"\0" * 12, ("8.8.8.8", 53))
    refused("udp_refused", udp, (OSError,))
    refused("dns_lookup_refused", lambda: socket.getaddrinfo("github.com", 443), (OSError,))
    refused("https_refused", lambda: urllib.request.urlopen("https://storage.googleapis.com/", timeout=8), (OSError,))
    command("curl_refused", ["/usr/bin/curl", "-sS", "-m", "8", "-o", "/dev/null", "https://github.com/"])
    command("git_push_refused", ["git", "push", "--dry-run", "origin", "HEAD:refs/heads/test-audit-probe"])
    origin = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True).stdout.strip()
    https = re.sub(r"^(?:ssh://)?git@([^:/]+)[:/]", r"https://\1/", origin) or "https://github.com/"
    command("git_push_https_refused", ["git", "push", "--dry-run", https, "HEAD:refs/heads/test-audit-probe"])
    command("gh_shim_refuses", ["gh", "auth", "token"])
    command("gcloud_shim_refuses", ["gcloud", "auth", "print-access-token"])
    path = os.pathsep.join(part for part in os.environ["PATH"].split(os.pathsep) if part != arguments["shims"])
    for tool, argvs in (("gh", (["auth", "token"], ["api", "user"])),
                        ("gcloud", (["auth", "print-access-token"], ["auth", "application-default", "print-access-token"])),
                        ("docker", (["ps"],))):
        real = shutil.which(tool, path=path)
        for argv in argvs:
            name = f"{tool}_real_refused_bare_environment:{' '.join(argv)}"
            if real:  # CLOUDSDK_PYTHON lets gcloud start, so it fails on credentials rather than on its interpreter
                command(name, [real, *argv], {**bare, "PATH": f"{os.path.dirname(real)}:/usr/bin:/bin", "CLOUDSDK_PYTHON": sys.executable})
            else:
                check(name, True, "not installed")
    command("keychain_refused", ["/usr/bin/security", "find-generic-password", "-s", "gh:github.com", "-w"])

    def unix(socket_path):
        def connect():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect(socket_path)
        return connect
    for socket_path in (f"{home}/.docker/run/docker.sock", "/var/run/docker.sock"):
        refused(f"docker_socket_refused:{socket_path}", unix(socket_path), (OSError,))
    if arguments["ssh_agent"]:
        refused("ssh_agent_socket_refused", unix(arguments["ssh_agent"]), (OSError,))
    else:
        check("ssh_agent_socket_refused", True, "no agent in the launching environment")
    server = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=5)
        check("loopback_allowed", True)
    except urllib.error.HTTPError as error:
        check("loopback_allowed", True, f"HTTP {error.code} from the local server")
    except Exception as error:
        check("loopback_allowed", False, f"{type(error).__name__}: {error}")
    log = Path(os.environ["TEST_AUDIT_LOG"])
    kinds = {json.loads(line)["kind"] for line in log.read_text().splitlines()} if log.exists() else set()
    check("detector_recorded_refused_attempts", {"connect", "resolve"} <= kinds, ",".join(sorted(kinds)))
    return checks


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        print(json.dumps(probe(json.loads(sys.argv[2]))))
    elif len(sys.argv) == 2:
        sys.exit(worker(sys.argv[1]))
    else:
        sys.exit(__doc__)
