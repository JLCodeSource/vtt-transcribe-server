# Backups of PRODUCTION (bead vtt-o7j): a private S3 bucket that holds the nightly dump and files, the role the box uses
# to write to it, and daily EBS snapshots. Edge is test data and is not backed up. The script that fills the bucket is
# deploy/aws-test/backup-prod.sh; the restore drill is in docs/AWS_EDGE.md ("Backups and restore").
#
# Retention: backups expire 30 days after they are written (the privacy notice in the README says 30 days), and a deleted
# job or account therefore leaves the backups within about 32 days. EBS snapshots keep 7 days, inside that.
# Cost (London, 2026): S3 is a few cents a month at this size; EBS snapshots are incremental, about $1 a month; DLM is free.

data "aws_caller_identity" "backups" {}

# The hardening (private, encrypted, versioned, TLS-only, old versions cleared) lives in modules/private_bucket.
module "backups_bucket" {
  source      = "./modules/private_bucket"
  bucket_name = "vtt-backups-${data.aws_caller_identity.backups.account_id}" # derived from the account id: none is in the repo

  lifecycle_rule_id       = "expire-backups"
  current_expiration_days = 30 # the privacy notice's 30 days
  noncurrent_days         = 1
  multipart_days          = 2
}

moved {
  from = aws_s3_bucket.backups
  to   = module.backups_bucket.aws_s3_bucket.this
}

moved {
  from = aws_s3_bucket_ownership_controls.backups
  to   = module.backups_bucket.aws_s3_bucket_ownership_controls.this
}

moved {
  from = aws_s3_bucket_public_access_block.backups
  to   = module.backups_bucket.aws_s3_bucket_public_access_block.this
}

moved {
  from = aws_s3_bucket_versioning.backups
  to   = module.backups_bucket.aws_s3_bucket_versioning.this
}

moved {
  from = aws_s3_bucket_server_side_encryption_configuration.backups
  to   = module.backups_bucket.aws_s3_bucket_server_side_encryption_configuration.this
}

moved {
  from = aws_s3_bucket_policy.backups
  to   = module.backups_bucket.aws_s3_bucket_policy.this
}

moved {
  from = aws_s3_bucket_lifecycle_configuration.backups
  to   = module.backups_bucket.aws_s3_bucket_lifecycle_configuration.this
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
        Resource = module.backups_bucket.arn
      },
      {
        Sid      = "PutAndGetObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = "${module.backups_bucket.arn}/*"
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
  value = module.backups_bucket.bucket
}
