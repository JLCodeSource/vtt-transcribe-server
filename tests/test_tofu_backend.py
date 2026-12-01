"""The box's OpenTofu state lives in a private S3 bucket (deploy/aws-test/tofu/backend.tf).

Nothing account-specific is committed: bucket, key and region come from an untracked backend.hcl at `tofu init`.
"""

import re

from tests import AWS_TEST_DIR

TOFU = AWS_TEST_DIR / "tofu"
BACKEND = (TOFU / "backend.tf").read_text()


def test_state_is_kept_in_an_s3_backend() -> None:
    assert re.search(r'backend\s+"s3"\s*\{', BACKEND)


def test_native_s3_locking_is_on_without_dynamodb() -> None:
    assert re.search(r"use_lockfile\s*=\s*true", BACKEND)
    assert "dynamodb" not in BACKEND.lower()


def test_state_is_encrypted_at_rest() -> None:
    assert re.search(r"\bencrypt\s*=\s*true", BACKEND)


def test_native_locking_needs_opentofu_1_10() -> None:
    assert re.search(r'required_version\s*=\s*">=\s*1\.10"', BACKEND)


def test_no_account_specific_value_is_committed() -> None:
    for argument in ("bucket", "key", "region", "profile", "access_key", "secret_key"):
        assert not re.search(rf"^\s*{argument}\s*=", BACKEND, re.MULTILINE), argument
    assert not re.search(r"\b\d{12}\b", BACKEND)


def test_the_example_backend_file_shows_what_to_fill_in() -> None:
    example = (TOFU / "backend.hcl.example").read_text()

    for argument in ("bucket", "key", "region"):
        assert re.search(rf"^{argument}\s*=", example, re.MULTILINE), argument


def test_the_real_backend_file_is_git_ignored() -> None:
    assert "backend.hcl" in (TOFU / ".gitignore").read_text().splitlines()
