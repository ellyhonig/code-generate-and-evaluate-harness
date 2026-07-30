"""Deterministic admission first; model judgment only after the gate passes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import (
    CandidateCode,
    Evaluation,
    ExecutionResult,
    ExecutionStatus,
    GateResult,
    JudgeReview,
    MetricScore,
    Outcome,
    Problem,
    Sample,
    SampleCheck,
)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
XAI_API_KEY = os.getenv("XAI_API_KEY", "")

RUBRIC = {
    "correctness": 0.50,
    "robustness": 0.20,
    "specification_adherence": 0.15,
    "clarity": 0.10,
    "efficiency": 0.05,
}
_REVIEW_FAILURES = (
    OSError,
    RuntimeError,
    subprocess.SubprocessError,
    KeyError,
    IndexError,
    TypeError,
    ValueError,
    StopIteration,
)

_METRIC_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "number", "minimum": 0, "maximum": 10},
        "rationale": {"type": "string"},
    },
    "required": ["score", "rationale"],
    "additionalProperties": False,
}
_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        **{name: _METRIC_SCHEMA for name in RUBRIC},
        "summary": {"type": "string"},
    },
    "required": [*RUBRIC, "summary"],
    "additionalProperties": False,
}


def deterministic_gate(problem: Problem, execution: ExecutionResult) -> GateResult:
    if execution.status is not ExecutionStatus.COMPLETED:
        return GateResult(
            accepted=False,
            reason=f"execution ended with {execution.status.value}",
            public_passed=0,
            public_total=len(problem.public_samples),
            private_passed=0,
            private_total=len(problem.private_samples),
            checks=(),
        )

    actual_by_name = {outcome.name: outcome for outcome in execution.outcomes}
    checks = (
        *_checks(problem.public_samples, "public", actual_by_name),
        *_checks(problem.private_samples, "private", actual_by_name),
    )
    public = tuple(check for check in checks if check.visibility == "public")
    private = tuple(check for check in checks if check.visibility == "private")
    public_passed = sum(check.passed for check in public)
    private_passed = sum(check.passed for check in private)
    accepted = all(check.passed for check in checks) and bool(checks)
    reason = (
        "all public and private samples passed"
        if accepted
        else (
            f"public {public_passed}/{len(public)}; "
            f"private {private_passed}/{len(private)}"
        )
    )
    return GateResult(
        accepted,
        reason,
        public_passed,
        len(public),
        private_passed,
        len(private),
        checks,
    )


def review_candidate(
    problem: Problem,
    candidate: CandidateCode,
    gate: GateResult,
) -> Evaluation:
    if not gate.accepted:
        raise ValueError("Model review requires a passing deterministic gate")

    # This is the deliberate post-gate disclosure. Each reviewer receives the
    # task, candidate source, rubric, and both public and private observations.
    prompt = _review_prompt(problem, candidate, gate)
    # Every LLM receives the same immutable prompt; provider differences cannot
    # silently change what evidence is available to a reviewer.
    reviewers: tuple[Callable[[str], JudgeReview], ...] = (
        _codex_oauth_review,
        _openai_review,
        _anthropic_review,
        _xai_review,
    )
    reviews = tuple(reviewer(prompt) for reviewer in reviewers)
    available = tuple(
        review.weighted_score
        for review in reviews
        if review.weighted_score is not None
    )
    panel_score = sum(available) / len(available) if available else None
    return Evaluation(gate, reviews, panel_score)


def rejected(gate: GateResult) -> Evaluation:
    return Evaluation(gate, (), None)


def _checks(
    samples: tuple[Sample, ...],
    visibility: str,
    actual_by_name: dict[str, Outcome],
) -> tuple[SampleCheck, ...]:
    checks = []
    for sample in samples:
        outcome = actual_by_name.get(sample.name)
        actual = getattr(outcome, "actual", None)
        error = getattr(outcome, "error", "No outcome returned")
        checks.append(
            SampleCheck(
                sample.name,
                visibility,
                sample.expected,
                actual,
                error,
                outcome is not None and error is None and actual == sample.expected,
            )
        )
    return tuple(checks)


def _review_prompt(
    problem: Problem,
    candidate: CandidateCode,
    gate: GateResult,
) -> str:
    observations = "\n".join(
        (
            f"- [{check.visibility}] {check.name}: "
            f"expected {check.expected!r}, observed {check.actual!r}"
        )
        for check in gate.checks
    )
    weights = ", ".join(f"{name}={weight:.0%}" for name, weight in RUBRIC.items())
    return "\n\n".join(
        (
            "Review this Python implementation as an engineering artifact.",
            (
                "It has already passed every supplied public and private sample. "
                "Do not propose repairs."
            ),
            f"Task:\n{problem.statement}",
            f"Observed behavior:\n{observations}",
            f"Candidate module:\n{candidate.source}",
            (
                f"Score each metric from 0 to 10: {weights}. "
                "Correctness should consider behavior beyond the supplied samples. "
                "Return only the requested JSON object."
            ),
        )
    )


def _codex_oauth_review(prompt: str) -> JudgeReview:
    try:
        with tempfile.TemporaryDirectory(prefix="code-review-") as directory:
            root = Path(directory)
            schema_path = root / "schema.json"
            response_path = root / "response.json"
            schema_path.write_text(json.dumps(_REVIEW_SCHEMA), encoding="utf-8")

            # LLM handoff (OAuth): the complete review prompt is sent on stdin;
            # structured output returns through the schema-constrained file.
            completed = subprocess.run(
                [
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
                ],
                cwd=root,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=180,
                check=False,
            )
            if completed.returncode:
                detail = (completed.stderr or completed.stdout)[-2_000:]
                raise RuntimeError(f"Codex review failed: {detail.strip()}")
            return _parse_review(
                "Codex OAuth",
                response_path.read_text(encoding="utf-8"),
            )
    except _REVIEW_FAILURES as error:
        return _unavailable("Codex OAuth", f"Unavailable: {error}")


def _openai_review(prompt: str) -> JudgeReview:
    if not OPENAI_API_KEY:
        return _unavailable("OpenAI API", "Not configured")
    return _chat_completion_review(
        provider="OpenAI API",
        url="https://api.openai.com/v1/chat/completions",
        model="gpt-5.6-terra",
        api_key=OPENAI_API_KEY,
        prompt=prompt,
    )


def _xai_review(prompt: str) -> JudgeReview:
    if not XAI_API_KEY:
        return _unavailable("xAI API", "Not configured")
    return _chat_completion_review(
        provider="xAI API",
        url="https://api.x.ai/v1/chat/completions",
        model="grok-4.5",
        api_key=XAI_API_KEY,
        prompt=prompt,
    )


def _anthropic_review(prompt: str) -> JudgeReview:
    if not ANTHROPIC_API_KEY:
        return _unavailable("Anthropic API", "Not configured")
    try:
        # LLM handoff (Anthropic API): prompt is the sole user message.
        response = _post_json(
            "https://api.anthropic.com/v1/messages",
            {
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
            },
            {
                "model": "claude-sonnet-5",
                "max_tokens": 1_500,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        text = next(
            block["text"]
            for block in response["content"]
            if block.get("type") == "text"
        )
        return _parse_review("Anthropic API", text)
    except _REVIEW_FAILURES as error:
        return _unavailable("Anthropic API", f"Unavailable: {error}")


def _chat_completion_review(
    provider: str,
    url: str,
    model: str,
    api_key: str,
    prompt: str,
) -> JudgeReview:
    try:
        # LLM handoff (OpenAI-compatible API): prompt is the sole user message;
        # the common schema keeps all provider responses structurally identical.
        response = _post_json(
            url,
            {"Authorization": f"Bearer {api_key}"},
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "code_review",
                        "strict": True,
                        "schema": _REVIEW_SCHEMA,
                    },
                },
            },
        )
        text = response["choices"][0]["message"]["content"]
        return _parse_review(provider, text)
    except _REVIEW_FAILURES as error:
        return _unavailable(provider, f"Unavailable: {error}")


def _post_json(
    url: str,
    headers: dict[str, str],
    body: dict[str, object],
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[-500:]
        raise RuntimeError(f"HTTP {error.code}: {detail}") from error


def _parse_review(provider: str, text: str) -> JudgeReview:
    payload = json.loads(text.strip().removeprefix("```json").removesuffix("```"))
    metrics = []
    for name in RUBRIC:
        item = payload[name]
        score = float(item["score"])
        if not 0 <= score <= 10:
            raise ValueError(f"{name} score is outside 0..10")
        metrics.append(MetricScore(name, score, str(item["rationale"])))
    weighted = sum(metric.score * RUBRIC[metric.name] for metric in metrics)
    return JudgeReview(provider, tuple(metrics), weighted, str(payload["summary"]))


def _unavailable(provider: str, summary: str) -> JudgeReview:
    return JudgeReview(provider, (), None, summary)


def _codex_executable() -> str:
    names = ("codex.cmd",) if os.name == "nt" else ("codex",)
    for name in names:
        if executable := shutil.which(name):
            return executable
    raise RuntimeError("Codex CLI is not installed or not on PATH")
