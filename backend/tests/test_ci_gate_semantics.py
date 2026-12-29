# covers: .github/workflows/ci.yml
"""Pins what a green required check means.

The CI workflow splits each heavy job into a WORKER (which skips on a draft
PR, and when no relevant files changed) and a GATE that carries the
branch-protection required-check name and runs with `if: always()`.

Both halves are deliberate, but together they once made a skip
indistinguishable from a pass: on a draft PR every required check reported
green while Backend, Frontend and Gateway tests had not executed at all.
`CLAUDE.md`'s definition of done and the orchestrate skill both read "CI is
green" as proof the suite ran, and draft-to-ready is the step immediately
before a merge, so the signal was wrong exactly where it was relied on.

The gate therefore has to distinguish WHY the worker was skipped. Nothing else
in the repo pins that distinction: reverting a gate to the old permissive
`success|skipped` is a one-word edit that no test would notice, and its only
symptom is a green tick that lies. Hence this test.

Two properties keep it from rotting into a green rubber stamp:

- The gate bodies are shell, so they are extracted from the parsed workflow and
  EXECUTED, rather than pattern-matched. A regex over the YAML would pass
  against a body rewritten to something equivalent-looking and wrong.
- The set of gates is DISCOVERED from the workflow and compared against the
  expected set, rather than only enumerated here. A hand-maintained list would
  let a fifth gate ship the very bug this file exists to prevent - and
  `ci.yml` names `frontend-lint` as the obvious next candidate for the same
  split, so that is a live possibility rather than a hypothetical.
"""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# gate job id -> the detect-changes output that decides whether its worker had
# anything to do. A skip is legitimate only when this flag is false.
GATES = {
    "backend-tests": "service_code",
    "frontend-tests": "service_code",
    "gateway-tests": "service_code",
    "python-lint": "python_code",
}

REQUIRED_CHECK_NAMES = {
    "backend-tests": "Backend tests",
    "frontend-tests": "Frontend tests",
    "gateway-tests": "Gateway tests",
    "python-lint": "Python lint (ruff)",
}

# Every check name `main`'s branch protection requires - the four gates above
# plus `frontend-lint`, which is unconditional and does its own work rather
# than gating a worker. Listed in full because the property that actually
# matters is about these NAMES, not about the gate pattern: GitHub reports a
# SKIPPED job to branch protection as success, so any job carrying one of these
# names either has to be a gate this file verifies, or has to be incapable of
# being skipped at all.
BRANCH_PROTECTION_CHECKS = set(REQUIRED_CHECK_NAMES.values()) | {
    "Frontend lint (eslint + prettier)",
}

PASS, FAIL = 0, 1

# (detect-changes result, worker result, code flag) -> expected gate exit.
# CODE is empty exactly when detect-changes did not succeed, so those rows
# also pin that the DETECT guard is evaluated before the flag is read.
MATRIX = [
    ("success", "success", "true", PASS),
    ("success", "success", "false", PASS),
    ("success", "skipped", "false", PASS),  # nothing relevant changed
    ("success", "skipped", "true", FAIL),  # draft: the suite did not run
    ("success", "failure", "true", FAIL),
    ("success", "failure", "false", FAIL),
    ("success", "cancelled", "true", FAIL),
    ("success", "cancelled", "false", FAIL),
    # Unreachable today - detect-changes writes both flags before it can
    # succeed - but pinned because defaulting an unknown flag to "pass" is the
    # exact shape of the bug this gate exists to fix. Only an explicit false
    # lets a skip through.
    ("success", "skipped", "", FAIL),
    ("failure", "skipped", "", FAIL),  # fail-safe
    ("skipped", "skipped", "", FAIL),
    ("cancelled", "skipped", "", FAIL),
]

# The two rows the whole change turns on. Pinned separately so emptying or
# trimming MATRIX cannot quietly reduce this file to a green no-op. Both are
# needed: without the FAIL row a draft-skip goes green again, and without the
# PASS row a "fix" that failed the gate on EVERY skip would look correct while
# breaking every docs-only PR.
DECISIVE_ROWS = {
    ("success", "skipped", "true", FAIL),
    ("success", "skipped", "false", PASS),
}

# Jobs that legitimately run regardless of an upstream result but are not
# required-check gates. Empty today; an entry here is a deliberate statement
# that a job needs no gate coverage, which is reviewable - silently falling
# outside a narrow discovery predicate is not.
NON_GATE_UNCONDITIONAL_JOBS: set[str] = set()


