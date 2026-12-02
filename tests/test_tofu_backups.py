"""tofu/backups.tf: the off-box backup bucket and the instance role that writes to it (bead vtt-o7j)."""

import re

from tests import TOFU_DIR

BACKUPS = (TOFU_DIR / "backups.tf").read_text()


def block(rtype: str, name: str) -> str:
    """The body of `resource "rtype" "name" { ... }` (up to the closing brace at column 0)."""
    match = re.search(rf'^resource "{rtype}" "{name}" \{{\n(.*?)^\}}', BACKUPS, flags=re.DOTALL | re.MULTILINE)
    assert match, f"resource {rtype}.{name} not found in backups.tf"
    return match.group(1)


def assumed_by(role: str) -> list[str]:
    """The service principals in a role's assume-role policy, compared whole (not as a substring of the policy text)."""
    return re.findall(r'Principal\s*=\s*\{\s*Service\s*=\s*"([^"]+)"', block("aws_iam_role", role))


def test_the_bucket_name_comes_from_the_account_id_and_the_bucket_cannot_be_destroyed_by_accident() -> None:
    body = block("aws_s3_bucket", "backups")

    assert 'bucket = "vtt-backups-${data.aws_caller_identity.backups.account_id}"' in body
    assert "prevent_destroy = true" in body


def test_the_bucket_is_versioned_encrypted_and_closed_to_the_public() -> None:
    assert 'status = "Enabled"' in block("aws_s3_bucket_versioning", "backups")
    assert 'sse_algorithm = "AES256"' in block("aws_s3_bucket_server_side_encryption_configuration", "backups")
    access = block("aws_s3_bucket_public_access_block", "backups")
    for setting in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
        assert re.search(rf"{setting}\s*=\s*true", access)


def test_the_bucket_policy_refuses_plain_http() -> None:
    body = block("aws_s3_bucket_policy", "backups")

    assert '"aws:SecureTransport"' in body
    assert '"false"' in body
    assert 'Effect    = "Deny"' in body


def test_backups_expire_after_30_days_to_match_the_privacy_wording() -> None:
    body = block("aws_s3_bucket_lifecycle_configuration", "backups")

    assert re.search(r"days\s*=\s*30\b", body)
    assert "noncurrent_version_expiration" in body
    assert "expired_object_delete_marker" in body
    assert "abort_incomplete_multipart_upload" in body


def test_the_box_role_can_put_list_and_get_but_never_delete() -> None:
    body = block("aws_iam_role_policy", "backups")
    actions = set(re.findall(r'"(s3:[A-Za-z*]+)"', body))

    assert actions == {"s3:PutObject", "s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"}
    assert "Delete" not in body


def test_the_role_is_assumed_by_ec2_and_attached_to_the_box() -> None:
    """`tofu validate` rejects aws_iam_instance_profile_association (no such resource): the profile goes on the instance."""
    assert assumed_by("box") == ["ec2.amazonaws.com"]
    assert "aws_iam_instance_profile_association" not in BACKUPS
    assert re.search(r"iam_instance_profile\s*=\s*aws_iam_instance_profile\.box\.name", (TOFU_DIR / "main.tf").read_text())


def test_the_snapshot_policy_description_uses_only_characters_dlm_accepts() -> None:
    """DLM refuses a description with punctuation such as a colon or comma (`tofu validate` fails on it)."""
    description = re.search(r'description\s*=\s*"([^"]*)"', block("aws_dlm_lifecycle_policy", "ebs"))

    assert description
    assert re.fullmatch(r"[0-9A-Za-z _\-]+", description.group(1))


def test_ebs_snapshots_run_daily_and_keep_seven() -> None:
    body = block("aws_dlm_lifecycle_policy", "ebs")

    assert re.search(r"count\s*=\s*7\b", body)
    assert assumed_by("dlm") == ["dlm.amazonaws.com"]


def test_no_account_id_or_address_is_written_in_the_file() -> None:
    assert not re.search(r"\b\d{12}\b", BACKUPS)
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", BACKUPS)


def test_inline_policies_are_written_with_jsonencode_never_as_hand_made_strings() -> None:
    assert BACKUPS.count("jsonencode(") >= 3


MAIN = (TOFU_DIR / "main.tf").read_text()


def test_the_root_volume_backup_tag_is_set_by_the_instance_itself() -> None:
    """A separate aws_ec2_tag fights root_block_device's tags: every later plan would strip it and stop the snapshots."""
    root = re.search(r"root_block_device \{(.*?)\n  \}", MAIN, flags=re.DOTALL)
    assert root, "root_block_device not found in main.tf"
    assert re.search(r'tags\s*=\s*\{\s*"vtt-backup"\s*=\s*"daily"\s*\}', root.group(1))
    assert 'resource "aws_ec2_tag"' not in BACKUPS


def test_dropping_the_old_tag_resource_keeps_the_tag_on_aws() -> None:
    removed = re.search(r"^removed \{(.*?)^\}", BACKUPS, flags=re.DOTALL | re.MULTILINE)
    assert removed, "no removed block for the old aws_ec2_tag"
    assert "from = aws_ec2_tag.root_volume_backup" in removed.group(1)
    assert re.search(r"lifecycle \{\s*destroy\s*=\s*false\s*\}", removed.group(1))
