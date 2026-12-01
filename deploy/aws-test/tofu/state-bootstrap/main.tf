# One-time bootstrap: the private S3 bucket that holds the box's OpenTofu state (../backend.tf points at it).
#
# This config keeps its OWN, tiny local state (terraform.tfstate here: one bucket and five small settings, git-ignored).
# It is applied once and almost never again. If that file is lost, nothing is lost: re-attach the bucket with
# `tofu import aws_s3_bucket.state vtt-tofu-state-<account id>` (and import the settings, or just re-run apply, which is
# idempotent for them). See "OpenTofu state" in docs/AWS_EDGE.md.
#
# The exact commands to run it are in docs/AWS_EDGE.md.
terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

variable "region" {
  type    = string
  default = "eu-west-2" # London: keep in step with backend.hcl and ../main.tf
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      project = "vtt"
      purpose = "opentofu-state"
    }
  }
}

data "aws_caller_identity" "current" {}

resource "aws_s3_bucket" "state" {
  bucket = "vtt-tofu-state-${data.aws_caller_identity.current.account_id}"

  # The bucket holds the only copy of the box's state: never let a stray `destroy` remove it.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # S3-managed keys: no KMS key to lose or pay for
    }
  }
}

# Old state versions are the undo history; keep 90 days of them, then let them go.
resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id

  rule {
    id     = "expire-old-state-versions"
    status = "Enabled"
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.state]
}

resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource = [
        aws_s3_bucket.state.arn,
        "${aws_s3_bucket.state.arn}/*",
      ]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })

  depends_on = [aws_s3_bucket_public_access_block.state]
}

output "bucket" {
  description = "Put this in ../backend.hcl as `bucket`."
  value       = aws_s3_bucket.state.bucket
}

output "region" {
  description = "Put this in ../backend.hcl as `region`."
  value       = var.region
}
