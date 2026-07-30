"""A small Generate -> Execute -> Evaluate harness."""

from __future__ import annotations

from core import (
    Complete,
    Evaluating,
    Executing,
    Generating,
    Problem,
    Sample,
    State,
    evaluated,
    executed,
    execution_request,
    generated,
    generation_request,
)
from evaluator import deterministic_gate, rejected, review_candidate
from executor import execute
from generator import generate

PROBLEM = Problem(
    statement=(
        "Implement `slugify(text: str) -> str`. The result must be lowercase, "
        "remove surrounding whitespace, replace each run of non-alphanumeric "
        "characters with one hyphen, and have no leading or trailing hyphen."
    ),
    entrypoint="slugify",
    public_samples=(
        Sample("plain word", ("alpha",), "alpha"),
        Sample("surrounding space", (" Alpha ",), "alpha"),
        Sample("uppercase", ("ALPHA",), "alpha"),
        Sample("two words", ("Alpha Beta",), "alpha-beta"),
    ),
    private_samples=(
        Sample("whitespace run", (" Alpha   Beta ",), "alpha-beta"),
        Sample("underscore", ("alpha_beta",), "alpha-beta"),
        Sample("punctuation run", ("alpha---beta",), "alpha-beta"),
        Sample("punctuation only", (" --- ",), ""),
    ),
)


def run(problem: Problem = PROBLEM) -> Complete:
    state: State = Generating(problem)

    while not isinstance(state, Complete):
        match state:
            case Generating():
                print("Generate  public specification -> candidate module")
                # LLM boundary: this projection contains the statement, callable,
                # and public samples. Its type has nowhere to store private samples.
                generation_data = generation_request(state.problem)
                candidate = generate(generation_data)
                state = generated(state, candidate)

            case Executing():
                print("Execute   candidate module -> observed outputs")
                # Process boundary: generated source and sample inputs cross into
                # the worker; expected outputs remain in the parent process.
                execution_data = execution_request(state.problem, state.candidate)
                result = execute(execution_data)
                state = executed(state, result)

            case Evaluating():
                print("Evaluate  deterministic gate -> optional model panel")
                # The gate compares observed values with all expected values before
                # candidate source is allowed to cross another LLM boundary.
                gate = deterministic_gate(state.problem, state.execution)
                evaluation = (
                    # Only this branch passes source and private observations to LLMs.
                    review_candidate(state.problem, state.candidate, gate)
                    if gate.accepted
                    else rejected(gate)
                )
                state = evaluated(state, evaluation)

    return state


def display(completed: Complete) -> None:
    print("\nGenerated candidate\n-------------------")
    print(completed.candidate.source.rstrip())

    gate = completed.evaluation.gate
    print("\nDeterministic gate\n------------------")
    print(f"Status:  {'PASS' if gate.accepted else 'FAIL'} ({gate.reason})")
    print(f"Public:  {gate.public_passed}/{gate.public_total}")
    print(f"Private: {gate.private_passed}/{gate.private_total}")

    print("\nModel panel\n-----------")
    if not gate.accepted:
        print("Skipped: objectively incorrect candidates are not sent to evaluators.")
        return

    for review in completed.evaluation.reviews:
        if review.weighted_score is None:
            print(f"{review.provider}: {review.summary}")
            continue
        print(f"{review.provider}: {review.weighted_score:.2f}/10")
        for metric in review.metrics:
            print(f"  {metric.name}: {metric.score:.1f}/10")
    panel = completed.evaluation.panel_score
    print(f"Average: {panel:.2f}/10" if panel is not None else "Average: Not available")


def main() -> int:
    try:
        completed = run()
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Harness failed: {type(error).__name__}: {error}")
        return 1
    display(completed)
    return 0 if completed.evaluation.gate.accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
