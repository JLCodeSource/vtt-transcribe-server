# One private S3 bucket, hardened the same way wherever it is used (bead vtt-tofu-bucket-module): ACLs off, public access
# blocked, SSE-S3 encryption, versioning, a TLS-only policy, and a lifecycle that clears old versions and delete markers.
# Used for the backup bucket (backups.tf) and the media bucket (media.tf); each keeps its own retention numbers.

variable "bucket_name" {
  description = "The bucket's name"
  type        = string
}

variable "lifecycle_rule_id" {
  description = "Id of the lifecycle rule that carries this bucket's retention"
  type        = string
}

variable "current_expiration_days" {
  description = "Days after which current objects expire (null: they never expire here, the app decides)"
  type        = number
  default     = null
}

variable "noncurrent_days" {
  description = "Days an old (noncurrent) version is kept after it is replaced or deleted"
  type        = number
}

variable "multipart_days" {
  description = "Days after which an unfinished multipart upload is aborted"
  type        = number
}

resource "aws_s3_bucket" "this" {
  bucket = var.bucket_name

  # Production's data: never let a stray `destroy` remove it.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "this" {
  bucket = aws_s3_bucket.this.id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket                  = aws_s3_bucket.this.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.id
  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3 (AES-256, keys managed by S3): no key to lose and no per-request KMS cost; the bucket is private to this account.
resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  bucket = aws_s3_bucket.this.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "TlsOnly"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.this.arn, "${aws_s3_bucket.this.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.this]
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  bucket = aws_s3_bucket.this.id
  # Versioning is on, so expiring or deleting the current version leaves a delete marker and a noncurrent version: remove both.
  depends_on = [aws_s3_bucket_versioning.this]

  rule {
    id     = var.lifecycle_rule_id
    status = "Enabled"
    filter {}

    dynamic "expiration" {
      for_each = var.current_expiration_days == null ? [] : [var.current_expiration_days]
      content {
        days = expiration.value
      }
    }
    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_days
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = var.multipart_days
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

output "bucket" {
  value = aws_s3_bucket.this.bucket
}

output "arn" {
  value = aws_s3_bucket.this.arn
}
