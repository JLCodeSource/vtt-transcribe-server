# Throwaway AWS host for the vtt-transcribe server stack.
# Everything is tagged project=vtt-temp and removed with `tofu destroy`.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "5.28.1" # exact: DNS changes are not something to upgrade by accident
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      project = "vtt-temp"
    }
  }
}

# The API token (Zone:DNS:Edit on the one zone) is read from CLOUDFLARE_API_TOKEN in the environment: tofu.sh passes
# ~/.config/vtt/.env to the container. It is never a variable, a file in this folder or in the state.
provider "cloudflare" {}

variable "region" {
  type    = string
  default = "eu-west-2" # London
}

variable "instance_type" {
  type    = string
  default = "t3.small" # 2 GB; use t3.medium (4 GB) for the local Whisper engine
}

variable "disk_gb" {
  type    = number
  default = 30
}

variable "public_key_path" {
  type        = string
  description = "SSH public key to install on the instance"
}

variable "ssh_cidr" {
  type        = string
  description = "Who may reach SSH and the edge port: your own IP as x.x.x.x/32. Required; 0.0.0.0/0 is refused."

  validation {
    condition     = var.ssh_cidr != "0.0.0.0/0"
    error_message = "ssh_cidr must not be 0.0.0.0/0: set it to your own address (x.x.x.x/32)."
  }
}

variable "alert_email" {
  type        = string
  description = "Where every alert goes: budget, uptime and on-box (an SNS subscription also needs a click to confirm)"
}

variable "monthly_budget_usd" {
  type    = number
  default = 25 # the agreed monthly figure
}

data "aws_vpc" "default" {
  default = true
}

data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical
  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
}

resource "aws_key_pair" "vtt" {
  key_name   = "vtt-temp"
  public_key = file(pathexpand(var.public_key_path))
}

resource "aws_security_group" "vtt" {
  name        = "vtt-temp"
  description = "vtt temp host: ssh, http, https"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "ssh"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.ssh_cidr]
  }
  ingress {
    description = "http"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "https"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# The on-box hardening: harden-host.sh and every file it installs (all in deploy/aws-test/).
locals {
  harden_files = [
    "harden-host.sh",
    "sshd-hardening.conf",
    "docker-daemon.json",
    "20auto-upgrades",
    "fail2ban-sshd.local",
    "mount-data-volume.sh",
    "imds-guard.sh",
    "vtt-imds-guard.service",
  ]
}

resource "aws_instance" "vtt" {
  ami                    = data.aws_ami.ubuntu.id
  instance_type          = var.instance_type
  key_name               = aws_key_pair.vtt.key_name
  iam_instance_profile   = aws_iam_instance_profile.box.name # backups.tf: lets the box write backups to S3
  vpc_security_group_ids = [aws_security_group.vtt.id]

  root_block_device {
    volume_size = var.disk_gb
    volume_type = "gp3"
    tags        = { "vtt-backup" = "daily" } # backups.tf: the DLM policy snapshots volumes with this tag
  }

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 2          # the AMI's default already; bridged containers reach the role: imds-guard.sh lets only production's server through
  }

  # First boot: install Docker, drop the versioned hardening files next to harden-host.sh (the same script and files
  # deploy.sh runs on an existing box) and run it. It is given no address: the security group (var.ssh_cidr) is the
  # only IP allow-list, so the operator's IP never lands in user_data or in ufw. The files are embedded base64-encoded so
  # no download is needed. EC2 user_data is limited to 16 KB (tests/test_tofu_hardening.py checks the size).
  user_data = <<-EOT
    #!/bin/bash
    set -eux
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y docker.io docker-compose-v2
    systemctl enable --now docker
    usermod -aG docker ubuntu
    install -d -m 755 /opt/vtt-harden
    %{for name in local.harden_files~}
    echo '${base64encode(file("${path.module}/../${name}"))}' | base64 -d > /opt/vtt-harden/${name}
    %{endfor~}
    chmod +x /opt/vtt-harden/harden-host.sh /opt/vtt-harden/mount-data-volume.sh /opt/vtt-harden/imds-guard.sh
    cd /opt/vtt-harden && ./harden-host.sh
  EOT

  tags = {
    Name = "vtt-temp"
  }

  # The Ubuntu AMI data source moves whenever Canonical publishes a new image, and a changed ami (or user_data)
  # would REPLACE the running box, losing its data. Upgrade the OS in place (unattended-upgrades) instead; to
  # deliberately rebuild the box, run: ./tofu.sh apply -replace=aws_instance.vtt
  lifecycle {
    ignore_changes = [ami, user_data]
  }
}

resource "aws_eip" "vtt" {
  instance = aws_instance.vtt.id
  domain   = "vpc"
}

resource "aws_budgets_budget" "monthly" {
  name         = "vtt-temp-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}

# DNS (docs/AWS_EDGE.md, "DNS and certificates"). DNS only (proxied = false) so Let's Encrypt can reach Caddy directly;
# switching to the Cloudflare proxy is an optional later step. The apex and www are production; edge is this stack.
data "cloudflare_zones" "vtt" {
  name = "vtt-transcribe.co.uk"
}

resource "cloudflare_dns_record" "apex" {
  zone_id = data.cloudflare_zones.vtt.result[0].id
  name    = "vtt-transcribe.co.uk"
  type    = "A"
  content = local.dns_ip # lightsail.tf: the box dns_target names
  ttl     = 300
  proxied = false
}

resource "cloudflare_dns_record" "www" {
  zone_id = data.cloudflare_zones.vtt.result[0].id
  name    = "www.vtt-transcribe.co.uk"
  type    = "A"
  content = local.dns_ip # lightsail.tf: the box dns_target names
  ttl     = 300
  proxied = false
}

resource "cloudflare_dns_record" "edge" {
  zone_id = data.cloudflare_zones.vtt.result[0].id
  name    = "edge.vtt-transcribe.co.uk"
  type    = "A"
  content = local.dns_ip # lightsail.tf: the box dns_target names
  ttl     = 300
  proxied = false
}

output "public_ip" {
  value = aws_eip.vtt.public_ip
}

output "ssh" {
  value = "ssh ubuntu@${aws_eip.vtt.public_ip}"
}
