# Backups of PRODUCTION (bead vtt-o7j): a private S3 bucket that holds the nightly dump and files, the role the box uses
# to write to it, and daily EBS snapshots. Edge is test data and is not backed up. The script that fills the bucket is
# deploy/aws-test/backup-prod.sh; the restore drill is in docs/AWS_EDGE.md ("Backups and restore").
#
# Retention: backups expire 30 days after they are written (the privacy notice in the README says 30 days), and a deleted
# job or account therefore leaves the backups within about 32 days. EBS snapshots keep 7 days, inside that.
# Cost (London, 2026): S3 is a few cents a month at this size; EBS snapshots are incremental, about $1 a month; DLM is free.

data "aws_caller_identity" "backups" {}

resource "aws_s3_bucket" "backups" {
  bucket = "vtt-backups-${data.aws_caller_identity.backups.account_id}" # derived from the account id: none is in the repo

  # The only off-box copy of production's data: never let a stray `destroy` remove it.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id
  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3 (AES-256, keys managed by S3): no key to lose and no per-request KMS cost. The dump holds hashed passwords and
# encrypted keys only, and the bucket is private to this account.
resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "backups" {
  bucket = aws_s3_bucket.backups.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "TlsOnly"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.backups.arn, "${aws_s3_bucket.backups.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.backups]
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  # Versioning is on, so expiring the current version leaves a delete marker and a noncurrent version: remove both.
  depends_on = [aws_s3_bucket_versioning.backups]

  rule {
    id     = "expire-backups"
    status = "Enabled"
    filter {}

    expiration {
      days = 30
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 2
    }
  }

  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}

    expiration {
      expired_object_delete_marker = true
    }
  }
}

# The role the box runs as. It can put, list and get backups and nothing else: no delete, so a compromised box cannot
# wipe them (versioning would keep them anyway). Other work that needs AWS from the box adds its own policy to this role.
resource "aws_iam_role" "box" {
  name = "vtt-box"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "backups" {
  name = "vtt-backups-write-read"
  role = aws_iam_role.box.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ListBucket"
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource = aws_s3_bucket.backups.arn
      },
      {
        Sid      = "PutAndGetObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = "${aws_s3_bucket.backups.arn}/*"
      },
    ]
  })
}

resource "aws_iam_instance_profile" "box" {
  name = "vtt-box"
  role = aws_iam_role.box.name
}

# The profile is attached with iam_instance_profile on aws_instance.vtt in main.tf (an in-place change: no replacement).

# Daily EBS snapshots of the root volume (the whole box: both stacks' Docker volumes). Incremental, 7 kept.
# The root volume's "vtt-backup" = "daily" tag is set on aws_instance.vtt's root_block_device (main.tf): a separate
# aws_ec2_tag fought those tags, and every later plan would strip it. Forget that resource without deleting the tag.
removed {
  from = aws_ec2_tag.root_volume_backup
  lifecycle {
    destroy = false
  }
}

resource "aws_iam_role" "dlm" {
  name = "vtt-dlm"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "dlm.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "dlm" {
  role       = aws_iam_role.dlm.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSDataLifecycleManagerServiceRole"
}

resource "aws_dlm_lifecycle_policy" "ebs" {
  description        = "vtt daily snapshots of the box volume - 7 kept"
  execution_role_arn = aws_iam_role.dlm.arn
  state              = "ENABLED"

  policy_details {
    resource_types = ["VOLUME"]
    target_tags    = { "vtt-backup" = "daily" }

    schedule {
      name = "daily"
      create_rule {
        interval      = 24
        interval_unit = "HOURS"
        times         = ["03:00"]
      }
      retain_rule {
        count = 7
      }
      copy_tags = true
    }
  }
}

output "backup_bucket" {
  value = aws_s3_bucket.backups.bucket
}