@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def is_always(expr):
    """Strictly unconditional: `always()`, `${{ always() }}` or a bare `true`.

    Deliberately strict, because the one caller that asserts with it is
    checking the gates really do run unconditionally - `${{ always() && ... }}`
    is a CONDITIONAL always and must fail there. Do NOT reuse this for
    discovery: a predicate that only recognises this spelling is a hole, since
    the gate it fails to recognise is exactly the one that ships unverified.
    """
    if expr is True:
        return True
    return (
        str(expr).strip().removeprefix("${{").removesuffix("}}").strip() == "always()"
    )


def runs_despite_upstream_result(expr):
    """Broad on purpose - the mirror image of is_always().

    Any of `always()`, `!cancelled()`, `success() || failure()` or
    `always() && <something>` makes a job run when an upstream job did not
    succeed, which is what makes it capable of reporting green for work that
    never happened. GitHub's own docs steer people towards `!cancelled()` over
    `always()`, so recognising only the latter would miss the most likely
    spelling of the next gate someone writes.
    """
    if expr is True:
        return True
    if expr is None:
        return False
    text = str(expr)
    # All four of GitHub's status-check functions. `success()` belongs here
    # too: `${{ success() || needs.W.result == 'skipped' }}` suppresses the
    # implicit success() and runs the job after its worker skipped.
    return any(
        tok in text for tok in ("always()", "cancelled()", "failure()", "success()")
    )


def discover_gates(workflow):
    """Jobs that could report a required-check name for work that did not run.

    Two independent angles, because either alone has a blind spot:

    1. A job that waits on something AND runs despite an upstream failure or
       skip. Catches a gate however its `if` is spelled, and whatever its
       worker is called.
    2. The stem of any `<id>-run` job. Catches a gate that follows the naming
       convention even if its `if` is spelled in some way angle 1 misses.

    Anything found here must be in GATES, or explicitly excused in
    NON_GATE_UNCONDITIONAL_JOBS.
    """
    jobs = workflow["jobs"]
    by_condition = {
        job_id
        for job_id, job in jobs.items()
        if job.get("needs") and runs_despite_upstream_result(job.get("if"))
    }
    by_naming = {
        job_id.removesuffix("-run")
        for job_id in jobs
        if job_id.endswith("-run") and job_id.removesuffix("-run") in jobs
    }
    return (by_condition | by_naming) - NON_GATE_UNCONDITIONAL_JOBS


def gate_step(workflow, job_id):
    """The verification step - the one declaring RESULT - rather than steps[0].

    This keeps the truth-table tests working if a gate gains a step.
    """
    steps = workflow["jobs"][job_id]["steps"]
    verifying = [s for s in steps if "RESULT" in (s.get("env") or {})]
    assert len(verifying) == 1, (
        f"{job_id}: expected one step declaring RESULT, got {len(verifying)}"
    )
    return verifying[0]


def run_gate(workflow, job_id, detect, result, code, tmp_path):
    # Stub the GITHUB_* file variables a gate step might plausibly append to.
    # Unset, `>> "$GITHUB_STEP_SUMMARY"` expands to an empty redirect target
    # and bash returns 1 - which would report a false FAIL for a case that
    # passes in CI.
    env = {
        "PATH": "/usr/bin:/bin",
        "DETECT": detect,
        "RESULT": result,
        "CODE": code,
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_ENV": str(tmp_path / "env"),
    }
    return subprocess.run(
        ["bash", "-c", gate_step(workflow, job_id)["run"]],
        env=env,
        capture_output=True,
        text=True,
    )


def assert_gate_does_not_continue_on_error(workflow, job_id):
    gate = workflow["jobs"][job_id]
    assert not gate.get("continue-on-error", False), (
        f"{job_id} is a required-check gate and must fail closed; "
        "do not set job-level continue-on-error"
    )
    for step in gate["steps"]:
        assert not step.get("continue-on-error", False), (
            f"{job_id} step {step.get('name')!r} is the gate verdict; "
            "do not set step-level continue-on-error"
        )


