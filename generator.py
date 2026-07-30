"""The one generation effect: a complete module in, a complete module out."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from core import CandidateCode, GenerationRequest

_SCHEMA = {
    "type": "object",
    "properties": {"source": {"type": "string"}},
    "required": ["source"],
    "additionalProperties": False,
}


def generate(request: GenerationRequest) -> CandidateCode:
    prompt = _prompt(request)

    with tempfile.TemporaryDirectory(prefix="code-generation-") as directory:
        root = Path(directory)
        schema_path = root / "schema.json"
        response_path = root / "response.json"
        schema_path.write_text(json.dumps(_SCHEMA), encoding="utf-8")

        command = [
            _codex_executable(),
            "exec",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(response_path),
            "-",
        ]
        # LLM handoff: stdin is built exclusively from GenerationRequest, so this
        # Codex session receives the public specification but no private samples.
        completed = subprocess.run(
            command,
            cwd=root,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=180,
            check=False,
        )
        if completed.returncode:
            detail = (completed.stderr or completed.stdout)[-2_000:]
            raise RuntimeError(f"Codex generation failed: {detail.strip()}")

        try:
            # The LLM response crosses back as one schema-constrained source value.
            payload = json.loads(response_path.read_text(encoding="utf-8"))
            source = payload["source"]
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise RuntimeError("Codex returned an invalid structured response") from error

        if not isinstance(source, str) or not source.strip():
            raise RuntimeError("Codex returned empty source")
        return CandidateCode(source)


def _prompt(request: GenerationRequest) -> str:
    samples = "\n".join(
        f"- {request.entrypoint}{sample.arguments!r} -> {sample.expected!r}"
        for sample in request.public_samples
    )
    return "\n\n".join(
        (
            "Write one complete Python module for this task.",
            request.statement,
            f"Required callable: {request.entrypoint}",
            f"Public input/output samples:\n{samples}",
            (
                "Return the complete module in the requested `source` field. "
                "Do not use tools or modify files."
            ),
        )
    )


def _codex_executable() -> str:
    names = ("codex.cmd",) if os.name == "nt" else ("codex",)
    for name in names:
        if executable := shutil.which(name):
            return executable
    raise RuntimeError("Codex CLI is not installed or not on PATH")
