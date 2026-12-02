"""The Caddyfile: edge is proxied to the server, production is proxied to its own server, HTTPS everywhere."""

import re

import pytest

from tests import AWS_TEST_DIR

CADDYFILE = AWS_TEST_DIR / "Caddyfile"
DOMAIN = "vtt-transcribe.co.uk"


@pytest.fixture
def sites() -> dict[str, str]:
    """{site address: block body}. Caddy serves HTTPS, and redirects HTTP to it, for every named site by default."""
    text = CADDYFILE.read_text()
    blocks = re.findall(r"^(\S+) \{\n(.*?)^\}", text, flags=re.DOTALL | re.MULTILINE)
    return {address: body for address, body in blocks if not address.startswith("(")}  # (snippets) are not sites


def test_edge_is_proxied_to_the_server_container(sites: dict[str, str]) -> None:
    assert "reverse_proxy server:8000" in sites[f"edge.{DOMAIN}"]


def test_production_is_proxied_to_the_prod_server_on_its_own_network(sites: dict[str, str]) -> None:
    """The apex used to answer a 503 'coming soon'; now it reaches the release server (alias prod-server, compose.prod.yml)."""
    assert "reverse_proxy prod-server:8000" in sites[DOMAIN]
    assert "503" not in sites[DOMAIN]


def test_www_redirects_permanently_to_the_apex(sites: dict[str, str]) -> None:
    assert f"redir https://{DOMAIN}{{uri}} permanent" in sites[f"www.{DOMAIN}"]


def test_every_site_sends_hsts(sites: dict[str, str]) -> None:
    assert len(sites) == 3
    for address, body in sites.items():
        assert "import hsts" in body, address
    assert "Strict-Transport-Security" in CADDYFILE.read_text()


def test_the_acme_email_is_read_from_the_environment_never_written_in_the_file() -> None:
    text = CADDYFILE.read_text()

    assert "email {$ACME_EMAIL}" in text
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)  # no address; a bare "@" names a Caddy matcher


def test_forwarded_headers_from_clients_are_not_trusted() -> None:
    """The server trusts X-Forwarded-For from Caddy only because Caddy overwrites it: never add trusted_proxies."""
    directives = [line for line in CADDYFILE.read_text().splitlines() if not line.lstrip().startswith("#")]

    assert "trusted_proxies" not in "\n".join(directives)