class TestTheGateSetIsDiscovered:
    """Without these, every parametrised test below can collapse to zero cases
    and still report green."""

    def test_every_gate_in_the_workflow_is_covered(self, workflow):
        discovered = discover_gates(workflow)
        assert discovered == set(GATES), (
            "gate jobs in ci.yml do not match the set this file checks. "
            f"only in workflow: {sorted(discovered - set(GATES))}; "
            f"only here: {sorted(set(GATES) - discovered)}. "
            "Add a new gate to GATES and REQUIRED_CHECK_NAMES so its truth "
            "table is verified, or - if it does not carry a branch-protection "
            "required-check name - list it in NON_GATE_UNCONDITIONAL_JOBS."
        )

    def test_the_decisive_rows_are_still_in_the_matrix(self):
        # Pin the rows literally, not just their count: any two MATRIX rows
        # satisfy a length check, so a cardinality assertion alone still lets
        # the draft-skip row be swapped out and the whole bug restored.
        assert DECISIVE_ROWS == {
            ("success", "skipped", "true", FAIL),
            ("success", "skipped", "false", PASS),
        }
        assert DECISIVE_ROWS <= set(MATRIX)

    def test_check_names_cover_the_same_gates(self):
        assert set(REQUIRED_CHECK_NAMES) == set(GATES)

    def test_the_gate_set_itself_is_pinned(self):
        """GATES is what every other test parametrises over, so allowlisting a
        gate and deleting it from GATES would leave the file green while that
        gate carries any body it likes."""
        assert set(GATES) == {
            "backend-tests",
            "frontend-tests",
            "gateway-tests",
            "python-lint",
        }

    def test_the_allowlist_cannot_excuse_a_real_gate(self, workflow):
        """Having a `<id>-run` worker is what makes a job a gate. Excusing one
        is the single edit that would silence this file."""
        for job_id in NON_GATE_UNCONDITIONAL_JOBS:
            assert f"{job_id}-run" not in workflow["jobs"], (
                f"{job_id} has a worker, so it is a gate and cannot be "
                "excused in NON_GATE_UNCONDITIONAL_JOBS"
            )

    def test_every_required_check_either_gates_or_cannot_be_skipped(self, workflow):
        """The property the whole file is about, stated over the check names
        branch protection actually requires.

        GitHub reports a job skipped by its own condition to branch protection
        as success. So a required check is safe only if it is a gate this file
        verifies, or if it can never be skipped - no `needs` and no `if`. The
        cheapest way to make `frontend-lint` cost-aware is to add a condition
        to it in place rather than split it, and that alone would restore the
        bug with every gate-discovery angle still green.
        """
        for job_id, job in workflow["jobs"].items():
            if job.get("name") not in BRANCH_PROTECTION_CHECKS:
                continue
            if job_id in GATES:
                continue
            assert not job.get("needs") and job.get("if") is None, (
                f"{job_id} carries the required check {job['name']!r} but is "
                "neither a verified gate nor unconditional: if it is skipped, "
                "branch protection sees success for work that never ran."
            )


class TestGateDistinguishesWhyTheWorkerSkipped:
    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    @pytest.mark.parametrize("detect,result,code,expected", MATRIX)
    def test_gate_exit_code(
        self, workflow, job_id, flag, detect, result, code, expected, tmp_path
    ):
        proc = run_gate(workflow, job_id, detect, result, code, tmp_path)
        assert proc.returncode == expected, (
            f"{job_id}: DETECT={detect} RESULT={result} CODE={code!r} "
            f"exited {proc.returncode}, expected {expected}\n{proc.stdout}{proc.stderr}"
        )

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_a_draft_skip_says_the_suite_did_not_run(
        self, workflow, job_id, flag, tmp_path
    ):
        """The failure has to be actionable: a reader must not mistake it for a
        real test failure, or they will hunt a bug that isn't there."""
        proc = run_gate(workflow, job_id, "success", "skipped", "true", tmp_path)
        assert proc.returncode == FAIL
        assert "has NOT run" in proc.stdout

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_gate_reads_the_flag_its_own_worker_is_gated_on(
        self, workflow, job_id, flag
    ):
        """A gate wired to the wrong flag would pass a draft-skip whenever the
        other flag happened to be false."""
        env = gate_step(workflow, job_id)["env"]
        assert env["CODE"] == f"${{{{ needs.detect-changes.outputs.{flag} }}}}"
        assert env["RESULT"] == f"${{{{ needs.{job_id}-run.result }}}}"


