# Production media and the PostgreSQL data volume (bead vtt-storage-capacity): no user data on the box's OS drive.
#
# Uploaded audio lives in a private bucket the production server reads and writes through the box's role
# (VTT_MEDIA_STORE=s3, vtt_server/media.py); the box keeps only a processing cache that is safe to lose. The app deletes
# objects when a job is deleted, expires or is orphaned, or its account is deleted. The bucket is versioned, so a delete
# leaves a noncurrent copy for 7 days: a safety net against a bug or a compromised box (the role cannot delete versions),
# well inside the 30 days the privacy notice gives for backups.
# Cost (London, 2026): S3 Standard about USD 0.024 per GB-month; requests are negligible at this size.

# Same hardening as the backups, from modules/private_bucket. Current objects never expire here: the app's retention (per
# job, the user's choice) decides when they go; a deleted object's noncurrent copy is kept 7 days.
module "media_bucket" {
  source      = "./modules/private_bucket"
  bucket_name = "vtt-media-${data.aws_caller_identity.backups.account_id}" # derived from the account id: none is in the repo

  lifecycle_rule_id = "drop-deleted-media"
  noncurrent_days   = 7
  multipart_days    = 1
}

moved {
  from = aws_s3_bucket.media
  to   = module.media_bucket.aws_s3_bucket.this
}

moved {
  from = aws_s3_bucket_ownership_controls.media
  to   = module.media_bucket.aws_s3_bucket_ownership_controls.this
}

moved {
  from = aws_s3_bucket_public_access_block.media
  to   = module.media_bucket.aws_s3_bucket_public_access_block.this
}

moved {
  from = aws_s3_bucket_versioning.media
  to   = module.media_bucket.aws_s3_bucket_versioning.this
}

moved {
  from = aws_s3_bucket_server_side_encryption_configuration.media
  to   = module.media_bucket.aws_s3_bucket_server_side_encryption_configuration.this
}

moved {
  from = aws_s3_bucket_policy.media
  to   = module.media_bucket.aws_s3_bucket_policy.this
}

moved {
  from = aws_s3_bucket_lifecycle_configuration.media
  to   = module.media_bucket.aws_s3_bucket_lifecycle_configuration.this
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
        Resource  = module.media_bucket.arn
        Condition = { StringLike = { "s3:prefix" = ["users/*"] } }
      },
      {
        Sid      = "ReadWriteDeleteMedia"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${module.media_bucket.arn}/users/*"
      },
    ]
  })
}

output "media_bucket" {
  value = module.media_bucket.bucket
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
