"""Execute generated code without importing it into the harness process."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from core import ExecutionRequest, ExecutionResult, ExecutionStatus, Outcome

_RUNNER = r"""
import contextlib
import io
import json
from pathlib import Path

request = json.loads(input())
captured = io.StringIO()

try:
    source = Path("candidate.py").read_text(encoding="utf-8")
    code = compile(source, "candidate.py", "exec")
except (SyntaxError, UnicodeError) as error:
    print(json.dumps({"status": "syntax_error", "detail": str(error)}))
    raise SystemExit

namespace = {"__name__": "candidate"}
try:
    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
        exec(code, namespace)
except BaseException as error:
    print(json.dumps({
        "status": "runtime_error",
        "detail": f"{type(error).__name__}: {error}",
    }))
    raise SystemExit

function = namespace.get(request["entrypoint"])
if not callable(function):
    print(json.dumps({
        "status": "invalid_interface",
        "detail": f"{request['entrypoint']} is not callable",
    }))
    raise SystemExit

outcomes = []
for invocation in request["invocations"]:
    try:
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            actual = function(*invocation["arguments"])
        json.dumps(actual)
        outcomes.append({"name": invocation["name"], "actual": actual, "error": None})
    except BaseException as error:
        outcomes.append({
            "name": invocation["name"],
            "actual": None,
            "error": f"{type(error).__name__}: {error}",
        })

print(json.dumps({
    "status": "completed",
    "outcomes": outcomes,
    "detail": captured.getvalue()[-2000:],
}))
"""


def execute(request: ExecutionRequest) -> ExecutionResult:
    started = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="candidate-execution-") as directory:
        root = Path(directory)
        (root / "candidate.py").write_text(request.candidate.source, encoding="utf-8")
        payload = json.dumps(
            {
                "entrypoint": request.entrypoint,
                "invocations": [
                    {"name": item.name, "arguments": item.arguments}
                    for item in request.invocations
                ],
            }
        ).encode()

        process = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _RUNNER],
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            stdout, stderr = process.communicate(payload, timeout=request.timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return ExecutionResult(
                ExecutionStatus.TIMEOUT,
                (),
                time.monotonic() - started,
                f"Execution exceeded {request.timeout_seconds:.1f} seconds",
            )

    duration = time.monotonic() - started
    try:
        response = json.loads(stdout.decode("utf-8", errors="replace"))
        status = ExecutionStatus(response["status"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        detail = (stderr or stdout).decode("utf-8", errors="replace")[-2_000:]
        return ExecutionResult(
            ExecutionStatus.RUNTIME_ERROR,
            (),
            duration,
            detail.strip() or "The worker returned no structured result",
        )

    outcomes = tuple(
        Outcome(item["name"], item.get("actual"), item.get("error"))
        for item in response.get("outcomes", ())
    )
    return ExecutionResult(
        status,
        outcomes,
        duration,
        str(response.get("detail", "")),
    )
