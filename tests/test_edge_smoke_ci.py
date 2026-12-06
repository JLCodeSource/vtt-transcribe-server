"""scripts/edge-smoke-wait.sh and scripts/edge-smoke-issue.sh: the post-publish edge smoke test's two helpers.

curl, sleep and gh are stubbed: nothing reaches the network, the box or GitHub.
"""

from pathlib import Path

import pytest

from tests import run_with_stub_bin, write_executable

SCRIPTS = Path(__file__).parent.parent / "scripts"
WAIT = SCRIPTS / "edge-smoke-wait.sh"
ISSUE = SCRIPTS / "edge-smoke-issue.sh"
NEW_SHA = "a" * 40
OLD_SHA = "c" * 40


def health(server_sha: str) -> str:
    return f'{{"status":"healthy","build":{{"server_sha":"{server_sha}","core_sha":"{"b" * 40}"}}}}'


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    """curl answers the next of $ANSWERS (a space-separated list of bodies; the last repeats, `down` is a failure);
    sleep and gh only record themselves."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_executable(
        bin_dir / "curl",
        '#!/bin/sh\necho "curl $*" >> "$LOG"\n'
        'n=$(cat "$LOG.n" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$LOG.n"\n'
        'body=$(printf %s "$ANSWERS" | tr " " "\\n" | sed -n "${n}p")\n'
        '[ -n "$body" ] || body=$(printf %s "$ANSWERS" | tr " " "\\n" | tail -n 1)\n'
        '[ "$body" = down ] && exit 7\nprintf %s "$body"\n',
    )
    write_executable(bin_dir / "sleep", '#!/bin/sh\necho "sleep $*" >> "$LOG"\n')
    write_executable(
        bin_dir / "gh",
        '#!/bin/sh\necho "gh $*" >> "$LOG"\n'
        'case "$*" in "issue list"*) printf %s "$EXISTING_ISSUE" ;; esac\n',
    )
    return bin_dir


def calls(tmp_path: Path, command: str) -> list[str]:
    log = tmp_path / "log"
    return [line for line in log.read_text().splitlines() if line.startswith(command)] if log.exists() else []


def wait(stubs: Path, tmp_path: Path, *answers: str, **env: str):
    return run_with_stub_bin(
        WAIT, ("https://edge.example/", NEW_SHA), stubs, tmp_path / "log", ANSWERS=" ".join(answers), **env
    )


def test_passes_at_once_when_health_already_reports_the_built_commit(stubs: Path, tmp_path: Path) -> None:
    result = wait(stubs, tmp_path, health(NEW_SHA))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout
    assert calls(tmp_path, "sleep") == []
    assert "curl -s -m10 https://edge.example/health" in calls(tmp_path, "curl")[0]


def test_polls_every_five_minutes_until_the_box_picks_up_the_build(stubs: Path, tmp_path: Path) -> None:
    result = wait(stubs, tmp_path, health(OLD_SHA), "down", health(NEW_SHA))

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls(tmp_path, "sleep") == ["sleep 300", "sleep 300"]


def test_the_wait_is_bounded_and_then_fails(stubs: Path, tmp_path: Path) -> None:
    result = wait(stubs, tmp_path, health(OLD_SHA), EDGE_POLLS="4")

    assert result.returncode == 1
    assert "FAIL" in result.stdout
    assert OLD_SHA in result.stdout
    assert len(calls(tmp_path, "curl")) == 4
    assert len(calls(tmp_path, "sleep")) == 3


def test_a_box_that_never_answers_fails_too(stubs: Path, tmp_path: Path) -> None:
    result = wait(stubs, tmp_path, "down", EDGE_POLLS="2")

    assert result.returncode == 1
    assert "no answer" in result.stdout


def test_wait_refuses_a_call_without_a_commit(stubs: Path, tmp_path: Path) -> None:
    result = run_with_stub_bin(WAIT, ("https://edge.example/",), stubs, tmp_path / "log")

    assert result.returncode == 2
    assert "usage" in result.stderr


def report(stubs: Path, tmp_path: Path, existing: str) -> None:
    log = tmp_path / "smoke.log"
    log.write_text("FAIL health: server_sha is old\n0 passed, 1 failed\n")
    result = run_with_stub_bin(
        ISSUE, (str(log), "https://github.example/run/1", NEW_SHA), stubs, tmp_path / "log", EXISTING_ISSUE=existing
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_failure_opens_one_labelled_issue_when_none_is_open(stubs: Path, tmp_path: Path) -> None:
    report(stubs, tmp_path, existing="")

    (create,) = calls(tmp_path, "gh issue create")
    assert "--title Edge smoke test failing" in create
    assert "--label edge-smoke" in create
    assert "--body" in create
    assert calls(tmp_path, "gh issue comment") == []
    (listing,) = calls(tmp_path, "gh issue list")
    assert "--state open" in listing
    assert "--label edge-smoke" in listing


def test_a_failure_updates_the_open_issue_instead_of_opening_another(stubs: Path, tmp_path: Path) -> None:
    report(stubs, tmp_path, existing="42")

    (comment,) = calls(tmp_path, "gh issue comment")
    assert comment.startswith("gh issue comment 42 ")
    assert calls(tmp_path, "gh issue create") == []


def test_the_label_is_ensured_before_the_issue_is_created(stubs: Path, tmp_path: Path) -> None:
    report(stubs, tmp_path, existing="")

    gh = calls(tmp_path, "gh")
    (label,) = [i for i, call in enumerate(gh) if call.startswith("gh label create edge-smoke")]
    (create,) = [i for i, call in enumerate(gh) if call.startswith("gh issue create")]
    assert label < create
