"""monitoring.tf: uptime health checks, on-box alarms and the SNS topics that email var.alert_email."""

import re

import pytest

from tests import TOFU_DIR

TF = (TOFU_DIR / "monitoring.tf").read_text()


def blocks(kind: str) -> dict[str, str]:
    """{resource name: body} for every `resource "<kind>" "<name>"` block (they end at a closing brace in column 0)."""
    return dict(re.findall(rf'resource "{kind}" "(\w+)" \{{(.*?)\n\}}', TF, flags=re.DOTALL))


def attr(body: str, name: str) -> str:
    found = re.search(rf"^\s*{name}\s*=\s*(.+?)\s*$", body, flags=re.MULTILINE)
    assert found, f"{name} missing in {body[:60]!r}"
    return found.group(1).strip('"')


def test_both_topics_email_the_alert_address_and_never_hard_code_it() -> None:
    subs = blocks("aws_sns_topic_subscription")

    assert len(subs) == 2, "one subscription per region: CloudWatch alarms can only notify a topic in their own region"
    for body in subs.values():
        assert attr(body, "protocol") == "email"
        assert attr(body, "endpoint") == "var.alert_email"
    assert not re.search(r"[\w.]+@[\w.]+", TF), "no email address in the repo"


def test_route53_health_metrics_live_in_us_east_1_so_their_alarms_and_topic_do_too() -> None:
    assert re.search(r'provider "aws" \{\s*alias\s*=\s*"us_east_1"\s*region\s*=\s*"us-east-1"', TF)
    for kind in ("aws_sns_topic", "aws_cloudwatch_metric_alarm"):
        uptime = {n: b for n, b in blocks(kind).items() if n.startswith("uptime") or n == "alerts_us"}
        assert uptime
        for name, body in uptime.items():
            assert attr(body, "provider") == "aws.us_east_1", name


@pytest.mark.parametrize(("name", "host"), [("edge", "edge.vtt-transcribe.co.uk"), ("production", "vtt-transcribe.co.uk")])
def test_each_site_has_an_https_health_check_on_slash_health(name: str, host: str) -> None:
    body = blocks("aws_route53_health_check")[name]

    assert attr(body, "fqdn") == host
    assert attr(body, "type") == "HTTPS"
    assert attr(body, "resource_path") == "/health"
    assert attr(body, "port") == "443"
    assert attr(body, "request_interval") == "30"


def test_production_is_monitored_by_default_now_that_it_is_live() -> None:
    """The check stays behind the switch, so it can be turned off again (the apex 502s while production is down)."""
    variable = re.search(r'variable "monitor_production" \{(.*?)\n\}', TF, flags=re.DOTALL)
    assert variable
    assert attr(variable.group(1), "default") == "true"
    for kind in ("aws_route53_health_check", "aws_cloudwatch_metric_alarm"):
        for name, body in blocks(kind).items():
            if "production" in name:
                assert "var.monitor_production" in body, name


@pytest.mark.parametrize("name", ["uptime_edge", "uptime_production"])
def test_an_uptime_alarm_fires_when_the_health_check_reports_down_and_emails_on_recovery(name: str) -> None:
    body = blocks("aws_cloudwatch_metric_alarm")[name]

    assert attr(body, "namespace") == "AWS/Route53"
    assert attr(body, "metric_name") == "HealthCheckStatus"
    assert attr(body, "comparison_operator") == "LessThanThreshold"
    assert attr(body, "threshold") == "1"
    assert attr(body, "treat_missing_data") == "breaching"
    assert "alerts_us" in body
    assert re.search(r"ok_actions\s*=\s*\[aws_sns_topic\.alerts_us", body)


@pytest.mark.parametrize(
    ("name", "metric", "operator", "threshold"),
    [
        ("disk", "DiskUsedPercent", "GreaterThanOrEqualToThreshold", "80"),
        ("data_volume", "DataVolumeUsedPercent", "GreaterThanOrEqualToThreshold", "80"),
        ("backup", "BackupAgeHours", "GreaterThanThreshold", "26"),
        ("update", "UpdateFailed", "GreaterThanOrEqualToThreshold", "1"),
    ],
)
def test_each_on_box_metric_has_an_alarm_on_the_documented_threshold(
    name: str, metric: str, operator: str, threshold: str
) -> None:
    body = blocks("aws_cloudwatch_metric_alarm")[name]

    assert attr(body, "namespace") == "VTT/Box"
    assert attr(body, "metric_name") == metric
    assert attr(body, "comparison_operator") == operator
    assert attr(body, "threshold") == threshold
    assert re.search(r"alarm_actions\s*=\s*\[aws_sns_topic\.alerts\.arn\]", body)


def test_the_data_volume_alarm_is_named_and_emails_like_the_root_disk_alarm() -> None:
    alarms = blocks("aws_cloudwatch_metric_alarm")
    root, data = alarms["disk"], alarms["data_volume"]

    assert attr(data, "alarm_name") == "vtt-box-data-volume-high"
    assert attr(data, "alarm_actions") == attr(root, "alarm_actions")
    assert attr(data, "ok_actions") == attr(root, "ok_actions"), "it emails when it clears, too"
    for setting in ("statistic", "period", "evaluation_periods"):
        assert attr(data, setting) == attr(root, setting)


def test_a_missing_data_volume_metric_does_not_alarm_because_monitor_sh_omits_it_until_the_volume_is_mounted() -> None:
    """monitor.sh publishes nothing for the data volume before the migration; the alarm must not fire for good."""
    body = blocks("aws_cloudwatch_metric_alarm")["data_volume"]

    assert attr(body, "treat_missing_data") == "notBreaching"


def test_a_missing_heartbeat_alarms_because_the_box_or_its_timer_is_dead() -> None:
    body = blocks("aws_cloudwatch_metric_alarm")["heartbeat"]

    assert attr(body, "metric_name") == "Heartbeat"
    assert attr(body, "treat_missing_data") == "breaching"
    assert attr(body, "comparison_operator") == "LessThanThreshold"


def test_the_box_may_only_put_metrics_into_its_own_namespace() -> None:
    policy = blocks("aws_iam_role_policy")["monitor"]

    assert set(re.findall(r'"cloudwatch:(\w+)"', policy)) == {"PutMetricData", "namespace"}, "one action, one condition"
    assert '"VTT/Box"' in policy
    assert re.search(r"cloudwatch:namespace", policy)


def test_the_policy_is_an_inline_policy_on_the_backup_configs_box_role() -> None:
    policy = blocks("aws_iam_role_policy")["monitor"]

    assert re.search(r"role\s*=\s*aws_iam_role\.box\.(id|name)", policy)
    assert "var.box_role_name" not in TF, "the role is a resource now: nothing to set by hand"
    assert "aws_iam_policy" not in TF
