"""The AWS budget: USD 25 a month (the agreed figure), alerting at 50% actual, 100% actual and 100% forecast."""

import re

from tests import TOFU_DIR

MAIN = (TOFU_DIR / "main.tf").read_text()


def notifications() -> set[tuple[str, str, str]]:
    budget = re.search(r'resource "aws_budgets_budget" "monthly" \{(.*?)\n\}', MAIN, flags=re.DOTALL)
    assert budget
    found = set()
    for block in re.findall(r"notification \{(.*?)\}", budget.group(1), flags=re.DOTALL):
        assert "var.alert_email" in block
        found.add(
            (
                re.search(r"threshold\s*=\s*(\d+)", block).group(1),  # type: ignore[union-attr]
                re.search(r'notification_type\s*=\s*"(\w+)"', block).group(1),  # type: ignore[union-attr]
                re.search(r'threshold_type\s*=\s*"(\w+)"', block).group(1),  # type: ignore[union-attr]
            )
        )
    return found


def test_the_monthly_budget_defaults_to_the_agreed_25_dollars() -> None:
    default = re.search(r'variable "monthly_budget_usd" \{[^}]*default\s*=\s*(\d+)', MAIN, flags=re.DOTALL)
    assert default
    assert default.group(1) == "25"


def test_alerts_at_50_percent_actual_and_100_percent_actual_and_forecast() -> None:
    assert notifications() == {
        ("50", "ACTUAL", "PERCENTAGE"),
        ("100", "ACTUAL", "PERCENTAGE"),
        ("100", "FORECASTED", "PERCENTAGE"),
    }
