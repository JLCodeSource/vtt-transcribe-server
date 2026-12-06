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
    """Every tag the workflow can publish, as the text of its build-and-push step's `tags` input."""
    steps = [step for step in edge_job()["steps"] if "docker/build-push-action" in step.get("uses", "")]
    return "\n".join(step["with"]["tags"] for step in steps)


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
