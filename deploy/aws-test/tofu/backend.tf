# Remote state: a private, versioned, encrypted S3 bucket (created once by state-bootstrap/), with OpenTofu's native
# S3 lockfile (no lock table). Nothing account-specific is committed: bucket, key and region come from backend.hcl
# (untracked, copy backend.hcl.example), passed at init: `./tofu.sh init -backend-config=backend.hcl`.
# See "OpenTofu state" in docs/AWS_EDGE.md.
terraform {
  required_version = ">= 1.10" # use_lockfile arrived in OpenTofu 1.10

  backend "s3" {
    encrypt      = true
    use_lockfile = true
  }
}
