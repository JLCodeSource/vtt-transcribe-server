"""The edge image workflow (.github/workflows/edge.yml): the tags it publishes and the rollback docs that name them."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
EDGE_WORKFLOW = ROOT / ".github" / "workflows" / "edge.yml"
AWS_EDGE_DOC = ROOT / "docs" / "AWS_EDGE.md"


def edge_job() -> dict:
    return yaml.safe_load(EDGE_WORKFLOW.read_text())["jobs"]["edge"]


def matrix_by_tag() -> dict[str, dict]:
    return {entry["tag"]: entry for entry in edge_job()["strategy"]["matrix"]["include"]}


def published_tags() -> str:
    """Every tag the workflow can publish: the `tags` of a build step and the image names of any `docker push` or
    `docker tag` command."""
    parts = []
    for step in edge_job()["steps"]:
        if "docker/build-push-action" in step.get("uses", ""):
            parts.append(step["with"]["tags"])
        parts.append(step.get("run", ""))
    return "\n".join(parts)


def step_index(name: str) -> int:
    names = [step.get("name", "") for step in edge_job()["steps"]]
    return names.index(name)


def pushes(step: dict) -> bool:
    return step.get("with", {}).get("push") is True or "docker push" in step.get("run", "")


def test_each_image_also_gets_an_immutable_tag_naming_the_full_commit() -> None:
    assert {tag: entry["sha_tag"] for tag, entry in matrix_by_tag().items()} == {
        "edge": "sha-${{ github.sha }}",
        "edge-local": "edge-local-sha-${{ github.sha }}",
    }


def test_the_sha_tag_is_pushed_beside_the_moving_tag() -> None:
    tags = published_tags()

    assert "${{ env.IMAGE }}:${{ matrix.tag }}" in tags
    assert "${{ env.IMAGE }}:${{ matrix.sha_tag }}" in tags


def test_the_rollback_docs_pin_a_sha_tag_not_a_digest() -> None:
    rollback = AWS_EDGE_DOC.read_text().split("## Rolling back")[1].split("## Image clean-up")[0]

    assert "vtt-edge-sha-tags" not in rollback
    assert "SERVER_IMAGE=ghcr.io/jlcodesource/vtt-transcribe-server:sha-<full sha>" in rollback
    assert "edge-local-sha-<full sha>" in rollback


def test_the_image_is_built_to_the_local_daemon_and_not_pushed_by_the_build() -> None:
    build = edge_job()["steps"][step_index("Build image")]

    assert build["with"]["load"] is True
    assert not pushes(build)
    assert "vtt-edge-smoke" in build["with"]["tags"]


def test_the_built_image_is_smoke_tested_against_the_built_shas_before_anything_is_pushed() -> None:
    steps = edge_job()["steps"]
    smoke = steps[step_index("Smoke-test the built image")]

    assert "scripts/edge-image-smoke.sh" in smoke["run"]
    assert smoke["env"]["BUILD_SHA"] == "${{ github.sha }}"
    assert smoke["env"]["CORE_SHA"] == "${{ steps.core.outputs.sha }}"
    assert not any(pushes(step) for step in steps[: step_index("Smoke-test the built image") + 1])


def test_both_the_moving_and_the_sha_tag_are_pushed_after_the_smoke_test() -> None:
    steps = edge_job()["steps"]
    push = steps[step_index("Push images")]

    assert step_index("Push images") > step_index("Smoke-test the built image")
    assert "docker push ${{ env.IMAGE }}:${{ matrix.tag }}" in push["run"]
    assert "docker push ${{ env.IMAGE }}:${{ matrix.sha_tag }}" in push["run"]
    assert [step for step in steps[step_index("Push images") :] if pushes(step)] == [push]


def smoke_job() -> dict:
    return yaml.safe_load(EDGE_WORKFLOW.read_text())["jobs"]["smoke"]


def smoke_step(name: str) -> dict:
    (step,) = [step for step in smoke_job()["steps"] if step.get("name") == name]
    return step


def test_the_smoke_test_runs_after_the_images_are_published() -> None:
    assert smoke_job()["needs"] == "edge"


def test_the_smoke_job_may_only_read_the_code_and_write_issues() -> None:
    assert smoke_job()["permissions"] == {"contents": "read", "issues": "write"}
    assert "issues" not in edge_job()["permissions"]


def test_the_smoke_job_waits_for_the_box_then_runs_smoke_sh_expecting_the_built_commit() -> None:
    wait = smoke_step("Wait for the box to pick up the build")
    smoke = smoke_step("Smoke-test the edge")

    assert "scripts/edge-smoke-wait.sh" in wait["run"]
    assert "$GITHUB_SHA" in wait["run"]
    assert "deploy/aws-test/smoke.sh" in smoke["run"]
    assert "SMOKE_EXPECT_SERVER_SHA=\"$GITHUB_SHA\"" in smoke["run"]
    assert smoke_job()["steps"].index(wait) < smoke_job()["steps"].index(smoke)


def test_a_failure_reports_through_one_issue_with_the_workflows_own_token() -> None:
    report = smoke_step("Open or update the edge smoke issue")

    assert report["if"] == "failure()"
    assert "scripts/edge-smoke-issue.sh" in report["run"]
    assert report["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert report["env"]["GH_REPO"] == "${{ github.repository }}"


def test_no_smoke_step_reaches_into_the_box() -> None:
    text = "\n".join(step.get("run", "") for step in smoke_job()["steps"])

    for forbidden in ("ssh", "SMOKE_AUDIT", "scp", "aws "):
        assert forbidden not in text
    assert "https://edge.vtt-transcribe.co.uk" in smoke_job()["env"]["EDGE_URL"]
