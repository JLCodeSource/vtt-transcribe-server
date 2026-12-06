"""Tests for docker-compose configuration validation.

This module tests the docker-compose.yml configuration to ensure:
- All required services are defined
- Service dependencies are correctly configured
- Environment variables are properly set up
- Health checks are defined for critical services
- Networks and volumes are configured correctly
"""

import ipaddress
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent


@pytest.fixture
def docker_compose_path() -> Path:
    """Path to the docker-compose.yml file."""
    return ROOT / "docker-compose.yml"


@pytest.fixture
def docker_compose_config(docker_compose_path: Path) -> dict:
    """Load and parse docker-compose.yml."""
    with open(docker_compose_path) as f:
        return yaml.safe_load(f)


@pytest.fixture
def env_example_path() -> Path:
    """Path to the .env.example file."""
    return ROOT / ".env.example"


class TestDockerComposeStructure:
    """Test docker-compose.yml structure and configuration."""

    def test_docker_compose_file_exists(self, docker_compose_path: Path) -> None:
        """Verify docker-compose.yml exists."""
        assert docker_compose_path.exists(), "docker-compose.yml not found"

    def test_docker_compose_is_valid_yaml(self, docker_compose_config: dict) -> None:
        """Verify docker-compose.yml is valid YAML."""
        assert docker_compose_config is not None
        assert isinstance(docker_compose_config, dict)

    def test_all_required_services_defined(self, docker_compose_config: dict) -> None:
        """Verify all required services are defined."""
        services = docker_compose_config.get("services", {})
        required_services = ["db", "api", "frontend"]

        for service in required_services:
            assert service in services, f"Service '{service}' not defined"

    def test_database_service_configuration(self, docker_compose_config: dict) -> None:
        """Verify database service is properly configured."""
        db = docker_compose_config["services"]["db"]

        # Check image
        assert "postgres" in db["image"].lower()

        # Check environment variables
        env = db["environment"]
        assert "POSTGRES_DB" in env
        assert "POSTGRES_USER" in env
        assert "POSTGRES_PASSWORD" in env

        # Check health check
        assert "healthcheck" in db
        assert "test" in db["healthcheck"]

        # Check volume mounting
        assert "volumes" in db
        assert any("postgresql/data" in str(v) for v in db["volumes"])

    def test_api_service_configuration(self, docker_compose_config: dict) -> None:
        """Verify API service is properly configured."""
        api = docker_compose_config["services"]["api"]

        # Check build configuration
        assert "build" in api
        assert api["build"]["target"] == "api"

        # Check dependencies
        assert "depends_on" in api
        assert "db" in api["depends_on"]

        # Check health check
        assert "healthcheck" in api

        # Check port exposure
        assert "ports" in api

        # Check environment includes required vars
        env = api["environment"]
        assert "DATABASE_URL" in env
        assert "OPENAI_API_KEY" in env

    def test_frontend_service_configuration(self, docker_compose_config: dict) -> None:
        """Verify frontend service is properly configured."""
        frontend = docker_compose_config["services"]["frontend"]

        # Check build configuration
        assert "build" in frontend

        # Check it depends on API
        assert "depends_on" in frontend
        assert "api" in frontend["depends_on"]

        # Check profiles (frontend is optional)
        assert "profiles" in frontend
        assert "frontend" in frontend["profiles"]

    def test_volumes_defined(self, docker_compose_config: dict) -> None:
        """Verify required volumes are defined."""
        volumes = docker_compose_config.get("volumes", {})
        required_volumes = ["postgres_data", "upload_data"]

        for volume in required_volumes:
            assert volume in volumes, f"Volume '{volume}' not defined"

    def test_network_defined(self, docker_compose_config: dict) -> None:
        """Verify network is defined."""
        networks = docker_compose_config.get("networks", {})
        assert "vtt-network" in networks

    def test_all_services_use_network(self, docker_compose_config: dict) -> None:
        """Verify all services are connected to the network."""
        services = docker_compose_config["services"]

        for service_name, service in services.items():
            assert "networks" in service, f"Service '{service_name}' not connected to network"
            assert "vtt-network" in service["networks"]


class TestSessionSecret:
    """Every API worker must sign the OAuth state cookie with the same secret, so compose has to pass one in."""

    def test_the_api_service_passes_a_required_session_secret(self, docker_compose_config: dict) -> None:
        env = docker_compose_config["services"]["api"]["environment"]
        assert env["SESSION_SECRET"].startswith("${SESSION_SECRET:?"), "SESSION_SECRET must be required, not defaulted"


class TestEnvExampleFile:
    """Test .env.example file configuration."""

    def test_env_example_exists(self, env_example_path: Path) -> None:
        """Verify .env.example exists."""
        assert env_example_path.exists(), ".env.example not found"

    def test_env_example_has_required_vars(self, env_example_path: Path) -> None:
        """Verify all required environment variables are documented."""
        content = env_example_path.read_text()

        required_vars = [
            "POSTGRES_DB",
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "OPENAI_API_KEY",
            "SECRET_KEY",
            "DATABASE_URL",  # Should be in comments/examples
        ]

        for var in required_vars:
            assert var in content, f"Required variable '{var}' not in .env.example"

    def test_env_example_has_security_warnings(self, env_example_path: Path) -> None:
        """Verify security warnings are present."""
        content = env_example_path.read_text()

        # Check for REQUIRED warnings and security guidance
        assert "REQUIRED" in content, "Missing REQUIRED variable indicators"
        assert "secure" in content.lower(), "Missing security guidance"

    def test_env_example_structure(self, env_example_path: Path) -> None:
        """Verify .env.example has proper structure."""
        content = env_example_path.read_text()

        # Should have section headers (comments with separators)
        assert re.search(r"#.*={3,}", content), "Missing section headers"

        # Should have variable assignments
        assert re.search(r"^\w+=", content, re.MULTILINE), "Missing variable assignments"