class TestTheWorkerGateWiringItself:
    """The matrix above is only meaningful if the jobs are still wired the way
    it assumes."""

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_gate_always_runs_and_needs_both(self, workflow, job_id, flag):
        gate = workflow["jobs"][job_id]
        assert is_always(gate["if"])
        assert set(gate["needs"]) == {"detect-changes", f"{job_id}-run"}

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_gate_does_not_continue_on_error(self, workflow, job_id, flag):
        """A failing gate must make the required check red.

        `continue-on-error` would preserve every shell-level truth-table result
        above while making GitHub report the gate job as successful.
        """
        assert_gate_does_not_continue_on_error(workflow, job_id)

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_gate_continue_on_error_true_is_rejected(self, workflow, job_id, flag):
        """Pin the exact failure mode: the gate job itself must not be allowed
        to report success after its verification step exits non-zero."""
        mutated = {
            **workflow,
            "jobs": {
                **workflow["jobs"],
                job_id: {
                    **workflow["jobs"][job_id],
                    "continue-on-error": True,
                },
            },
        }

        with pytest.raises(AssertionError, match="job-level continue-on-error"):
            assert_gate_does_not_continue_on_error(mutated, job_id)

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_required_check_name_is_unchanged(self, workflow, job_id, flag):
        """Branch protection matches on these names; renaming one silently
        removes a required check rather than failing it."""
        assert workflow["jobs"][job_id]["name"] == REQUIRED_CHECK_NAMES[job_id]

    @pytest.mark.parametrize("job_id,flag", sorted(GATES.items()))
    def test_worker_is_gated_on_the_flag(self, workflow, job_id, flag):
        assert (
            f"needs.detect-changes.outputs.{flag} == 'true'"
            in workflow["jobs"][f"{job_id}-run"]["if"]
        )

    def test_detect_changes_publishes_both_flags(self, workflow):
        outputs = workflow["jobs"]["detect-changes"]["outputs"]
        assert set(GATES.values()) <= set(outputs)

    def test_publishing_jobs_depend_on_workers_not_gates(self, workflow):
        """build/notify must key off real work, not off a gate that can pass on
        a legitimate path-skip."""
        for job_id in ("build", "notify-infra"):
            needs = workflow["jobs"][job_id].get("needs", [])
            needs = [needs] if isinstance(needs, str) else needs
            assert not (set(needs) & set(GATES)), (
                f"{job_id} depends on a gate job: {needs}"
            )


# ---------------------------------------------------------------------------
# What a required check buys against a hand-edited lockfile.
#
# `npm ci` refuses a package-lock.json the manifests it was resolved from do not
# satisfy — `Invalid: lock file's ws@7.5.10 does not satisfy ws@8.22.0` — and
# that refusal is the ONLY thing in the required checks that notices such an
# edit. `npm install` would instead resolve the tree afresh and rewrite the
# lockfile to make it valid, so swapping one subcommand for the other is a
# one-word edit that removes the gate and reports green. Nothing else in the
# repo pins it, which is the same shape of hole as the permissive gate above.
#
# It is a narrow guarantee, and worth stating so it is not over-read: `npm ci`
# sees a lockfile that contradicts a declared RANGE. A revert to an older
# version still inside its range is valid by construction, and only a full
# `npm audit` (dev included) sees that one — which the Security Scan workflow
# runs, and `main`'s branch protection does not require.
# ---------------------------------------------------------------------------
# Every `npm` subcommand a required-check job may run. An ALLOWLIST, because the
# other side cannot be enumerated: npm accepts `install`, `i`, `in`, `inst`,
# `instal`, `isntall`, `add` and more for the same resolving install, and `ic` /
# `clean-install` for `ci`. And not line-anchored, because the edit that actually
# removes the gate is a chained one a reviewer would wave through -
# `npm ci || npm install` installs from the lockfile, and on the lockfile `npm ci`
# rejects it falls back to rewriting it.
NPM_SUBCOMMANDS_ALLOWED = frozenset({"ci", "run"})


class _ShellLexer(shlex.shlex):
    @property
    def commenters(self):
        # Shell comments start at a word boundary, not within a word.
        return "" if getattr(self, "state", None) == "a" else self._commenters

    @commenters.setter
    def commenters(self, value):
        self._commenters = value


