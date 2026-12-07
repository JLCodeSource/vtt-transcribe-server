"""scripts/edge-image-smoke.sh: start a locally built edge image and check /health reports the SHAs it was built from.

docker and curl are stubbed, so nothing here starts a container.
"""

import re
from pathlib import Path

import pytest

from tests import recorded_calls, run_with_stub_bin, write_executable

SCRIPT = Path(__file__).parent.parent / "scripts" / "edge-image-smoke.sh"
SERVER_SHA = "a" * 40
CORE_SHA = "b" * 40


def health(server_sha: str = SERVER_SHA, core_sha: str = CORE_SHA, status: str = "healthy") -> str:
    return f'{{"status":"{status}","version":"0.5.0","build":{{"server_sha":"{server_sha}","core_sha":"{core_sha}"}}}}'


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    """docker records its calls; curl answers $HEALTH after failing $CURL_FAILS times (a container still starting)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_executable(bin_dir / "docker", '#!/bin/sh\necho "docker $*" >> "$LOG"\n')
    write_executable(
        bin_dir / "curl",
        '#!/bin/sh\necho "curl $*" >> "$LOG"\n'
        'n=$(cat "$LOG.fails" 2>/dev/null || echo 0)\n'
        'if [ "$n" -lt "${CURL_FAILS:-0}" ]; then echo $((n + 1)) > "$LOG.fails"; exit 7; fi\n'
        'printf %s "$HEALTH"\n',
    )
    return bin_dir


def run(stubs: Path, tmp_path: Path, body: str, **env: str):
    return run_with_stub_bin(
        SCRIPT,
        ("img:test", SERVER_SHA, CORE_SHA),
        stubs,
        tmp_path / "log",
        HEALTH=body,
        SMOKE_TRIES="5",
        SMOKE_SLEEP="0",
        **env,
    )


def calls(tmp_path: Path) -> list[str]:
    return recorded_calls(tmp_path / "log", "")


def test_passes_when_health_reports_the_built_shas(stubs: Path, tmp_path: Path) -> None:
    result = run(stubs, tmp_path, health())

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


def test_starts_the_image_with_a_dev_environment_and_removes_the_container(stubs: Path, tmp_path: Path) -> None:
    run(stubs, tmp_path, health())

    (start,) = [call for call in calls(tmp_path) if call.startswith("docker run")]
    assert "img:test" in start
    for variable in ("SECRET_KEY=", "ENCRYPTION_KEY=", "DATABASE_URL="):
        assert variable in start
    assert any(call.startswith("docker rm -f") for call in calls(tmp_path))


def test_holds_no_literal_key_and_makes_fresh_ones_each_run(stubs: Path, tmp_path: Path) -> None:
    # The box audit's repo-secrets check refuses a tracked file that assigns a long key; the throwaway keys are made per run.
    source = SCRIPT.read_text()
    assert not re.search(r"(SECRET_KEY|SESSION_SECRET|ENCRYPTION_KEY)[=:] *[A-Za-z0-9_=+/-]{32,}", source, re.I)

    def keys() -> list[str]:
        (start,) = [call for call in calls(tmp_path) if call.startswith("docker run")]
        return re.findall(r"(?:SECRET_KEY|ENCRYPTION_KEY)=(\S+)", start)

    run(stubs, tmp_path, health())
    first = keys()
    (tmp_path / "log").unlink(missing_ok=True)
    run(stubs, tmp_path, health())
    assert len(first) == 2
    assert all(len(key) >= 32 for key in first)
    assert first != keys()


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (health(server_sha="c" * 40), "server_sha"),
        (health(core_sha="c" * 40), "core_sha"),
        (health(server_sha="unknown", core_sha="unknown"), "server_sha"),
        (health(status="starting"), "status"),
        ("not json", "status"),
    ],
)
def test_fails_when_health_is_not_the_built_image(stubs: Path, tmp_path: Path, body: str, problem: str) -> None:
    result = run(stubs, tmp_path, body)

    assert result.returncode == 1
    assert "FAIL" in result.stdout
    assert problem in result.stdout
    assert any(call.startswith("docker logs") for call in calls(tmp_path))
    assert any(call.startswith("docker rm -f") for call in calls(tmp_path))


def test_waits_for_a_slow_start(stubs: Path, tmp_path: Path) -> None:
    result = run(stubs, tmp_path, health(), CURL_FAILS="3")

    assert result.returncode == 0, result.stdout + result.stderr


def test_fails_when_the_server_never_answers(stubs: Path, tmp_path: Path) -> None:
    result = run(stubs, tmp_path, health(), CURL_FAILS="99")

    assert result.returncode == 1
    assert "did not answer" in result.stdout
    assert len([call for call in calls(tmp_path) if call.startswith("curl")]) == 5


def test_refuses_a_call_without_the_expected_shas(stubs: Path, tmp_path: Path) -> None:
    result = run_with_stub_bin(SCRIPT, ("img:test",), stubs, tmp_path / "log")

    assert result.returncode == 2
    assert "usage" in result.stderr
