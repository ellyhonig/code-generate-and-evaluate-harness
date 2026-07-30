# Minimal Code Generation Harness

I used this exercise as an opportunity to show how I like to design small
systems: make the values crossing each boundary obvious, enforce invariants
through types, and isolate effects at the edges.

```text
public problem --------> Generate --------> candidate source
                                               |
public + private inputs --------> Execute <----+
             |
             +--------> deterministic gate ----pass----> model panel
                                             |
                                             +--fail----> stop
```

## Architecture: a typed functional state machine

The workflow is a small state machine represented as a closed union of frozen
dataclasses:

```text
Generating
    | generated(candidate)
    v
Executing
    | executed(result)
    v
Evaluating
    | evaluated(evaluation)
    v
Complete
```

`generated`, `executed`, and `evaluated` are pure transition functions. In
functional terms, each has the shape `State x Result -> State`: it receives
immutable data and returns a new state without calling an API, touching the
filesystem, or starting a process.

`main.py` is the imperative shell. It pattern-matches on the current state,
performs the one effect requested by that state, and passes the resulting value
through the appropriate transition. This is the **functional core, imperative
shell** pattern: control flow and state evolution remain explicit while effects
stay at the system boundary.

## Repository map

| File | Responsibility |
|---|---|
| `main.py` | Interprets the current state and performs the required effect |
| `core.py` | Defines immutable values, state variants, projections, and transitions |
| `generator.py` | Sends the public generation request through Codex OAuth |
| `executor.py` | Runs candidate source in a temporary subprocess |
| `evaluator.py` | Applies the deterministic gate and gated model panel |

## What is passed, and why

`core.py` contains frozen values and three pure transitions. The generated
module travels through the system as one immutable `CandidateCode(source)`
value. Partial source is never observable downstream.

The generator accepts a `GenerationRequest`, not the full `Problem`. That type
contains the statement, required callable, and public samples, but has no field
for private samples. This makes the information boundary visible in the
function signature.

The executor receives the candidate, callable name, and invocation arguments.
It does not receive expected outputs because execution observes behavior; it
does not judge it. Generated source is written only inside a temporary
directory and run by an isolated Python subprocess.

The evaluator joins observed outputs with public and private expected outputs.
A candidate must:

1. compile;
2. expose the required callable;
3. finish within the timeout; and
4. match every public and private sample.

Failure stops the pipeline before any model evaluator receives the source.
There is no repair stage and no reference implementation.

| Boundary | Recipient sees | Recipient does not see |
|---|---|---|
| Generation | Statement, callable, public inputs and outputs | Private samples |
| Execution subprocess | Candidate source, callable, all sample inputs | Expected outputs |
| Deterministic gate | Expected outputs and observed outcomes | No external model is called |
| Model panel, after passing | Statement, source, rubric, public and private observations | Nothing needed for repair; the run is terminal |

## Model evaluation

Candidates admitted by the deterministic gate are reviewed through the active
Codex OAuth session and, when configured, the OpenAI, Anthropic, and xAI APIs.
Each evaluator returns the same metric vector:

| Metric | Weight |
|---|---:|
| Correctness beyond supplied samples | 50% |
| Robustness | 20% |
| Specification adherence | 15% |
| Clarity | 10% |
| Efficiency | 5% |

The harness calculates each weighted score itself, then averages every
available evaluator score. Codex OAuth requires no API key; the other three
review paths use the blank-by-default credentials below. Deterministic evidence
and the model-panel average remain separate.

Credentials are intentionally blank by default:

```powershell
$env:OPENAI_API_KEY = ""
$env:ANTHROPIC_API_KEY = ""
$env:XAI_API_KEY = ""
```

Add credentials to enable the corresponding API reviewer. A missing or failed
provider is reported as unavailable and is excluded from the average.

## Run

Requirements are Python 3.11+, the Codex CLI, and an existing ChatGPT login:

```powershell
codex login status
python main.py
```

`generator.py` invokes `codex exec` with that OAuth session, an ephemeral
read-only sandbox, and a JSON schema requiring one complete source string.

## Sample run

This is the exact output of a run using Codex OAuth for both generation and
evaluation, with the three API keys left blank:

```text
Generate  public specification -> candidate module
Execute   candidate module -> observed outputs
Evaluate  deterministic gate -> optional model panel

Generated candidate
-------------------
"""Utilities for creating URL-friendly slugs."""


def slugify(text: str) -> str:
    """Convert text to a lowercase, hyphen-separated slug."""
    result: list[str] = []
    pending_hyphen = False

    for character in text.strip().lower():
        if character.isalnum():
            if pending_hyphen and result:
                result.append("-")
            result.append(character)
            pending_hyphen = False
        else:
            pending_hyphen = True

    return "".join(result)

Deterministic gate
------------------
Status:  PASS (all public and private samples passed)
Public:  4/4
Private: 4/4

Model panel
-----------
Codex OAuth: 9.95/10
  correctness: 10.0/10
  robustness: 10.0/10
  specification_adherence: 10.0/10
  clarity: 9.5/10
  efficiency: 10.0/10
OpenAI API: Not configured
Anthropic API: Not configured
xAI API: Not configured
Average: 9.95/10
```

## Boundaries

The temporary directory, isolated interpreter, timeout, and captured output
reduce accidental interference. They are not a security boundary for hostile
code. Production execution belongs in a container or dedicated sandbox.
