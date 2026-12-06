#!/usr/bin/env python3
"""Generate secure secrets for vtt-transcribe configuration.

This script generates cryptographically secure keys required for the application:
- SECRET_KEY: Used for JWT token signing
- ENCRYPTION_KEY: Used for API key encryption (Fernet format)
- SESSION_SECRET: Signs the OAuth state cookie (the server needs 32+ characters, and one in production)

Usage:
    python scripts/generate_secrets.py [--format env|shell]

Examples:
    # Output in .env format (default)
    python scripts/generate_secrets.py

    # Output as shell export commands
    python scripts/generate_secrets.py --format shell

    # Append to .env file
    python scripts/generate_secrets.py >> .env
"""

import argparse
import secrets
import sys


def generate_secret_key(length: int = 32) -> str:
    """Generate a cryptographically secure random secret key.

    Args:
        length: Length of the secret key in bytes (default: 32)

    Returns:
        Hex-encoded secret key
    """
    return secrets.token_hex(length)


def generate_encryption_key() -> str:
    """Generate a Fernet encryption key.

    Returns:
        Base64-encoded Fernet key suitable for cryptography.fernet
    """
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        print(
            "Error: 'cryptography' package is required to generate encryption keys.",
            file=sys.stderr,
        )
        print("\nInstall it with one of the following commands:", file=sys.stderr)
        print("  uv sync --extra api", file=sys.stderr)
        print("  make install-api", file=sys.stderr)
        print("  pip install cryptography", file=sys.stderr)
        sys.exit(1)

    return Fernet.generate_key().decode()


def main() -> None:
    """Generate and output secure secrets."""
    parser = argparse.ArgumentParser(
        description="Generate secure secrets for vtt-transcribe",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--format",
        choices=["env", "shell"],
        default="env",
        help="Output format: 'env' for .env file format, 'shell' for export commands",
    )

    args = parser.parse_args()

    generated = {
        "SECRET_KEY": generate_secret_key(),
        "ENCRYPTION_KEY": generate_encryption_key(),
        "SESSION_SECRET": generate_secret_key(),
    }

    # Note: This script intentionally outputs newly generated secrets to stdout
    # for user configuration. These are NOT production secrets being leaked.
    if args.format == "shell":
        lines = [f"export {name}='{value}'\n" for name, value in generated.items()]
    else:  # env format
        lines = ["# Generated secrets - Add these to your .env file\n"]
        lines += [f"{name}={value}\n" for name, value in generated.items()]
    sys.stdout.write("".join(lines))  # nosec - intentional output for configuration


if __name__ == "__main__":
    main()
