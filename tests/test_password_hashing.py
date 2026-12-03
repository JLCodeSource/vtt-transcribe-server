"""Password hashing is direct bcrypt, and hashes written by the passlib era still verify."""

from vtt_server.auth import verify_password

# Produced by passlib 1.7.4 (CryptContext(schemes=["bcrypt"])) over bcrypt 4.3, before passlib was removed.
PASSLIB_HASH = "$2b$12$fTSjML.x50gOVN.lxvP0A.p3j0mSmIpTV1FF4O0GnANPVjwP0RIta"  # "correct horse battery"
PASSLIB_HASH_MULTIBYTE = "$2b$12$2FaH/QHmDQbMI4OFHYMtOOuVObrTto7CB0GiZsOj9nXmsRlUCHL6e"  # "é" * 36 (72 bytes)
PASSLIB_HASH_72 = "$2b$12$M.AwngTuyjvYTGUy.XJscOL6L0WhqAQ78cJ6ShuUyK56Z0KItUB12"  # "x" * 72


def test_hashes_written_by_passlib_still_verify() -> None:
    assert verify_password("correct horse battery", PASSLIB_HASH) is True
    assert verify_password("correct horse batterz", PASSLIB_HASH) is False
    assert verify_password("é" * 36, PASSLIB_HASH_MULTIBYTE) is True
    assert verify_password("x" * 72, PASSLIB_HASH_72) is True


def test_a_longer_password_still_matches_on_its_first_72_bytes() -> None:
    """Before, bcrypt silently ignored bytes past the 72nd; an old account must not be locked out by the swap."""
    assert verify_password("x" * 80, PASSLIB_HASH_72) is True
    assert verify_password("x" * 71 + "y" * 9, PASSLIB_HASH_72) is False
