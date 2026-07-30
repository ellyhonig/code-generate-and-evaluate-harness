"""Immutable values and pure transitions for the harness."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TypeAlias


@dataclass(frozen=True)
class Sample:
    name: str
    arguments: tuple[object, ...]
    expected: object


@dataclass(frozen=True)
class Problem:
    statement: str
    entrypoint: str
    public_samples: tuple[Sample, ...]
    private_samples: tuple[Sample, ...]
    timeout_seconds: float = 3.0


@dataclass(frozen=True)
class GenerationRequest:
    statement: str
    entrypoint: str
    public_samples: tuple[Sample, ...]


@dataclass(frozen=True)
class CandidateCode:
    source: str


@dataclass(frozen=True)
class Invocation:
    name: str
    arguments: tuple[object, ...]


@dataclass(frozen=True)
class ExecutionRequest:
    entrypoint: str
    candidate: CandidateCode
    invocations: tuple[Invocation, ...]
    timeout_seconds: float


class ExecutionStatus(StrEnum):
    COMPLETED = "completed"
    SYNTAX_ERROR = "syntax_error"
    INVALID_INTERFACE = "invalid_interface"
    RUNTIME_ERROR = "runtime_error"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class Outcome:
    name: str
    actual: object | None
    error: str | None


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    outcomes: tuple[Outcome, ...]
    duration_seconds: float
    detail: str = ""


@dataclass(frozen=True)
class SampleCheck:
    name: str
    visibility: str
    expected: object
    actual: object | None
    error: str | None
    passed: bool


@dataclass(frozen=True)
class GateResult:
    accepted: bool
    reason: str
    public_passed: int
    public_total: int
    private_passed: int
    private_total: int
    checks: tuple[SampleCheck, ...]


@dataclass(frozen=True)
class MetricScore:
    name: str
    score: float
    rationale: str


@dataclass(frozen=True)
class JudgeReview:
    provider: str
    metrics: tuple[MetricScore, ...]
    weighted_score: float | None
    summary: str


@dataclass(frozen=True)
class Evaluation:
    gate: GateResult
    reviews: tuple[JudgeReview, ...]
    panel_score: float | None


@dataclass(frozen=True)
class Generating:
    problem: Problem


@dataclass(frozen=True)
class Executing:
    problem: Problem
    candidate: CandidateCode


@dataclass(frozen=True)
class Evaluating:
    problem: Problem
    candidate: CandidateCode
    execution: ExecutionResult


@dataclass(frozen=True)
class Complete:
    problem: Problem
    candidate: CandidateCode
    execution: ExecutionResult
    evaluation: Evaluation


State: TypeAlias = Generating | Executing | Evaluating | Complete


def generation_request(problem: Problem) -> GenerationRequest:
    """Project the full problem into the public-only value sent to generation."""
    return GenerationRequest(
        statement=problem.statement,
        entrypoint=problem.entrypoint,
        public_samples=problem.public_samples,
    )


def execution_request(problem: Problem, candidate: CandidateCode) -> ExecutionRequest:
    """Pass source and inputs to execution, deliberately omitting expected outputs."""
    samples = (*problem.public_samples, *problem.private_samples)
    return ExecutionRequest(
        entrypoint=problem.entrypoint,
        candidate=candidate,
        invocations=tuple(_sample_input(sample) for sample in samples),
        timeout_seconds=problem.timeout_seconds,
    )


def _sample_input(sample: Sample) -> Invocation:
    return Invocation(sample.name, sample.arguments)


def generated(state: Generating, candidate: CandidateCode) -> Executing:
    """Pure transition: generation output becomes execution input."""
    return Executing(state.problem, candidate)


def executed(state: Executing, result: ExecutionResult) -> Evaluating:
    """Pure transition: preserve the candidate and attach observed behavior."""
    return Evaluating(state.problem, state.candidate, result)


def evaluated(state: Evaluating, evaluation: Evaluation) -> Complete:
    """Pure terminal transition: collect the immutable run values."""
    return Complete(
        state.problem,
        state.candidate,
        state.execution,
        evaluation,
    )
