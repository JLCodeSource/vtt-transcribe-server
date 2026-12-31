"""The production stack (compose project vtt-prod): pinned release image, its own PostgreSQL, real SMTP, behind Caddy."""

import ipaddress
import re

import pytest
import yaml
from botocore.credentials import EnvProvider

from tests import AWS_TEST_DIR, EDGE_COMPOSE, PROD_COMPOSE


@pytest.fixture
def prod() -> dict:
    return yaml.safe_load(PROD_COMPOSE.read_text())


@pytest.fixture
def server(prod: dict) -> dict:
    return prod["services"]["server"]


@pytest.fixture
def edge() -> dict:
    return yaml.safe_load(EDGE_COMPOSE.read_text())


def test_production_is_its_own_compose_project_with_volumes_edge_does_not_share(prod: dict, edge: dict) -> None:
    """Only the model download and the processing cache are Docker volumes (on the root disk): no user data is."""
    assert prod["name"] == "vtt-prod"
    assert prod["name"] != edge["name"]
    assert set(prod["volumes"]) == {"models", "jobs"}


def test_the_server_image_is_a_release_tag_read_from_the_one_pinned_variable(prod: dict) -> None:
    """Never `edge` or `latest`: the tag comes from VTT_SERVER_TAG (prod-release.env, the only place it is set)."""
    image = prod["services"]["server"]["image"]

    assert image == "ghcr.io/jlcodesource/vtt-transcribe-server:${VTT_SERVER_TAG:?set by update-prod.sh}"


def test_production_uses_its_own_pinned_postgresql(prod: dict) -> None:
    """The server supports PostgreSQL (asyncpg is a dependency): production gets a real database, not SQLite."""
    db = prod["services"]["db"]
    server = prod["services"]["server"]

    assert re.fullmatch(r"postgres:\d+\.\d+-alpine", db["image"])
    assert server["environment"]["DATABASE_URL"].startswith("postgresql://vtt:${PROD_POSTGRES_PASSWORD}@db:5432/")
    assert "ports" not in db


def test_nothing_in_production_publishes_a_host_port(prod: dict) -> None:
    """Caddy is the only way in: the server and the database are reached over compose networks."""
    for name, service in prod["services"].items():
        assert "ports" not in service, name


def test_the_server_trusts_forwarded_headers_from_caddys_prod_address_only(server: dict, edge: dict) -> None:
    caddy_address = edge["services"]["caddy"]["networks"]["prod"]["ipv4_address"]
    allowed = server["environment"]["FORWARDED_ALLOW_IPS"]

    assert allowed == caddy_address
    assert ipaddress.ip_address(caddy_address) in ipaddress.ip_network(edge["networks"]["prod"]["ipam"]["config"][0]["subnet"])


def test_caddy_reaches_the_prod_server_on_a_network_edge_does_not_use(prod: dict, edge: dict) -> None:
    proxy = prod["networks"]["proxy"]

    assert proxy == {"external": True, "name": "vtt-edge_prod"}
    assert prod["services"]["server"]["networks"]["proxy"]["aliases"] == ["prod-server"]
    assert "prod" not in edge["services"]["server"]["networks"]


def test_production_reads_its_own_secrets_and_real_smtp_from_the_boxs_env(prod: dict) -> None:
    """No env_file (edge's secrets and Mailpit must not leak in); every value is a PROD_ variable from the box's .env."""
    server = prod["services"]["server"]
    env = server["environment"]

    assert "env_file" not in server
    assert "mailpit" not in prod["services"]
    assert env["ENVIRONMENT"] == "production"
    for key in ("SECRET_KEY", "SESSION_SECRET", "ENCRYPTION_KEY", "SMTP_HOST", "SMTP_FROM"):
        assert env[key].startswith("${PROD_" + key), key
        assert ":?" in env[key], key  # unset or empty: compose refuses to start rather than run without it


def test_production_runs_the_budgeted_model_and_hostname(server: dict) -> None:
    env = server["environment"]

    assert env["VTT_LOCAL_MODEL"] == "base"
    assert env["FRONTEND_URL"] == env["VTT_PUBLIC_URL"] == "https://vtt-transcribe.co.uk"


