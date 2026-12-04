"""deploy/aws-test/smoke.sh: the live checks run after each edge auto-deploy. Never touches a real box (curl is stubbed)."""

import subprocess

from tests import AWS_TEST_DIR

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


MAINTENANCE_PAGE = "<title>Down for maintenance</title><h1>vtt-transcribe is down for maintenance</h1>"


def test_caddys_maintenance_page_is_recognised() -> None:
    assert run_check("is_maintenance", "503", MAINTENANCE_PAGE).returncode == 0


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
