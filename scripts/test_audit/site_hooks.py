"""Copied into the audit virtualenv as test_audit_site.py and imported by a .pth file, so every interpreter in a
sandboxed run, children included, loads it. Each part is off unless its variable is set.

TEST_AUDIT_LOG      record attempts to leave the machine: non-loopback connects and name lookups, credential
                    CLIs and remote git commands, opens of credential stores. The sandbox refuses them; this
                    module only records them.
TEST_AUDIT_COV_DIR  line coverage of product code into that directory. Children inherit the running test through
                    TEST_AUDIT_CONTEXT; Python children started with an explicit environment that drops the
                    variable are recorded in spawns.jsonl because their lines go unmeasured.
TEST_AUDIT_REPORT   as a pytest plugin (-p test_audit_site): one JSON line per test phase and per failed
                    collection, written by the controlling process only.
"""
import os
import sys

_LOG = os.environ.get("TEST_AUDIT_LOG")
_COV_DIR = os.environ.get("TEST_AUDIT_COV_DIR")
_REPORT = os.environ.get("TEST_AUDIT_REPORT")
_LOOPBACK = ("127.", "localhost", "::1", "0.0.0.0", "::")
_TOOLS = {"gh", "gcloud", "gsutil", "bq", "curl", "wget", "docker", "ssh", "scp", "sftp", "security", "open",
          "osascript", "npm", "npx", "twine"}
_GIT_REMOTE = {"push", "fetch", "pull", "clone", "ls-remote", "remote"}
_HOME = os.path.expanduser("~") + "/"
_CREDENTIALS = tuple(_HOME + name for name in (
    ".config/gcloud", ".config/gh", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".gsutil", ".docker",
    "Library/Keychains", "Library/Application Support/gcloud", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".config/git/credentials", ".boto", ".terraform.d/credentials.tfrc.json"))


def _append(path, record):
    try:
        import json
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(descriptor, (json.dumps(record) + "\n").encode())
        finally:
            os.close(descriptor)
    except Exception:
        pass


def _text(value):
    return os.fsdecode(value) if isinstance(value, (bytes, os.PathLike)) else str(value)


def _event(kind, detail):
    import time
    _append(_LOG, {"time": round(time.time(), 3), "pid": os.getpid(), "label": os.environ.get("TEST_AUDIT_LABEL"),
                   "test": os.environ.get("PYTEST_CURRENT_TEST"), "kind": kind, "detail": detail})


def _audit(event, arguments):
    if event == "open":
        if _LOG and isinstance(arguments[0], (str, bytes, os.PathLike)) and _text(arguments[0]).startswith(_CREDENTIALS):
            _event("credential_open", {"path": _text(arguments[0])[:200]})
    elif event == "socket.connect" and _LOG:
        address = arguments[1]
        if isinstance(address, tuple) and not str(address[0]).startswith(_LOOPBACK):
            _event("connect", {"address": [str(address[0]), address[1]]})
        elif isinstance(address, (str, bytes)) and not _text(address).startswith(os.environ.get("TEST_AUDIT_RW", "\0")):
            _event("unix_socket", {"path": _text(address)[:200]})
    elif event == "socket.getaddrinfo" and _LOG:
        host = _text(arguments[0]) if arguments[0] else ""
        if host and not host.startswith(_LOOPBACK):
            _event("resolve", {"host": host, "port": arguments[1]})
    elif event == "subprocess.Popen":
        argv = arguments[1]
        words = [_text(word) for word in ([argv] if isinstance(argv, (str, bytes)) else list(argv or []))[:12]]
        if not words:
            return
        tool = os.path.basename(words[0])
        if _LOG and (tool in _TOOLS or (tool == "git" and _GIT_REMOTE.intersection(words[1:6]))):
            _event("spawn", {"argv": [word[:200] for word in words]})
        environment = arguments[3]
        if (_COV_DIR and environment is not None and ("python" in tool or tool == "uv")
                and environment.get("TEST_AUDIT_COV_DIR") != _COV_DIR):
            _append(os.path.join(_COV_DIR, "spawns.jsonl"),
                    {"context": os.environ.get("TEST_AUDIT_CONTEXT", ""), "argv": [word[:160] for word in words[:6]]})


def _start_coverage():
    try:
        import atexit
        import coverage
        measured = coverage.Coverage(
            data_file=os.path.join(_COV_DIR, ".coverage"), data_suffix=True, config_file=False, messages=False,
            include=["*/scripts/*", "*/ingestion/*", "*/services/*", "*/api/python/src/*"],
            context=os.environ.get("TEST_AUDIT_CONTEXT") or None)
        measured.set_option("run:core", "ctrace")
        measured.set_option("run:sigterm", True)
        measured.set_option("run:disable_warnings", ["no-data-collected", "module-not-measured", "couldnt-parse"])
        measured.start()
        sys._test_audit_cov = measured

        def save():
            try:
                measured.stop()
                measured.save()
            except Exception as error:
                _append(os.path.join(_COV_DIR, "errors.jsonl"), {"pid": os.getpid(), "error": repr(error)[:300]})

        atexit.register(save)
    except Exception as error:
        _append(os.path.join(_COV_DIR, "errors.jsonl"), {"pid": os.getpid(), "error": repr(error)[:300]})


def pytest_runtest_logstart(nodeid, location):
    os.environ["TEST_AUDIT_CONTEXT"] = nodeid
    if getattr(sys, "_test_audit_cov", None) is not None:
        sys._test_audit_cov.switch_context(nodeid)


def pytest_runtest_logfinish(nodeid, location):
    os.environ.pop("TEST_AUDIT_CONTEXT", None)
    if getattr(sys, "_test_audit_cov", None) is not None:
        sys._test_audit_cov.switch_context("")


def pytest_runtest_logreport(report):
    if _REPORT and not os.environ.get("PYTEST_XDIST_WORKER"):
        _append(_REPORT, {"nodeid": report.nodeid, "when": report.when, "outcome": report.outcome,
                          "duration": round(report.duration, 4)})


def pytest_collectreport(report):
    if _REPORT and report.failed and not os.environ.get("PYTEST_XDIST_WORKER"):
        _append(_REPORT, {"nodeid": report.nodeid, "when": "collect", "outcome": "failed", "duration": 0.0})


if not getattr(sys, "_test_audit_site", False):
    sys._test_audit_site = True
    if _LOG or _COV_DIR:
        sys.addaudithook(_audit)
    if _COV_DIR:
        _start_coverage()