def package_manager_calls(body):
    """Read package-manager calls, ignoring shell comments and line continuations."""
    lexer = _ShellLexer(body.replace("\\\n", ""), posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = "#"
    words = list(lexer)
    calls = []
    for i, word in enumerate(words):
        if word not in ("npm", "pnpm", "yarn"):
            continue
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            option = words[j]
            j += 1
            if option in ("--prefix", "-C"):
                j += 1
        if j < len(words):
            calls.append((word, words[j]))
    return calls


# The install step's whole run body, per required-check job. Pinned ENTIRE, not
# just the subcommand, because every way of defeating the gate keeps a compliant
# `npm ci` in the body and adds to it:
#
#   npm ci --no-audit --no-fund || true
#   npm ci --no-audit --no-fund || npm install --no-audit --no-fund
#   npm ci --no-audit --no-fund || { n=npm; "$n" install --no-audit --no-fund; }
#
# The last defeats a subcommand scan outright - there is no whitespace after
# `npm` in `n=npm;` - and unlike the others it leaves node_modules correct, so
# the suite passes and the required check reports GREEN over a lockfile `npm ci`
# had refused. `continue-on-error: true` on the step is the same hole again.
NODE_INSTALL_BODIES = {
    "frontend-tests-run": "npm ci --no-audit --no-fund",
    "frontend-lint": (
        "npm ci --no-audit --no-fund --workspace @community-graph/web "
        "--workspace @community-graph/widget --include-workspace-root"
    ),
}


def required_check_jobs(workflow):
    """The jobs behind `main`'s required checks: each named job, plus its workers."""
    named = {
        job_id
        for job_id, job in workflow["jobs"].items()
        if job.get("name") in BRANCH_PROTECTION_CHECKS
    }
    workers = set()
    for job_id in named:
        needs = workflow["jobs"][job_id].get("needs") or []
        workers.update([needs] if isinstance(needs, str) else needs)
    return named | (workers - {"detect-changes"})


class TestRequiredChecksInstallFromTheLockfile:
    def test_the_job_set_is_discovered(self, workflow):
        # The five required check names, plus the four workers their gates need.
        assert required_check_jobs(workflow) == {
            "backend-tests",
            "backend-tests-run",
            "frontend-tests",
            "frontend-tests-run",
            "gateway-tests",
            "gateway-tests-run",
            "python-lint",
            "python-lint-run",
            "frontend-lint",
        }

    def test_every_npm_call_is_an_allowed_subcommand(self, workflow):
        calls = []
        for job_id in sorted(required_check_jobs(workflow)):
            for step in workflow["jobs"][job_id].get("steps", []):
                for manager, subcommand in package_manager_calls(step.get("run", "")):
                    assert manager == "npm", f"{job_id} runs {manager} {subcommand}"
                    calls.append((job_id, subcommand))
                    assert subcommand in NPM_SUBCOMMANDS_ALLOWED, (
                        f"{job_id}:{step.get('name')} runs `npm {subcommand}`; a "
                        "required check installs with `npm ci`, which refuses a "
                        "lockfile its manifests do not satisfy — anything else "
                        "either rewrites the lockfile instead and reports green, "
                        f"or is not a required check's job. Allowed: "
                        f"{sorted(NPM_SUBCOMMANDS_ALLOWED)}"
                    )
        # Not vacuous, and counted rather than just collected: an ADDED install
        # cannot hide behind a compliant one in the same job.
        assert sorted(calls) == [
            ("frontend-lint", "ci"),
            ("frontend-lint", "run"),
            ("frontend-lint", "run"),
            ("frontend-lint", "run"),
            ("frontend-tests-run", "ci"),
            ("frontend-tests-run", "run"),
            ("frontend-tests-run", "run"),
        ]

    @pytest.mark.parametrize(
        "body,subcommands",
        [
            ("npm ci --no-audit --no-fund", ["ci"]),
            ("  npm  ci", ["ci"]),
            ("npm install", ["install"]),
            ("npm i", ["i"]),
            ("npm add left-pad", ["add"]),
            ("echo setting up\nnpm install\n", ["install"]),
            # The chained fallback, which a line-anchored pattern read as `ci`.
            ("npm ci --no-audit || npm install --no-audit", ["ci", "install"]),
            ("cd frontend && npm install", ["install"]),
            ("sudo npm install", ["install"]),
            ("npm_config_x=1 npm install", ["install"]),
            # npm's install aliases, which a subcommand denylist would miss.
            ("npm isntall x", ["isntall"]),
            ("npm in x", ["in"]),
            ("npm ic", ["ic"]),
            ("npm clean-install", ["clean-install"]),
            ("npm run lint\nnpm ci", ["run", "ci"]),
            ("# npm install\nnpm ci # npm install", ["ci"]),
            ("echo x#y; npm install", ["install"]),
            ("echo x#y # npm ci\nnpm install", ["install"]),
            ("echo x;# npm ci\nnpm install", ["install"]),
            ('echo "# npm ci"; npm install', ["install"]),
            ("npm \\\n ci", ["ci"]),
            ("npm --prefix frontend ci", ["ci"]),
            ("pnpm install && yarn add x", ["install", "add"]),
        ],
    )
    def test_every_npm_subcommand_in_a_body_is_read(self, body, subcommands):
        assert [command for _, command in package_manager_calls(body)] == subcommands

    @pytest.mark.parametrize(
        "subcommand",
        ["install", "i", "add", "isntall", "ic", "clean-install", "update"],
    )
    def test_the_allowlist_admits_no_installing_subcommand(self, subcommand):
        assert subcommand not in NPM_SUBCOMMANDS_ALLOWED

    def test_required_script_calls_and_their_scripts_are_pinned(self, workflow):
        calls = []
        for job_id in sorted(required_check_jobs(workflow)):
            for step in workflow["jobs"][job_id].get("steps", []):
                body = step.get("run", "").strip()
                if ("npm", "run") in package_manager_calls(body):
                    calls.append((job_id, body))
        assert sorted(calls) == [
            ("frontend-lint", "npm run check:colors"),
            ("frontend-lint", "npm run format:check"),
            ("frontend-lint", "npm run lint"),
            ("frontend-tests-run", "npm run test:e2e -w @community-graph/widget"),
            ("frontend-tests-run", "npm run test:unit"),
        ]
        scripts = {
            "package.json": {
                "test:unit": "npm run test --workspaces --if-present",
                "lint": 'eslint "frontend/**/*.{js,jsx}" "packages/**/*.{js,jsx}" "tools/**/*.mjs"',
                "format:check": 'prettier --check "frontend/**/*.{js,jsx,css}" "packages/**/*.{js,jsx,css}" "tools/**/*.mjs"',
                "check:colors": "node scripts/check_literal_colors.mjs",
                "build:web": "npm run build -w @community-graph/web",
            },
            "frontend/web/package.json": {
                "test": "vitest run",
                "build": "vite build && node signin/build.mjs",
            },
            "frontend/widget/package.json": {
                "test": "vitest run",
                "build": "vite build",
                "test:e2e": "npm run build && npm run build:web --prefix ../.. && node e2e/widget.mjs",
            },
            "frontend/xr/package.json": {"test": "vitest run"},
            "packages/ui-graph-canvas/package.json": {"test": "vitest run"},
        }
        for path, expected in scripts.items():
            actual = json.loads((REPO_ROOT / path).read_text())["scripts"]
            for name, body in expected.items():
                assert actual[name] == body
                assert "pre" + name not in actual
                assert "post" + name not in actual

    def test_each_install_step_body_is_pinned_whole_and_can_fail_the_job(
        self, workflow
    ):
        installs = []
        for job_id in sorted(required_check_jobs(workflow)):
            # Job level too, and for every job behind a required check, not just
            # the ones that install. A `continue-on-error` job REPORTS SUCCESS
            # when its steps fail, so it neutralises the step-level assert below
            # from one level up — on `frontend-lint` that turns the required
            # check green over failed eslint; on a worker it turns the gate green,
            # because the gate reads `needs.<worker>.result` and GitHub hands it
            # `success` for a failed continue-on-error job.
            assert not workflow["jobs"][job_id].get("continue-on-error", False), (
                f"{job_id} is behind a required check and must fail closed; "
                "do not set job-level continue-on-error"
            )
            for step in workflow["jobs"][job_id].get("steps", []):
                body = step.get("run", "")
                if ("npm", "ci") not in package_manager_calls(body):
                    continue
                installs.append((job_id, body.strip()))
                where = f"{job_id}:{step.get('name')}"
                assert not step.get("continue-on-error", False), (
                    f"{where} is continue-on-error, so the lockfile refusal "
                    "cannot fail the job"
                )
                assert "if" not in step, f"{where} is conditional"
        # A list, not a dict: a SECOND install step added to a job that already
        # has a compliant one must fail here rather than overwrite it.
        assert installs == sorted(NODE_INSTALL_BODIES.items())


class TestImageTags:
    @pytest.mark.parametrize("step_id", ["meta-core", "meta-gateway"])
    def test_latest_tracks_only_the_prod_branch(self, workflow, step_id):
        """Release tags cannot move latest through metadata-action's auto flavor."""
        step = next(
            step
            for step in workflow["jobs"]["build"]["steps"]
            if step.get("id") == step_id
        )
        assert step["with"].get("flavor") == "latest=false"
        latest_rules = [
            line.strip()
            for line in step["with"]["tags"].splitlines()
            if "value=latest" in line and not line.strip().startswith("#")
        ]
        assert latest_rules == [
            "type=raw,value=latest,enable=${{ github.ref == 'refs/heads/prod' }}"
        ]


class TestReleaseSbomEvidence:
    @pytest.fixture
    def sbom_run(self, workflow, tmp_path):
        """Execute the workflow shell with a scanner double, without a registry."""
        scanner = tmp_path / "syft"
        scanner.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, pathlib, sys\n"
            "with open('scan-calls.jsonl', 'a') as log:\n"
            "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if os.environ.get('SCAN_MODE') == 'fail':\n"
            "    sys.exit(1)\n"
            "refs = [{'referenceType': 'purl', 'referenceLocator': 'pkg:' + kind + '/fixture@1.0.0'}\n"
            "        for kind in ('pypi', 'npm') if os.environ.get('SCAN_MODE') != 'no-' + kind]\n"
            "payload = json.dumps({'packages': [{'externalRefs': refs}]})\n"
            "for argument in sys.argv[1:]:\n"
            "    if argument.startswith(('spdx-json@', 'cyclonedx-json@')):\n"
            "        if os.environ.get('SCAN_MODE') == 'missing':\n"
            "            continue\n"
            "        path = pathlib.Path(argument.split('=', 1)[1])\n"
            "        path.write_text('' if os.environ.get('SCAN_MODE') == 'empty' "
            "else payload)\n"
        )
        scanner.chmod(0o755)
        env = {
            **os.environ,
            "SYFT_CMD": str(scanner),
            "REGISTRY": "ghcr.io",
            "CORE_IMAGE": "Example/CommunityOverview",
            "GATEWAY_IMAGE": "Example/CommunityOverview-gateway",
            "CORE_DIGEST": "sha256:" + "a" * 64,
            "GATEWAY_DIGEST": "sha256:" + "b" * 64,
            "GITHUB_SHA": "c" * 40,
            "GITHUB_REF": "refs/tags/v1.2.3",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "2",
        }
        step = next(
            step
            for step in workflow["jobs"]["build"]["steps"]
            if step.get("name") == "Generate release SBOMs"
        )

        def run(**overrides):
            return subprocess.run(
                ["bash", "-c", step["run"]],
                cwd=tmp_path,
                env={**env, **overrides},
                capture_output=True,
                text=True,
                timeout=15,
            )

        return run, env

    def test_reports_bind_both_images_to_the_commit_and_digests(
        self, sbom_run, tmp_path
    ):
        """Both formats scan immutable references; retained metadata binds the run."""
        run, env = sbom_run
        proc = run()
        assert proc.returncode == 0, proc.stderr
        calls = [
            json.loads(line)
            for line in (tmp_path / "scan-calls.jsonl").read_text().splitlines()
        ]
        assert len(calls) == 2
        metadata = json.loads((tmp_path / "release-evidence/release.json").read_text())
        assert metadata == {
            "commit_sha": env["GITHUB_SHA"],
            "version": "sha-" + env["GITHUB_SHA"],
            "ref": env["GITHUB_REF"],
            "run_id": "123",
            "run_attempt": "2",
            "images": {
                artifact: f"ghcr.io/{env[f'{artifact.upper()}_IMAGE'].lower()}"
                f"@{env[f'{artifact.upper()}_DIGEST']}"
                for artifact in ("core", "gateway")
            },
        }
        for artifact, call in zip(("core", "gateway"), calls, strict=True):
            reference = metadata["images"][artifact]
            assert call[:2] == ["scan", f"registry:{reference}"]
            assert call[call.index("--source-name") + 1] == reference
            assert call[call.index("--source-version") + 1] == env["GITHUB_SHA"]
            for format_name, suffix in (
                ("spdx-json@2.3", "spdx"),
                ("cyclonedx-json@1.6", "cyclonedx"),
            ):
                assert (
                    f"{format_name}=release-evidence/{artifact}-sha-"
                    f"{env['GITHUB_SHA']}.{suffix}.json"
                ) in call
        evidence = tmp_path / "release-evidence"
        assert len(list(evidence.glob("*.json"))) == 5
        checksums = subprocess.run(
            ["sha256sum", "--check", "SHA256SUMS"],
            cwd=evidence,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert checksums.returncode == 0, checksums.stderr

    @pytest.mark.parametrize(
        "mode", ["fail", "missing", "empty", "bad-digest", "no-pypi", "no-npm"]
    )
    def test_incomplete_evidence_cannot_succeed(self, sbom_run, tmp_path, mode):
        """Scanner failures, absent output and missing digests stop publication evidence."""
        run, _ = sbom_run
        overrides = {"SCAN_MODE": mode}
        if mode == "bad-digest":
            overrides["CORE_DIGEST"] = ""
        assert run(**overrides).returncode != 0
        assert not (tmp_path / "release-evidence/release.json").exists()

    def test_evidence_upload_is_required_before_infra_notification(self, workflow):
        """No release path may bypass scanning or retaining the reports."""
        build = workflow["jobs"]["build"]
        steps = build["steps"]
        generate = next(
            step for step in steps if step.get("name") == "Generate release SBOMs"
        )
        retain = next(
            step for step in steps if step.get("name") == "Retain release evidence"
        )
        assert not build.get("continue-on-error")
        for step in (generate, retain):
            assert "if" not in step
            assert not step.get("continue-on-error")
        assert steps.index(generate) < steps.index(retain)
        assert retain["with"]["path"] == "release-evidence/"
        assert retain["with"]["if-no-files-found"] == "error"
        assert retain["with"]["retention-days"] == 90
        assert workflow["jobs"]["notify-infra"]["needs"] == "build"
        assert (
            "needs.build.result == 'success'" in workflow["jobs"]["notify-infra"]["if"]
        )

    def test_frontend_metadata_includes_runtime_tree_without_dev_or_xr(self, tmp_path):
        """Use real npm traversal on a fixture tree; no dependencies are installed."""
        app = tmp_path / "app"
        app.mkdir()

        def package(directory, name, **fields):
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "package.json").write_text(
                json.dumps({"name": name, "version": "1.0.0", **fields})
            )

        package(
            app,
            "fixture",
            private=True,
            workspaces=["frontend/*", "packages/*"],
            devDependencies={"build-tool": "1.0.0"},
        )
        for workspace in ("web", "widget", "xr"):
            package(
                app / "frontend" / workspace,
                f"@community-graph/{workspace}",
                dependencies={
                    "xr-only" if workspace == "xr" else "runtime": "1.0.0",
                    "@community-graph/ui-graph-canvas": "1.0.0",
                },
            )
        canvas = app / "packages/ui-graph-canvas"
        package(canvas, "@community-graph/ui-graph-canvas")
        package(
            app / "node_modules/runtime", "runtime", dependencies={"nested": "1.0.0"}
        )
        package(app / "node_modules/runtime/node_modules/nested", "nested")
        package(app / "node_modules/build-tool", "build-tool")
        scope = app / "node_modules/@community-graph"
        scope.mkdir()
        for workspace in ("web", "widget", "xr"):
            (scope / workspace).symlink_to(app / "frontend" / workspace)
        (scope / "ui-graph-canvas").symlink_to(canvas)

        dockerfile = (REPO_ROOT / "Dockerfile").read_text()
        command = re.search(r"RUN npm ls .*?(?=\n\n)", dockerfile, re.S).group()
        evidence = tmp_path / "frontend-dependencies"
        command = (
            command.removeprefix("RUN ")
            .replace("/app", str(app))
            .replace("/tmp/frontend-packages", str(tmp_path / "frontend-packages"))
            .replace("/frontend-dependencies", str(evidence))
        )
        proc = subprocess.run(
            ["sh", "-c", command],
            cwd=app,
            env={**os.environ, "npm_config_offline": "true"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        names = {
            json.loads(path.read_text())["name"]
            for path in evidence.rglob("package.json")
        }
        assert {
            "runtime",
            "nested",
            "@community-graph/web",
            "@community-graph/widget",
            "@community-graph/ui-graph-canvas",
        } <= names
        assert not names & {"build-tool", "xr-only", "@community-graph/xr"}
        assert not list(evidence.rglob("package-lock.json"))
        assert (
            "COPY --from=builder /frontend-dependencies "
            "/usr/share/communityoverview/frontend-dependencies"
        ) in dockerfile
