"""The Caddyfile: edge is proxied to the server, production is proxied to its own server, HTTPS everywhere."""

import re

import pytest

from tests import AWS_TEST_DIR

CADDYFILE = AWS_TEST_DIR / "Caddyfile"
DOMAIN = "vtt-transcribe.co.uk"


def blocks() -> dict[str, str]:
    """{address or (snippet): body} for every top-level block of the Caddyfile."""
    return dict(re.findall(r"^(\S+) \{\n(.*?)^\}", CADDYFILE.read_text(), flags=re.DOTALL | re.MULTILINE))


@pytest.fixture
def sites() -> dict[str, str]:
    """{site address: block body}. Caddy serves HTTPS, and redirects HTTP to it, for every named site by default."""
    return {address: body for address, body in blocks().items() if not address.startswith("(")}  # (snippets) are not sites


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


@pytest.fixture
def maintenance() -> str:
    """The body of the (maintenance) snippet: the switch every proxied site imports."""
    return blocks().get("(maintenance)", "")


def test_maintenance_is_switched_by_its_argument_so_each_site_passes_its_own_switch(maintenance: str) -> None:
    """{$VAR} is substituted when the Caddyfile is parsed, so a change applies when Caddy is recreated; unset is off."""
    assert 'expression `"{args[0]}" == "on"`' in maintenance
    assert "VTT_MAINTENANCE" not in maintenance  # the sites choose which switch applies, the snippet never reads one


def test_maintenance_spares_health_so_the_uptime_checks_still_see_the_real_server(maintenance: str) -> None:
    assert "not path /health" in maintenance


def test_maintenance_answers_503_with_retry_after_and_no_caching(maintenance: str) -> None:
    assert re.search(r"^\t\t\tHTML 503$", maintenance, flags=re.MULTILINE)
    assert re.search(r"header Retry-After \d+", maintenance)
    assert "header Cache-Control no-store" in maintenance
    assert 'header Content-Type "text/html; charset=utf-8"' in maintenance
    assert "down for maintenance" in maintenance.lower()  # smoke.sh and audit.sh recognise the page by these words


def test_the_maintenance_page_is_self_contained(maintenance: str, page: str) -> None:
    """Nothing to fetch from the servers behind it (they may be stopped) or from anywhere else."""
    assert "respond <<HTML" in maintenance

    for loads in ("src=", "<link", "<script", "url(", "@import", "<img", "<iframe"):
        assert loads not in page, loads
    hrefs = re.findall(r'href="([^"]*)"', page)
    assert hrefs
    assert all(href.startswith("https://") for href in hrefs), hrefs  # plain links the visitor may follow


@pytest.fixture
def page(maintenance: str) -> str:
    """The HTML the snippet answers with."""
    return maintenance.split("<<HTML", 1)[1]


def test_the_page_has_the_logo_as_inline_svg_with_a_text_alternative(page: str) -> None:
    """The favicon, inline: every path but /health answers with this page, so it cannot be fetched."""
    assert re.search(r'<svg[^>]*role="img"[^>]*aria-label="vtt-transcribe logo"', page)
    assert 'fill="#4f46e5"' in page  # the favicon's indigo tile
    assert "<h1" in page
    assert "vtt-transcribe" in page


def test_the_page_says_what_vtt_transcribe_is_and_links_the_three_repos_pypi_and_the_web_app(page: str) -> None:
    for wanted in ("transcription", "translation", "speaker"):
        assert wanted in page.lower(), wanted
    for link in (
        "https://github.com/JLCodeSource/vtt-transcribe",
        "https://github.com/JLCodeSource/vtt-transcribe-server",
        "https://github.com/JLCodeSource/vtt-transcribe-web",
        "https://pypi.org/project/vtt-transcribe/",
        "https://jlcodesource.github.io/vtt-transcribe-web/",
    ):
        assert f'href="{link}"' in page, link


def test_the_page_is_readable_on_phones_in_light_and_dark(page: str) -> None:
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page
    assert "prefers-color-scheme: dark" in page
    assert "color-scheme: light dark" in page


def test_the_page_knows_which_site_it_serves_from_the_snippets_second_argument(page: str) -> None:
    assert '<body class="{args[1]}" data-vtt-maintenance>' in page  # smoke.sh and audit.sh find the page by the marker


def test_the_title_comes_from_the_snippets_third_argument(page: str) -> None:
    assert "<title>vtt-transcribe: {args[2]}</title>" in page


def test_the_edge_notice_says_test_environment_and_links_production(page: str) -> None:
    edge = re.search(r'<(\w+)[^>]*class="[^"]*edge-only[^"]*".*?</\1>', page, flags=re.DOTALL)

    assert edge, "expected an element with class edge-only"
    assert "test environment" in edge.group(0)
    assert "down for maintenance" not in edge.group(0).lower()
    assert "not open to users" in edge.group(0)
    assert 'href="https://vtt-transcribe.co.uk"' in edge.group(0)


def test_the_production_notice_says_to_come_back_later(page: str) -> None:
    prod = re.search(r'<(\w+)[^>]*class="[^"]*prod-only[^"]*".*?</\1>', page, flags=re.DOTALL)

    assert prod, "expected an element with class prod-only"
    assert "down for maintenance" in prod.group(0).lower()
    assert "come back later" in prod.group(0)


def test_each_notice_is_shown_only_on_its_own_site(page: str) -> None:
    assert re.search(r"\.prod \.edge-only\s*\{\s*display: none", page)
    assert re.search(r"\.edge \.prod-only\s*\{\s*display: none", page)


def test_edge_has_its_own_switch_read_when_caddy_loads_its_config(sites: dict[str, str]) -> None:
    assert "import maintenance {$VTT_MAINTENANCE_EDGE:off} edge \"test environment\"" in sites[f"edge.{DOMAIN}"]


def test_production_has_its_own_switch_read_when_caddy_loads_its_config(sites: dict[str, str]) -> None:
    assert "import maintenance {$VTT_MAINTENANCE_PROD:off} prod \"down for maintenance\"" in sites[DOMAIN]


def test_neither_site_reads_the_other_sites_switch(sites: dict[str, str]) -> None:
    assert "VTT_MAINTENANCE_PROD" not in sites[f"edge.{DOMAIN}"]
    assert "VTT_MAINTENANCE_EDGE" not in sites[DOMAIN]


def test_www_keeps_redirecting_to_the_apex_which_carries_the_maintenance_page(sites: dict[str, str]) -> None:
    """www only redirects: in maintenance the visitor lands on the apex's 503 page, so www needs no switch of its own."""
    www = sites[f"www.{DOMAIN}"]

    assert "import maintenance" not in www
    assert "reverse_proxy" not in www


def test_caddy_keeps_no_access_log_so_query_strings_are_never_written() -> None:
    """Characterisation: Caddy logs requests only where a `log` directive turns access logging on, and none does.

    Tickets are short-lived and single-purpose, but a URL is still better unlogged. Anyone adding a `log` directive must
    also delete the query from the logged URI (``request>uri query { delete ticket }``) and update this test.
    """
    assert not re.search(r"^\s*log\b", CADDYFILE.read_text(), flags=re.MULTILINE)
