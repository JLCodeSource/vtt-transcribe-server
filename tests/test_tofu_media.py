"""tofu/media.tf: production's media bucket, the box role's access to it and the PostgreSQL data volume.

Bead vtt-storage-capacity. No user data on the OS drive: uploads live in a private, versioned bucket, the database
on its own encrypted EBS volume.
"""

import json
import re

from tests import TOFU_DIR, tofu_resource

MEDIA = (TOFU_DIR / "media.tf").read_text()


def block(rtype: str, name: str) -> str:
    return tofu_resource(MEDIA, rtype, name)


def test_the_media_bucket_is_named_from_the_account_and_cannot_be_destroyed_by_accident() -> None:
    body = block("aws_s3_bucket", "media")

    assert 'bucket = "vtt-media-${data.aws_caller_identity.backups.account_id}"' in body
    assert "prevent_destroy = true" in body


def test_the_media_bucket_is_private_encrypted_versioned_and_tls_only() -> None:
    assert 'status = "Enabled"' in block("aws_s3_bucket_versioning", "media")
    assert 'sse_algorithm = "AES256"' in block("aws_s3_bucket_server_side_encryption_configuration", "media")
    assert 'object_ownership = "BucketOwnerEnforced"' in block("aws_s3_bucket_ownership_controls", "media")
    access = block("aws_s3_bucket_public_access_block", "media")
    for setting in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
        assert re.search(rf"{setting}\s*=\s*true", access)
    policy = block("aws_s3_bucket_policy", "media")
    assert '"aws:SecureTransport" = "false"' in policy
    assert 'Effect    = "Deny"' in policy


def test_deleted_media_is_gone_within_a_week_and_nothing_expires_while_current() -> None:
    """The app deletes the current version; the noncurrent copy is a short safety net, well inside the 30-day backups."""
    body = block("aws_s3_bucket_lifecycle_configuration", "media")

    assert re.search(r"noncurrent_days\s*=\s*7\b", body)
    assert "expired_object_delete_marker = true" in body
    assert "abort_incomplete_multipart_upload" in body
    assert not re.search(r"expiration \{\s*days", body)  # the app's retention decides when current media goes


def _statements() -> list[dict]:
    body = block("aws_iam_role_policy", "media")
    assert "role = aws_iam_role.box.id" in body
    actions = re.findall(r"Action\s*=\s*(\[[^\]]*\])", body)
    return [{"actions": json.loads(a)} for a in actions]


def test_the_box_may_read_write_and_delete_media_but_never_destroy_old_versions() -> None:
    body = block("aws_iam_role_policy", "media")
    granted = {action for statement in _statements() for action in statement["actions"]}

    assert granted == {"s3:ListBucket", "s3:GetObject", "s3:PutObject", "s3:DeleteObject"}
    assert '"${aws_s3_bucket.media.arn}/users/*"' in body  # objects only under users/
    assert '"s3:prefix" = ["users/*"]' in body  # and listing only there
    assert "DeleteObjectVersion" not in body
    assert "s3:*" not in body


def test_the_bucket_name_is_an_output_for_the_operator() -> None:
    assert re.search(r'output "media_bucket" \{\s*value = aws_s3_bucket.media.bucket', MEDIA)


MAIN = (TOFU_DIR / "main.tf").read_text()


def test_postgresql_gets_its_own_small_encrypted_gp3_volume_beside_the_box() -> None:
    volume = block("aws_ebs_volume", "pgdata")

    assert "availability_zone = aws_instance.vtt.availability_zone" in volume
    assert 'type              = "gp3"' in volume
    assert "size              = var.pg_volume_gb" in volume
    assert "encrypted         = true" in volume
    assert '"vtt-backup" = "daily"' in volume  # the existing DLM policy snapshots it too
    assert "prevent_destroy = true" in volume
    assert re.search(r'variable "pg_volume_gb" \{[^}]*default\s*=\s*5\b', MEDIA, flags=re.DOTALL)


def test_the_volume_is_attached_to_the_box() -> None:
    attachment = block("aws_volume_attachment", "pgdata")

    assert "volume_id   = aws_ebs_volume.pgdata.id" in attachment
    assert "instance_id = aws_instance.vtt.id" in attachment
    assert 'device_name = "/dev/sdf"' in attachment


def test_containers_can_reach_the_instance_role_one_hop_away_with_a_token_only() -> None:
    """The production server runs in a bridged container: IMDSv2 must allow 2 hops (the guard limits which container)."""
    metadata = re.search(r"metadata_options \{(.*?)\}", MAIN, flags=re.DOTALL)

    assert metadata
    assert re.search(r'http_tokens\s*=\s*"required"', metadata.group(1))
    assert re.search(r"http_put_response_hop_limit\s*=\s*2\b", metadata.group(1))