def test_production_caps_every_ffmpeg_call_at_an_hour(server: dict) -> None:
    """Core scales ffmpeg's timeout to the input's claimed length; the ceiling stops a file that claims days."""
    assert server["environment"]["VTT_FFMPEG_TIMEOUT"] == "3600"


def test_postgresql_keeps_its_data_on_the_data_volume_and_never_on_the_root_disk(prod: dict) -> None:
    """/srv/vtt-pgdata/pgdata exists only on the mounted EBS volume (mount-data-volume.sh). With create_host_path off,
    compose refuses to start the database when the volume is not mounted instead of creating the folder on /."""
    assert prod["services"]["db"]["volumes"] == [
        {
            "type": "bind",
            "source": "/srv/vtt-pgdata/pgdata",
            "target": "/var/lib/postgresql/data",
            "bind": {"create_host_path": False},
        }
    ]


def test_uploads_go_to_the_s3_media_bucket_and_the_jobs_volume_is_only_a_cache(server: dict) -> None:
    env = server["environment"]

    assert env["VTT_MEDIA_STORE"] == "s3"
    assert env["VTT_MEDIA_BUCKET"].startswith("${PROD_MEDIA_BUCKET:?")
    assert env["AWS_REGION"] == "eu-west-2"
    assert not any(key.startswith(("AWS_ACCESS", "AWS_SECRET")) for key in env)  # the instance role only
    assert server["volumes"] == ["models:/app/models", "jobs:/app/jobs"]


def test_the_server_has_the_fixed_addresses_the_imds_guard_lets_through(prod: dict) -> None:
    """Only the production server may reach the instance role (imds-guard.sh): it needs a fixed address on both of its
    networks, whichever one carries its traffic to the metadata service."""
    networks = prod["services"]["server"]["networks"]
    addresses = {networks["default"]["ipv4_address"], networks["proxy"]["ipv4_address"]}
    guard = (AWS_TEST_DIR / "imds-guard.sh").read_text()
    allowed = set(re.search(r'^ALLOWED="([^"]*)"', guard, flags=re.MULTILINE).group(1).split())

    assert addresses == allowed
    subnet = ipaddress.ip_network(prod["networks"]["default"]["ipam"]["config"][0]["subnet"])
    assert ipaddress.ip_address(networks["default"]["ipv4_address"]) in subnet
    assert "ipv4_address" not in (prod["services"]["db"].get("networks") or {})  # the database is never let through


@pytest.mark.parametrize("provider", ["GOOGLE", "GITHUB"])
@pytest.mark.parametrize("part", ["CLIENT_ID", "CLIENT_SECRET"])
def test_oauth_settings_come_from_optional_prod_variables(server: dict, provider: str, part: str) -> None:
    """Sign-in with Google or GitHub is optional: an empty value turns the provider off, it must never stop production."""
    env = server["environment"]

    assert env[f"{provider}_{part}"] == f"${{PROD_{provider}_{part}:-}}"


def test_the_server_gets_the_media_users_key_when_the_box_has_one_and_never_the_ops_key(server: dict) -> None:
    """Lightsail has no instance role (tofu/lightsail.tf). On EC2 the variables are unset, so both arrive empty."""
    env = server["environment"]

    assert env["AWS_ACCESS_KEY_ID"] == "${PROD_MEDIA_AWS_ACCESS_KEY_ID:-}"
    assert env["AWS_SECRET_ACCESS_KEY"] == "${PROD_MEDIA_AWS_SECRET_ACCESS_KEY:-}"
    assert "OPS_AWS" not in PROD_COMPOSE.read_text()


def test_an_empty_key_leaves_boto3_looking_for_the_instance_role() -> None:
    """Characterisation of botocore, which the EC2 box now relies on: an empty AWS_ACCESS_KEY_ID counts as not set."""
    assert EnvProvider(environ={"AWS_ACCESS_KEY_ID": "", "AWS_SECRET_ACCESS_KEY": ""}).load() is None
