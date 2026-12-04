"""CI runs the same commands as scripts/check.sh, so local checks and CI cannot drift (bead vtt-ci-check-script).

The backend and frontend jobs call `scripts/check.sh python` and `scripts/check.sh frontend`; the two groups together
must cover every step the script lists, and no job may run a check command of its own beside them.
"""

import re
from pathlib import Path

import pytest
import yaml

from tests.test_check_script import STEPS, Checkout

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
# workflow file -> job -> the group it must run
JOBS = {"ci.yml": ("backend", "python"), "frontend-ci.yml": ("frontend-tests", "frontend")}
GROUPS = {
    "python": ["uv sync", "ruff format", "ruff check", "pytest"],
    "frontend": ["npm ci", "svelte-check", "eslint", "prettier", "vitest"],
}
CHECK_COMMAND = re.compile(
    r"\b(ruff|pytest|npm (ci|test|run (test|check|lint|format:check))|uv sync|svelte-check|eslint|prettier|vitest)\b"
)


def run_lines(workflow: str, job: str) -> list[str]:
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"]
    return [step["run"] for step in jobs[job]["steps"] if "run" in step]


@pytest.mark.parametrize(("workflow", "job_group"), JOBS.items())
def test_job_runs_its_group_of_check_script_steps(workflow: str, job_group: tuple[str, str]) -> None:
    job, group = job_group

    assert f"scripts/check.sh {group}" in [line.strip() for line in run_lines(workflow, job)]


@pytest.mark.parametrize(("workflow", "job_group"), JOBS.items())
def test_job_has_no_check_command_of_its_own(workflow: str, job_group: tuple[str, str]) -> None:
    job, _ = job_group

    own = [line for line in run_lines(workflow, job) if "scripts/check.sh" not in line and CHECK_COMMAND.search(line)]
    assert own == []


def test_the_two_groups_together_run_every_check_step(tmp_path: Path) -> None:
    ran: set[str] = set()
    for group, expected in GROUPS.items():
        result = Checkout(tmp_path / group).run(group=group)
        assert result.returncode == 0, result.stdout + result.stderr
        passed = [name for name in STEPS if f"PASS  {name}" in result.stdout]
        assert passed == expected
        ran |= set(passed)

    assert ran == set(STEPS)
