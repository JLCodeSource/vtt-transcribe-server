"""DNS as code: the Cloudflare provider is pinned and the domain's A records point at the live box, DNS only."""

import re

from tests import TOFU_DIR

MAIN = (TOFU_DIR / "main.tf").read_text()
LOCK = (TOFU_DIR / ".terraform.lock.hcl").read_text()
DOMAIN = "vtt-transcribe.co.uk"


def record_blocks() -> dict[str, str]:
    """{record name: the resource block's body} for every cloudflare DNS record."""
    blocks = re.findall(r'resource "cloudflare_dns_record" "\w+" \{(.*?)\n\}', MAIN, flags=re.DOTALL)
    return {re.search(r'name\s*=\s*"([^"]+)"', block).group(1): block for block in blocks}  # type: ignore[union-attr]


def test_the_cloudflare_provider_is_pinned_to_an_exact_version_and_locked() -> None:
    pinned = re.search(r'cloudflare\s*=\s*\{[^}]*version\s*=\s*"=?\s*(\d+\.\d+\.\d+)"', MAIN, flags=re.DOTALL)
    assert pinned, "cloudflare needs an exact version in required_providers"

    locked = re.search(r'provider "registry.opentofu.org/cloudflare/cloudflare" \{\s*version\s*=\s*"([^"]+)"', LOCK)
    assert locked, "run ./tofu.sh init and commit .terraform.lock.hcl"
    assert locked.group(1) == pinned.group(1)


def test_the_zone_is_looked_up_by_name_not_hard_coded() -> None:
    assert f'"{DOMAIN}"' in MAIN
    assert re.search(r"zone_id\s*=\s*data\.cloudflare_\w+\.\w+", MAIN)


def test_apex_www_and_edge_are_a_records_to_the_live_box_and_dns_only() -> None:
    records = record_blocks()

    assert set(records) == {DOMAIN, f"www.{DOMAIN}", f"edge.{DOMAIN}"}
    for name, block in records.items():
        assert re.search(r'type\s*=\s*"A"', block), name
        assert re.search(r"content\s*=\s*local\.dns_ip\b", block), name  # EC2 or Lightsail: var.dns_target (lightsail.tf)
        assert re.search(r"proxied\s*=\s*false", block), f"{name}: stay DNS only until Caddy has certificates"


def test_the_api_token_never_appears_in_the_config() -> None:
    """It comes from CLOUDFLARE_API_TOKEN in the environment (tofu.sh --env-file), never from a variable or a file."""
    assert "api_token" not in MAIN
