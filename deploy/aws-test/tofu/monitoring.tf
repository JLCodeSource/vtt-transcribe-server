# Monitoring: email alerts for uptime (Route 53 health checks), the box itself (disk, backups, updates, heartbeat) and,
# in main.tf, the budget. Everything emails var.alert_email through SNS: no third-party account. Documented, with the
# cost and a "fire a test alert" command per alert, in docs/AWS_EDGE.md ("Monitoring and alerts").
#
# Route 53 health-check metrics exist only in us-east-1, and a CloudWatch alarm can only notify a topic in its own
# region, so the uptime alarms and their topic live there (second provider); the on-box alarms stay in the box's region.

provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"
  default_tags {
    tags = {
      project = "vtt-temp"
    }
  }
}

variable "monitor_production" {
  type        = bool
  default     = true
  description = "Watch https://vtt-transcribe.co.uk/health. On since production went live (2026-12-02); set false (and apply) while production is deliberately down, or the alarm fires."
}

# --- Where alerts go --------------------------------------------------------------------------------------------------
# Each subscription sends a confirmation email: the alerts only flow once its link is clicked (two emails, one per topic).

resource "aws_sns_topic" "alerts" {
  name = "vtt-alerts"
}

resource "aws_sns_topic_subscription" "alerts_email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_sns_topic" "alerts_us" {
  provider = aws.us_east_1
  name     = "vtt-alerts-us"
}

resource "aws_sns_topic_subscription" "alerts_us_email" {
  provider  = aws.us_east_1
  topic_arn = aws_sns_topic.alerts_us.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# --- Uptime: Route 53 health checks on /health (HTTPS, every 30 s, down after 3 failures) ------------------------------

resource "aws_route53_health_check" "edge" {
  fqdn              = "edge.vtt-transcribe.co.uk"
  type              = "HTTPS"
  port              = 443
  resource_path     = "/health"
  request_interval  = 30
  failure_threshold = 3
  tags              = { Name = "vtt-edge-health" }
}

resource "aws_route53_health_check" "production" {
  count             = var.monitor_production ? 1 : 0
  fqdn              = "vtt-transcribe.co.uk"
  type              = "HTTPS"
  port              = 443
  resource_path     = "/health"
  request_interval  = 30
  failure_threshold = 3
  tags              = { Name = "vtt-production-health" }
}

resource "aws_cloudwatch_metric_alarm" "uptime_edge" {
  provider            = aws.us_east_1
  alarm_name          = "vtt-edge-down"
  alarm_description   = "https://edge.vtt-transcribe.co.uk/health is failing"
  namespace           = "AWS/Route53"
  metric_name         = "HealthCheckStatus"
  dimensions          = { HealthCheckId = aws_route53_health_check.edge.id }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts_us.arn]
  ok_actions          = [aws_sns_topic.alerts_us.arn]
}

resource "aws_cloudwatch_metric_alarm" "uptime_production" {
  count               = var.monitor_production ? 1 : 0
  provider            = aws.us_east_1
  alarm_name          = "vtt-production-down"
  alarm_description   = "https://vtt-transcribe.co.uk/health is failing"
  namespace           = "AWS/Route53"
  metric_name         = "HealthCheckStatus"
  dimensions          = { HealthCheckId = aws_route53_health_check.production[0].id }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts_us.arn]
  ok_actions          = [aws_sns_topic.alerts_us.arn]
}

# --- On the box: monitor.sh (every 5 minutes) publishes metrics into the VTT/Box namespace (keep the two in step); these alarm on them

resource "aws_cloudwatch_metric_alarm" "disk" {
  alarm_name          = "vtt-box-disk-high"
  alarm_description   = "The root filesystem is 80% full or more"
  namespace           = "VTT/Box"
  metric_name         = "DiskUsedPercent"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 80
  treat_missing_data  = "notBreaching" # a silent box is the heartbeat alarm's job
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# monitor.sh publishes nothing for this metric until the volume is mounted (before the migration), so missing data must not
# alarm; a silent box is the heartbeat alarm's job.
resource "aws_cloudwatch_metric_alarm" "data_volume" {
  alarm_name          = "vtt-box-data-volume-high"
  alarm_description   = "PostgreSQL's data volume (/srv/vtt-pgdata) is 80% full or more"
  namespace           = "VTT/Box"
  metric_name         = "DataVolumeUsedPercent"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 80
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "backup" {
  alarm_name          = "vtt-box-backup-stale"
  alarm_description   = "The last successful backup is more than 26 hours old, the last run failed, or no backup has ever succeeded"
  namespace           = "VTT/Box"
  metric_name         = "BackupAgeHours"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 26
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "update" {
  alarm_name          = "vtt-box-update-failed"
  alarm_description   = "vtt-edge-update.service (the 5-minute updater for edge and production) is in the failed state"
  namespace           = "VTT/Box"
  metric_name         = "UpdateFailed"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "heartbeat" {
  alarm_name          = "vtt-box-silent"
  alarm_description   = "No heartbeat from the box for 15 minutes: it is down, or vtt-monitor.timer stopped"
  namespace           = "VTT/Box"
  metric_name         = "Heartbeat"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 3
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# --- The box's permission: publish metrics into VTT/Box, nothing else --------------------------------------------------

resource "aws_iam_role_policy" "monitor" {
  name = "vtt-box-monitor"
  role = aws_iam_role.box.id # the box's role, made in backups.tf
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = ["cloudwatch:PutMetricData"]
      Resource  = "*" # PutMetricData does not support resource-level permissions
      Condition = { StringEquals = { "cloudwatch:namespace" = "VTT/Box" } }
    }]
  })
}
