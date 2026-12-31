# The Lightsail server that replaces the EC2 box: the same 2 vCPU / 2 GB, with the disk, the address and the traffic in one
# price. It is built BESIDE the EC2 box and DNS is moved to it, so the move can be tried first and undone. The steps are in
# docs/AWS_EDGE.md ("Moving to Lightsail").
#
# With the defaults below nothing here exists and a plan changes nothing:
#   lightsail_enabled = true          builds the server, its disk, its address and its AWS users; DNS stays on EC2
#   dns_target        = "lightsail"   points the three names at it ("ec2" puts them back)
# Cost (list prices, 2026): the plan USD 12 a month, the 8 GB disk USD 0.80, snapshots USD 0.05 per GB-month.

variable "lightsail_enabled" {
  type        = bool
  default     = false
  description = "Build the Lightsail server beside the EC2 box. It creates billable resources."
}

variable "dns_target" {
  type        = string
  default     = "ec2"
  description = "Which box the domain's names point at: ec2 or lightsail."

  validation {
    condition     = contains(["ec2", "lightsail"], var.dns_target)
    error_message = "dns_target must be ec2 or lightsail."
  }
  validation {
    condition     = var.dns_target != "lightsail" || var.lightsail_enabled
    error_message = "dns_target = \"lightsail\" needs lightsail_enabled = true: there is no server to point at."
  }
}

variable "lightsail_bundle_id" {
  type        = string
  default     = "small_3_0" # 2 vCPU, 2 GB, 60 GB disk, public IPv4; medium_3_0 is the 4 GB plan
  description = "The Lightsail plan (aws lightsail get-bundles). Changing it on a live server REPLACES the server."
}

locals {
  lightsail_count = var.lightsail_enabled ? 1 : 0
  lightsail_zone  = "${var.region}a"
  lightsail_ip    = one(aws_lightsail_static_ip.vtt[*].ip_address) # null while the server is off
  dns_ip          = var.dns_target == "lightsail" ? local.lightsail_ip : aws_eip.vtt.public_ip
}

resource "aws_lightsail_key_pair" "vtt" {
  count      = local.lightsail_count
  name       = "vtt"
  public_key = file(pathexpand(var.public_key_path))
}

resource "aws_lightsail_instance" "vtt" {
  count             = local.lightsail_count
  name              = "vtt"
  availability_zone = local.lightsail_zone
  blueprint_id      = "ubuntu_24_04"
  bundle_id         = var.lightsail_bundle_id
  key_pair_name     = aws_lightsail_key_pair.vtt[0].name
  ip_address_type   = "ipv4" # no IPv6: the firewall below and the AWS users' address condition name IPv4 only

  # First boot installs Docker only. deploy.sh does the rest, hardening included (harden-host.sh); until it has run, the
  # firewall below lets nobody but the operator reach ssh.
  user_data = <<-EOT
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y docker.io docker-compose-v2
    systemctl enable --now docker
    usermod -aG docker ubuntu
  EOT

  add_on {
    type          = "AutoSnapshot" # daily, the last 7 are kept
    snapshot_time = "03:00"
    status        = "Enabled"
  }

  # As on the EC2 box: a changed first-boot script must never replace the live server.
  lifecycle {
    ignore_changes = [user_data]
  }
}

# This is the WHOLE firewall: it replaces Lightsail's default of 22 and 80 open to the world.
resource "aws_lightsail_instance_public_ports" "vtt" {
  count         = local.lightsail_count
  instance_name = aws_lightsail_instance.vtt[0].name

  port_info {
    protocol  = "tcp"
    from_port = 22
    to_port   = 22
    cidrs     = [var.ssh_cidr]
  }
  port_info {
    protocol  = "tcp"
    from_port = 80
    to_port   = 80
    cidrs     = ["0.0.0.0/0"]
  }
  port_info {
    protocol  = "tcp"
    from_port = 443
    to_port   = 443
    cidrs     = ["0.0.0.0/0"]
  }
}