DOCKERFILE = ROOT / "Dockerfile"


def _dockerfile() -> str:
    return DOCKERFILE.read_text()


def _stage(header: str) -> str:
    """The text of the Dockerfile stage that starts at ``header`` (e.g. ``FROM base AS api``), up to the next FROM."""
    match = re.search(rf"{re.escape(header)}.*?(?=FROM|\Z)", _dockerfile(), re.DOTALL)
    assert match, f"Stage '{header}' not found in Dockerfile"
    return match.group()


class TestDockerfileTargets:
    """Test Dockerfile multi-stage build targets."""

    def test_dockerfile_exists(self) -> None:
        """Verify Dockerfile exists."""
        assert DOCKERFILE.exists(), "Dockerfile not found"

    def test_dockerfile_has_required_targets(self) -> None:
        """Verify Dockerfile has all required build targets."""
        for target in ["builder", "base", "api", "api-ui"]:
            assert re.search(rf"FROM .+ AS {target}", _dockerfile()), f"Target '{target}' not found in Dockerfile"

    def test_api_target_exposes_port(self) -> None:
        """Verify API target exposes port 8000."""
        assert "EXPOSE 8000" in _stage("FROM base AS api")

    def test_worker_target_removed(self) -> None:
        """The worker stage was a placeholder and has been dropped."""
        assert "AS worker" not in _dockerfile()

    def test_api_ui_target_bundles_frontend(self) -> None:
        """api-ui is the optional single-container variant: api + built frontend served via VTT_STATIC_DIR."""
        section = _stage("FROM api AS api-ui")
        assert "VTT_STATIC_DIR" in section
        assert "web-builder" in section

    def test_core_ref_build_arg_installs_core_from_git_only_when_set(self) -> None:
        """CORE_REF empty keeps core from PyPI (the lockfile); a value installs core from git at that ref."""
        content = _dockerfile()
        assert re.search(r'^ARG CORE_REF=""$', content, re.MULTILINE)
        assert "git+https://github.com/JLCodeSource/vtt-transcribe@${CORE_REF}" in content
        assert re.search(r'if \[ -n "\$\{CORE_REF\}" \]', content)

    def test_build_shas_reach_the_runtime_environment(self) -> None:
        """BUILD_SHA / CORE_SHA are build args exported as env in the api stage, so /health and labels can show them."""
        section = _stage("FROM base AS api")
        for name in ("BUILD_SHA", "CORE_SHA"):
            assert f'ARG {name}="unknown"' in section
            assert f"{name}=${{{name}}}" in section


class TestDatabaseSchema:
    """The application owns the schema; a SQL init script with different tables broke sign-up on a fresh Postgres."""

    def test_no_sql_init_script_is_mounted_or_shipped(self) -> None:
        assert not (Path(__file__).parent.parent / "docker" / "init-db.sql").exists()
        compose = (ROOT / "docker-compose.yml").read_text()
        assert "docker-entrypoint-initdb.d" not in compose

    def test_startup_creates_the_tables_from_the_models(self) -> None:
        import inspect

        from vtt_server import database
        from vtt_server.models import User

        assert {"users", "transcription_jobs", "api_keys"} <= set(User.metadata.tables)

        assert "create_all" in inspect.getsource(database.init_db)


class TestProxyHeaders:
    """uvicorn must trust ``X-Forwarded-For`` from the bundled frontend proxy only, never from anywhere."""

    def test_the_image_runs_uvicorn_with_proxy_headers_and_trusts_only_localhost_by_default(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text()
        assert '"--proxy-headers"' in dockerfile
        assert "FORWARDED_ALLOW_IPS=127.0.0.1" in dockerfile

    @pytest.fixture
    def proxy_ip(self, docker_compose_config: dict) -> str:
        return docker_compose_config["services"]["frontend"]["networks"]["vtt-network"]["ipv4_address"]

    def test_compose_trusts_only_the_frontend_proxys_fixed_address(self, docker_compose_config: dict, proxy_ip: str) -> None:
        allowed = docker_compose_config["services"]["api"]["environment"]["FORWARDED_ALLOW_IPS"]
        assert allowed == f"${{FORWARDED_ALLOW_IPS:-{proxy_ip}}}"
        assert "*" not in allowed

    def test_the_network_has_a_fixed_subnet_holding_the_proxy_address(
        self, docker_compose_config: dict, proxy_ip: str
    ) -> None:
        subnet = docker_compose_config["networks"]["vtt-network"]["ipam"]["config"][0]["subnet"]
        assert ipaddress.ip_address(proxy_ip) in ipaddress.ip_network(subnet)
