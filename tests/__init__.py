"""Tests for vtt-transcribe-server."""

from pathlib import Path

# The AWS edge box's deploy files, shared by the tests that read them
AWS_TEST_DIR = Path(__file__).parent.parent / "deploy" / "aws-test"
EDGE_COMPOSE = AWS_TEST_DIR / "compose.yml"

# 82 bytes: HS512 wants a key of at least 64 bytes (RFC 7518 section 3.2), or PyJWT warns
TEST_SECRET_KEY = "test-secret-key-for-jwt-signing-only-padded-to-at-least-sixty-four-bytes-for-hs512"
