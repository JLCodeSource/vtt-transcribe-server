# Production media and the PostgreSQL data volume (bead vtt-storage-capacity): no user data on the box's OS drive.
#
# Uploaded audio lives in a private bucket the production server reads and writes through the box's role
# (VTT_MEDIA_STORE=s3, vtt_server/media.py); the box keeps only a processing cache that is safe to lose. The app deletes
# objects when a job is deleted, expires or is orphaned, or its account is deleted. The bucket is versioned, so a delete
# leaves a noncurrent copy for 7 days: a safety net against a bug or a compromised box (the role cannot delete versions),
# well inside the 30 days the privacy notice gives for backups.
# Cost (London, 2026): S3 Standard about USD 0.024 per GB-month; requests are negligible at this size.

resource "aws_s3_bucket" "media" {
  bucket = "vtt-media-${data.aws_caller_identity.backups.account_id}" # derived from the account id: none is in the repo

  # Production's uploads: never let a stray `destroy` remove them.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "media" {
  bucket = aws_s3_bucket.media.id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_public_access_block" "media" {
  bucket                  = aws_s3_bucket.media.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "media" {
  bucket = aws_s3_bucket.media.id
  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3, as for backups: no key to manage and no per-request KMS cost; the bucket is private to this account.
resource "aws_s3_bucket_server_side_encryption_configuration" "media" {
  bucket = aws_s3_bucket.media.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "media" {
  bucket = aws_s3_bucket.media.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "TlsOnly"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.media.arn, "${aws_s3_bucket.media.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.media]
}

resource "aws_s3_bucket_lifecycle_configuration" "media" {
  bucket     = aws_s3_bucket.media.id
  depends_on = [aws_s3_bucket_versioning.media]

  # Current objects never expire here: the app's retention (per job, the user's choice) decides when they go.
  rule {
    id     = "drop-deleted-media"
    status = "Enabled"
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 7
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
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

# The box's role (backups.tf) may list, read, write and delete media under users/, and nothing else: deleting is how
# retention and account deletion work, but without s3:DeleteObjectVersion the noncurrent copies survive their 7 days.
resource "aws_iam_role_policy" "media" {
  name = "vtt-box-media"
  role = aws_iam_role.box.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListUsersPrefix"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = aws_s3_bucket.media.arn
        Condition = { StringLike = { "s3:prefix" = ["users/*"] } }
      },
      {
        Sid      = "ReadWriteDeleteMedia"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${aws_s3_bucket.media.arn}/users/*"
      },
    ]
  })
}

output "media_bucket" {
  value = aws_s3_bucket.media.bucket
}

# PostgreSQL's data directory lives on its own encrypted gp3 volume, not on the root disk. mount-data-volume.sh (run by
# harden-host.sh: user_data on a new box, deploy.sh on the existing one) formats it once, labels it vtt-pgdata and mounts
# it at /srv/vtt-pgdata; compose.prod.yml binds /srv/vtt-pgdata/pgdata, which exists only on the volume.
# Cost (London, 2026): gp3 about USD 0.093 per GB-month, so 5 GB is about USD 0.46 a month; its daily snapshots (the
# "vtt-backup" tag puts it in the DLM policy in backups.tf) are incremental and cost cents.
variable "pg_volume_gb" {
  description = "Size of the PostgreSQL data volume in GB (gp3 grows online: raise it and apply, then resize2fs on the box)"
  type        = number
  default     = 5
}

resource "aws_ebs_volume" "pgdata" {
  availability_zone = aws_instance.vtt.availability_zone
  type              = "gp3"
  size              = var.pg_volume_gb
  encrypted         = true # the account's default EBS key (AWS managed, free)
  tags = {
    Name         = "vtt-pgdata"
    "vtt-backup" = "daily"
  }

  # Production's database: never let a stray `destroy` remove it.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_volume_attachment" "pgdata" {
  device_name = "/dev/sdf" # Nitro shows it as an NVMe disk: the box finds it by its label, never by this name
  volume_id   = aws_ebs_volume.pgdata.id
  instance_id = aws_instance.vtt.id
}
