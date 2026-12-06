"""deploy/aws-test/smoke.sh: the live checks run after each edge auto-deploy. Never touches a real box (curl is stubbed)."""

import shutil
import subprocess
from pathlib import Path

from tests import AWS_TEST_DIR, write_executable

LIB = AWS_TEST_DIR / "smoke-lib.sh"
AUDIT_LIB = AWS_TEST_DIR / "audit-lib.sh"

HEALTHY = '{"status":"healthy","version":"0.4.0","core_version":"1.2.3","build":{"server_sha":"aaa1111","core_sha":"bbb2222"}}'


def run_check(check: str, status: str, body: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run one smoke-lib.sh check on a probe's status and body, the way smoke.sh does."""
    script = f'. "{AUDIT_LIB}"; . "{LIB}"; printf %s "$BODY" | {check} {status}'
    return subprocess.run(
        ["/bin/sh", "-c", script],
        capture_output=True,
        text=True,
        env={"BODY": body, "PATH": "/usr/bin:/bin", **env},
        check=False,
    )


def test_a_healthy_answer_passes_and_reports_both_build_shas() -> None:
    result = run_check("check_health", "200", HEALTHY)
    assert result.stdout.startswith("PASS health:")
    assert "aaa1111" in result.stdout
    assert "bbb2222" in result.stdout
    assert result.returncode == 0


def test_health_fails_on_a_bad_status() -> None:
    result = run_check("check_health", "502", "Bad Gateway")
    assert result.stdout.startswith("FAIL health:")
    assert "502" in result.stdout
    assert result.returncode == 1


def test_health_fails_when_the_server_is_not_healthy() -> None:
    result = run_check("check_health", "200", HEALTHY.replace("healthy", "degraded"))
    assert result.stdout.startswith("FAIL health:")
    assert result.returncode == 1


def test_health_fails_when_a_build_sha_is_unknown() -> None:
    """An image built without BUILD_SHA / CORE_SHA reports 'unknown': the deploy cannot be tied to a commit."""
    result = run_check("check_health", "200", HEALTHY.replace("bbb2222", "unknown"))
    assert result.stdout.startswith("FAIL health:")
    assert "core_sha" in result.stdout
    assert result.returncode == 1


def test_health_fails_when_the_server_sha_is_not_the_one_just_built() -> None:
    result = run_check("check_health", "200", HEALTHY, SMOKE_EXPECT_SERVER_SHA="ccc3333")
    assert result.stdout.startswith("FAIL health:")
    assert "ccc3333" in result.stdout
    assert result.returncode == 1


def test_health_accepts_the_expected_server_sha_as_a_prefix() -> None:
    """CI knows the full commit SHA; the image reports whatever length its build set."""
    result = run_check("check_health", "200", HEALTHY, SMOKE_EXPECT_SERVER_SHA="aaa1111ffffffffff")
    assert result.stdout.startswith("PASS health:")


SHELL_PAGE = (
    '<!doctype html><title>VTT Transcribe</title><div id="app"></div><script type="module" src="/assets/x.js"></script>'
)


def test_the_sign_in_page_passes_when_the_web_ui_shell_is_served() -> None:
    result = run_check("check_signin", "200", SHELL_PAGE)
    assert result.stdout.startswith("PASS signin:")
    assert result.returncode == 0


def test_the_sign_in_page_fails_on_a_bad_status() -> None:
    result = run_check("check_signin", "502", "Bad Gateway")
    assert result.stdout.startswith("FAIL signin:")
    assert "502" in result.stdout
    assert result.returncode == 1


def test_the_sign_in_page_fails_when_the_answer_is_not_the_web_ui() -> None:
    """A 200 that is not the app (an API-only image, Caddy's own page) leaves nobody able to sign in."""
    result = run_check("check_signin", "200", '{"message":"vtt-transcribe server"}')
    assert result.stdout.startswith("FAIL signin:")
    assert result.returncode == 1


def test_a_token_route_refuses_a_request_without_one() -> None:
    for status in ("401", "403"):
        result = run_check("check_api_refusal", status, "")
        assert result.stdout.startswith("PASS api-auth:"), status
        assert result.returncode == 0


def test_an_api_route_that_answers_without_a_token_fails() -> None:
    result = run_check("check_api_refusal", "200", "")
    assert result.stdout.startswith("FAIL api-auth:")
    assert "200" in result.stdout
    assert result.returncode == 1


def test_an_api_that_is_down_or_gone_does_not_count_as_a_refusal() -> None:
    """502 and 404 are 'not refused': the route is not there to refuse anything."""
    for status in ("404", "500", "502", "503", ""):
        result = run_check("check_api_refusal", status, "")
        assert result.stdout.startswith("FAIL api-auth:"), status
        assert result.returncode == 1


MAINTENANCE_PAGE = '<title>vtt-transcribe: down for maintenance</title><body class="prod" data-vtt-maintenance>'
EDGE_MAINTENANCE_PAGE = '<title>vtt-transcribe: test environment</title><body class="edge" data-vtt-maintenance>'


def test_caddys_maintenance_page_is_recognised() -> None:
    assert run_check("is_maintenance", "503", MAINTENANCE_PAGE).returncode == 0


def test_edges_maintenance_page_is_recognised_though_it_never_says_down_for_maintenance() -> None:
    assert run_check("is_maintenance", "503", EDGE_MAINTENANCE_PAGE).returncode == 0


def test_a_503_that_is_not_the_maintenance_page_is_not_maintenance() -> None:
    """A crashed upstream also answers 503: that is a failure, not a switch somebody turned on."""
    assert run_check("is_maintenance", "503", "upstream unavailable").returncode == 1


def test_the_maintenance_page_with_a_200_is_not_maintenance() -> None:
    assert run_check("is_maintenance", "200", MAINTENANCE_PAGE).returncode == 1


def test_in_maintenance_a_route_that_answers_503_passes() -> None:
    result = run_check("check_maintenance_503 signin", "503", "")
    assert result.stdout.startswith("PASS signin:")
    assert "maintenance" in result.stdout
    assert result.returncode == 0


def test_in_maintenance_a_route_that_still_answers_fails() -> None:
    """Maintenance must hold everything back except /health: a 200 means the switch leaks."""
    result = run_check("check_maintenance_503 api-auth", "401", "")
    assert result.stdout.startswith("FAIL api-auth:")
    assert "401" in result.stdout
    assert result.returncode == 1


SMOKE = AWS_TEST_DIR / "smoke.sh"
# Stand-in for curl: answers from files in $STUB_DIR named after the path ("/" is "_", "/health" is "_health"), writing
# the body where -o says and printing the status for -w. A path with no files is a connection that failed.
STUB_CURL = r"""#!/bin/sh
for arg; do url=$arg; done
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
path=$(printf %s "$url" | sed 's#^[a-z]*://[^/]*##')
name=$(printf %s "${path:-/}" | tr / _)
[ -f "$STUB_DIR/$name.code" ] || { printf 000; exit 7; }
cat "$STUB_DIR/$name.body" > "$out"
cat "$STUB_DIR/$name.code"
"""
STUB_AUDIT = '#!/bin/sh\necho "audit $*" >> "$STUB_DIR/audit-calls"\necho "$STUB_AUDIT_OUT"\nexit "${STUB_AUDIT_EXIT:-0}"\n'
LIVE = {"_": (200, SHELL_PAGE), "_health": (200, HEALTHY), "_api_profile": (401, '{"detail":"Not authenticated"}')}


def run_smoke(tmp_path: Path, answers: dict[str, tuple[int, str]], **env: str) -> subprocess.CompletedProcess[str]:
    """Run smoke.sh (copied beside stub audit.sh) against stubbed curl answers; nothing touches the network."""
    box = tmp_path / "box"
    box.mkdir()
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in ("smoke.sh", "smoke-lib.sh", "audit-lib.sh"):
        shutil.copy(AWS_TEST_DIR / name, box / name)
    scratch = tmp_path / "tmp"  # private TMPDIR: the run never shares /tmp (or its fate) with another test
    scratch.mkdir()
    write_executable(box / "audit.sh", STUB_AUDIT)
    write_executable(stubs / "curl", STUB_CURL)
    for name, (code, body) in answers.items():
        (stubs / f"{name}.code").write_text(str(code))
        (stubs / f"{name}.body").write_text(body)
    return subprocess.run(
        ["/bin/sh", str(box / "smoke.sh"), "https://edge.example"],
        capture_output=True,
        text=True,
        env={"PATH": f"{stubs}:/usr/bin:/bin", "STUB_DIR": str(stubs), "TMPDIR": str(scratch), **env},
        check=False,
    )


def test_a_live_edge_passes_every_probe(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, LIVE)
    for line in ("PASS health:", "PASS signin:", "PASS api-auth:", "3 passed, 0 failed"):
        assert line in result.stdout
    assert result.returncode == 0


def test_a_failed_probe_fails_the_smoke_test(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, {**LIVE, "_health": (502, "Bad Gateway")})
    assert "FAIL health:" in result.stdout
    assert "PASS signin:" in result.stdout
    assert result.returncode == 1


def test_an_unreachable_edge_fails_every_probe(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, {})
    assert result.stdout.count("FAIL ") == 3
    assert result.returncode == 1


def test_maintenance_mode_passes_when_only_health_answers(tmp_path: Path) -> None:
    held = (503, MAINTENANCE_PAGE)
    result = run_smoke(tmp_path, {"_": held, "_health": (200, HEALTHY), "_api_profile": held})
    assert "PASS maintenance:" in result.stdout
    assert "PASS signin:" in result.stdout
    assert "PASS api-auth:" in result.stdout
    assert result.returncode == 0


def test_maintenance_mode_with_the_new_build_sha_in_health_is_green(tmp_path: Path) -> None:
    """The post-publish CI smoke test expects the commit it just built while edge sits in maintenance."""
    held = (503, MAINTENANCE_PAGE)
    result = run_smoke(
        tmp_path,
        {"_": held, "_health": (200, HEALTHY), "_api_profile": held},
        SMOKE_EXPECT_SERVER_SHA="aaa1111" + "f" * 33,
    )
    assert "PASS maintenance:" in result.stdout
    assert "PASS health:" in result.stdout
    assert result.returncode == 0


def test_maintenance_mode_with_an_older_build_sha_in_health_is_red(tmp_path: Path) -> None:
    held = (503, MAINTENANCE_PAGE)
    result = run_smoke(
        tmp_path,
        {"_": held, "_health": (200, HEALTHY), "_api_profile": held},
        SMOKE_EXPECT_SERVER_SHA="c" * 40,
    )
    assert "FAIL health:" in result.stdout
    assert result.returncode == 1


def test_maintenance_mode_still_needs_a_healthy_server(tmp_path: Path) -> None:
    held = (503, MAINTENANCE_PAGE)
    result = run_smoke(tmp_path, {"_": held, "_health": (502, "Bad Gateway"), "_api_profile": held})
    assert "FAIL health:" in result.stdout
    assert result.returncode == 1


def test_maintenance_mode_fails_when_a_route_leaks(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, {**LIVE, "_": (503, MAINTENANCE_PAGE)})
    assert "FAIL api-auth:" in result.stdout
    assert result.returncode == 1


def test_a_503_without_the_maintenance_page_is_a_failure(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, {**LIVE, "_": (503, "upstream unavailable")})
    assert "FAIL signin:" in result.stdout
    assert "PASS maintenance:" not in result.stdout
    assert result.returncode == 1


def test_the_audit_runs_only_when_a_host_is_given(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, LIVE)
    assert not (tmp_path / "stubs" / "audit-calls").exists()
    assert result.returncode == 0


def test_a_failing_audit_check_fails_the_smoke_test(tmp_path: Path) -> None:
    """audit.sh is run, not repeated: its FAIL lines are shown and its exit status decides."""
    result = run_smoke(
        tmp_path, LIVE, SMOKE_AUDIT_HOST="192.0.2.1", STUB_AUDIT_EXIT="1", STUB_AUDIT_OUT="FAIL ports: 8000 open"
    )
    assert (tmp_path / "stubs" / "audit-calls").read_text().startswith("audit 192.0.2.1")
    assert "FAIL ports: 8000 open" in result.stdout
    assert "FAIL audit:" in result.stdout
    assert result.returncode == 1


def test_a_passing_audit_keeps_the_smoke_test_green(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, LIVE, SMOKE_AUDIT_HOST="192.0.2.1", STUB_AUDIT_OUT="PASS ports: ok")
    assert "PASS audit:" in result.stdout
    assert result.returncode == 0


def test_smoke_fails_loudly_when_it_cannot_make_its_temp_files(tmp_path: Path) -> None:
    """A failed mktemp must stop the run, not carry on with an empty path and report a bogus verdict."""
    result = run_smoke(tmp_path, LIVE, TMPDIR=str(tmp_path / "gone"))
    assert "mktemp" in result.stderr
    assert "passed" not in result.stdout
    assert result.returncode != 0
