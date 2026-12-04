"""docs/AWS_EDGE.md tells the maintainer the exact callback URLs to register: they must be the ones the routes serve."""

from pathlib import Path

import pytest

from vtt_server.routes import oauth

DOC = (Path(__file__).parent.parent / "docs" / "AWS_EDGE.md").read_text()
PUBLIC_URL = "https://vtt-transcribe.co.uk"


def callback_url(provider: str) -> str:
    """The callback the server builds for ``provider``: its public URL plus the oauth_callback route's path."""
    route = next(r for r in oauth.router.routes if getattr(r, "name", "") == "oauth_callback")
    return PUBLIC_URL + route.path.replace("{provider}", provider)  # type: ignore[attr-defined]


@pytest.mark.parametrize("provider", ["google", "github"])
def test_the_docs_list_the_exact_callback_url_of_each_provider(provider: str) -> None:
    assert f"`{callback_url(provider)}`" in DOC


def test_the_docs_say_where_the_secrets_go_without_putting_them_in_chat_or_history() -> None:
    for key in ("PROD_GOOGLE_CLIENT_ID", "PROD_GOOGLE_CLIENT_SECRET", "PROD_GITHUB_CLIENT_ID", "PROD_GITHUB_CLIENT_SECRET"):
        assert key in DOC
    assert "read -rsp" in DOC


def test_the_docs_cover_creating_both_apps_the_audit_check_and_that_edge_stays_password_only() -> None:
    assert "Sign-in with Google and GitHub" in DOC
    assert "OAuth client ID" in DOC  # Google Cloud console
    assert "New OAuth App" in DOC  # GitHub developer settings
    assert "prod-oauth" in DOC
    assert "edge stays password-only" in DOC.lower()
