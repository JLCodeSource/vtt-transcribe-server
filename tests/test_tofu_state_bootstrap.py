"""state-bootstrap/ creates the S3 bucket that holds the box's OpenTofu state, and nothing else."""

import re

from tests import TOFU_DIR

BOOTSTRAP = TOFU_DIR / "state-bootstrap"
MAIN = (BOOTSTRAP / "main.tf").read_text()


def test_the_bucket_name_comes_from_the_aws_account_id() -> None:
    assert 'data "aws_caller_identity" "current"' in MAIN
    assert re.search(r'bucket\s*=\s*"vtt-tofu-state-\$\{data\.aws_caller_identity\.current\.account_id\}"', MAIN)


def test_no_account_id_or_personal_value_is_hard_coded() -> None:
    assert not re.search(r"\b\d{12}\b", MAIN)
    assert "@" not in MAIN


def test_the_bucket_cannot_be_destroyed_by_accident() -> None:
    assert re.search(r"prevent_destroy\s*=\s*true", MAIN)


def test_versioning_is_on() -> None:
    assert re.search(r'resource "aws_s3_bucket_versioning".*?status\s*=\s*"Enabled"', MAIN, re.DOTALL)


def test_objects_are_encrypted_at_rest() -> None:
    assert re.search(
        r'resource "aws_s3_bucket_server_side_encryption_configuration".*?sse_algorithm\s*=\s*"AES256"', MAIN, re.DOTALL
    )


def test_every_kind_of_public_access_is_blocked() -> None:
    block = re.search(r'resource "aws_s3_bucket_public_access_block" "state" \{(.*?)\n\}', MAIN, re.DOTALL)
    assert block
    for setting in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
        assert re.search(rf"{setting}\s*=\s*true", block.group(1)), setting


def test_the_bucket_policy_refuses_anything_but_tls_on_the_bucket_and_its_objects() -> None:
    assert re.search(r'resource "aws_s3_bucket_policy"', MAIN)
    assert '"aws:SecureTransport"' in MAIN
    assert re.search(r'Effect\s*=\s*"Deny"', MAIN)
    assert "aws_s3_bucket.state.arn," in MAIN
    assert '"${aws_s3_bucket.state.arn}/*"' in MAIN


def test_old_versions_expire_after_90_days() -> None:
    assert re.search(r"noncurrent_version_expiration\s*\{[^}]*noncurrent_days\s*=\s*90", MAIN, re.DOTALL)


def test_acls_are_disabled() -> None:
    assert re.search(r'object_ownership\s*=\s*"BucketOwnerEnforced"', MAIN)


def test_the_bucket_name_is_an_output() -> None:
    assert re.search(r'output "bucket"', MAIN)
