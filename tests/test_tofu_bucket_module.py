"""tofu/modules/private_bucket: the hardening the backup and media buckets share, written once (bead vtt-tofu-bucket-module).

Both buckets call the module; `moved` blocks map each existing state address onto it, so a plan shows no add and no destroy.
"""

import re

from tests import TOFU_DIR, tofu_resource

MODULE_DIR = TOFU_DIR / "modules" / "private_bucket"
MODULE = (MODULE_DIR / "main.tf").read_text()
CALLERS = {"backups": (TOFU_DIR / "backups.tf").read_text(), "media": (TOFU_DIR / "media.tf").read_text()}
# The resource types that made up each bucket, and so the state addresses that move into the module.
BUCKET_TYPES = (
    "aws_s3_bucket",
    "aws_s3_bucket_ownership_controls",
    "aws_s3_bucket_public_access_block",
    "aws_s3_bucket_versioning",
    "aws_s3_bucket_server_side_encryption_configuration",
    "aws_s3_bucket_policy",
    "aws_s3_bucket_lifecycle_configuration",
)


def block(rtype: str) -> str:
    return tofu_resource(MODULE, rtype, "this")


def test_the_module_holds_each_bucket_resource_once() -> None:
    for rtype in BUCKET_TYPES:
        assert len(re.findall(rf'^resource "{rtype}" "this"', MODULE, flags=re.MULTILINE)) == 1, rtype


def test_the_module_makes_the_bucket_private_encrypted_versioned_and_tls_only() -> None:
    assert "prevent_destroy = true" in block("aws_s3_bucket")
    assert 'status = "Enabled"' in block("aws_s3_bucket_versioning")
    assert 'sse_algorithm = "AES256"' in block("aws_s3_bucket_server_side_encryption_configuration")
    assert 'object_ownership = "BucketOwnerEnforced"' in block("aws_s3_bucket_ownership_controls")
    access = block("aws_s3_bucket_public_access_block")
    for setting in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
        assert re.search(rf"{setting}\s*=\s*true", access)
    policy = block("aws_s3_bucket_policy")
    assert '"aws:SecureTransport" = "false"' in policy
    assert 'Effect    = "Deny"' in policy


def test_the_module_removes_old_versions_and_expired_delete_markers() -> None:
    body = block("aws_s3_bucket_lifecycle_configuration")

    assert "noncurrent_version_expiration" in body
    assert "expired_object_delete_marker = true" in body
    assert "abort_incomplete_multipart_upload" in body


def test_each_bucket_calls_the_module_and_keeps_no_bucket_resource_of_its_own() -> None:
    for name, text in CALLERS.items():
        call = re.search(rf'^module "{name}_bucket" \{{(.*?)^\}}', text, flags=re.DOTALL | re.MULTILINE)
        assert call, f"{name}.tf does not call the module"
        assert re.search(r'source\s*=\s*"\./modules/private_bucket"', call.group(1))
        for rtype in BUCKET_TYPES:
            assert f'resource "{rtype}" "{name}"' not in text


def test_every_moved_resource_has_a_moved_block_into_its_module() -> None:
    """Without these, the plan would destroy the live buckets (and, with prevent_destroy, refuse) and create new ones."""
    for name, text in CALLERS.items():
        moved = re.findall(r"^moved \{(.*?)^\}", text, flags=re.DOTALL | re.MULTILINE)
        pairs = {
            (m.group(1), m.group(2))
            for body in moved
            if (m := re.search(r"from\s*=\s*(\S+)\s+to\s*=\s*(\S+)", body))
        }
        for rtype in BUCKET_TYPES:
            assert (f"{rtype}.{name}", f"module.{name}_bucket.{rtype}.this") in pairs, f"{name}: {rtype}"