resource "aws_lightsail_static_ip" "vtt" {
  count = local.lightsail_count
  name  = "vtt"
}

resource "aws_lightsail_static_ip_attachment" "vtt" {
  count          = local.lightsail_count
  static_ip_name = aws_lightsail_static_ip.vtt[0].name
  instance_name  = aws_lightsail_instance.vtt[0].name
}

# PostgreSQL's data directory, as on the EC2 box: mount-data-volume.sh finds the blank disk, formats it once and mounts it.
resource "aws_lightsail_disk" "pgdata" {
  count             = local.lightsail_count
  name              = "vtt-pgdata"
  size_in_gb        = 8 # the smallest Lightsail sells
  availability_zone = local.lightsail_zone

  # Production's database: never let a stray `destroy` remove it.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_lightsail_disk_attachment" "pgdata" {
  count         = local.lightsail_count
  disk_name     = aws_lightsail_disk.pgdata[0].name
  instance_name = aws_lightsail_instance.vtt[0].name
  disk_path     = "/dev/xvdf" # may appear as an NVMe disk: the box finds it by its label, never by this name
}

# --- AWS access -------------------------------------------------------------------------------------------------------
# An EC2 instance role cannot be attached to a Lightsail server, so it signs in to AWS as two users holding between them
# exactly the box role's rights (tests/test_tofu_lightsail.py compares them): the app may use media and cannot read a
# database dump; the host's backup and monitor may write backups and metrics and cannot touch media. Every statement
# holds only for requests from the server's static address, so a stolen key is useless anywhere else.
# The access keys are made by hand (docs/AWS_EDGE.md, "Moving to Lightsail"): made here, their secrets would be in the state.
locals {
  # Empty while the server is off (its address is then null, which a plain "${...}/32" would refuse).
  from_the_server = { "aws:SourceIp" = [for ip in aws_lightsail_static_ip.vtt[*].ip_address : "${ip}/32"] }
}

resource "aws_iam_user" "media" {
  count = local.lightsail_count
  name  = "vtt-lightsail-media"
}

resource "aws_iam_user_policy" "media" {
  count = local.lightsail_count
  name  = "vtt-lightsail-media"
  user  = aws_iam_user.media[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListUsersPrefix"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = module.media_bucket.arn
        Condition = { StringLike = { "s3:prefix" = ["users/*"] }, IpAddress = local.from_the_server }
      },
      {
        Sid       = "ReadWriteDeleteMedia"
        Effect    = "Allow"
        Action    = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource  = "${module.media_bucket.arn}/users/*"
        Condition = { IpAddress = local.from_the_server }
      },
    ]
  })
}

resource "aws_iam_user" "ops" {
  count = local.lightsail_count
  name  = "vtt-lightsail-ops"
}

resource "aws_iam_user_policy" "ops" {
  count = local.lightsail_count
  name  = "vtt-lightsail-ops"
  user  = aws_iam_user.ops[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListBackups"
        Effect    = "Allow"
        Action    = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource  = module.backups_bucket.arn
        Condition = { IpAddress = local.from_the_server }
      },
      {
        Sid       = "PutAndGetBackups"
        Effect    = "Allow"
        Action    = ["s3:PutObject", "s3:GetObject"]
        Resource  = "${module.backups_bucket.arn}/*"
        Condition = { IpAddress = local.from_the_server }
      },
      {
        Sid       = "PublishMetrics"
        Effect    = "Allow"
        Action    = ["cloudwatch:PutMetricData"]
        Resource  = "*" # PutMetricData does not support resource-level permissions
        Condition = { StringEquals = { "cloudwatch:namespace" = "VTT/Box" }, IpAddress = local.from_the_server }
      },
    ]
  })
}

output "lightsail_ip" {
  value = local.lightsail_ip
}
