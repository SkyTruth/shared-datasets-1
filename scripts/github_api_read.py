"""Bounded retries for read-only GitHub CLI transport failures.

Consumers still parse and validate every successful response. Failed commands,
including partial pagination output, never supply evidence. Writes do not use
this helper; authorization, rate limits and unknown CLI errors fail immediately.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time


HTTP_ERROR = re.compile(rb"gh: (?:[^\r\n]+ \(HTTP ([0-9]{3})\)|HTTP ([0-9]{3}))")
TRANSIENT_STATUSES = {500, 502, 503, 504}
CONNECTION_ERROR = (
    b"error connecting to api.github.com\n"
    b"check your internet connection or https://githubstatus.com"
)
READ_TIMEOUT_SECONDS = 60
# The 502s observed in safety run 48105391736 each took about 10 s to return,
# so four attempts span about 90 s. That job allows 10 minutes and a normal run
# uses about 6.5, which bounds how far this schedule can stretch.
RETRY_DELAYS_SECONDS = (5, 15, 30)
STDERR_LOG_LIMIT = 500


def stderr_summary(stderr: bytes) -> str:
    """One bounded log line: collapsed whitespace cannot start a workflow command."""
    return " ".join(stderr.decode(errors="replace").split())[:STDERR_LOG_LIMIT] or "no error output"


def read(path: str, *, paginate: bool = False) -> bytes:
    command = ["gh", "api", "--method", "GET"]
    if paginate:
        command += ["--paginate", "--slurp"]
    command.append(path)
    attempts = len(RETRY_DELAYS_SECONDS) + 1
    for attempt, delay in enumerate((*RETRY_DELAYS_SECONDS, None), 1):
        try:
            return subprocess.check_output(command, stderr=subprocess.PIPE, timeout=READ_TIMEOUT_SECONDS)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            detail = ""
            if isinstance(error, subprocess.TimeoutExpired):
                reason, transient = "read timeout", True
            else:
                stderr = (error.stderr or b"").strip()
                match = HTTP_ERROR.fullmatch(stderr)
                status = int(match[1] or match[2]) if match else None
                reason = f"HTTP {status}" if status else "GitHub CLI error"
                transient = status in TRANSIENT_STATUSES or stderr == CONNECTION_ERROR
                if stderr == CONNECTION_ERROR:
                    reason = "connection failure"
                if not transient:
                    detail = ": " + stderr_summary(stderr)
            diagnostic = f"GitHub GET {path}: attempt {attempt}/{attempts} failed ({reason})"
            if not transient or delay is None:
                print(diagnostic + "; giving up" + detail, file=sys.stderr)
                raise
            print(diagnostic + f"; retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)
