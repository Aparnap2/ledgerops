import pytest

from backend.application.security.passwords import hash_password, needs_rehash, verify_password

pytestmark = pytest.mark.unit


def test_argon2id_hash_is_salted_and_verifiable() -> None:
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")

    assert first.startswith("$argon2id$")
    assert first != second
    assert verify_password("correct horse battery staple", first)
    assert verify_password("correct horse battery staple", second)


def test_wrong_password_and_malformed_hash_fail_closed() -> None:
    hashed = hash_password("s3cret-value")

    assert not verify_password("s3cret-valuE", hashed)
    assert not verify_password("s3cret-value", "not-a-hash")


def test_current_parameters_do_not_need_rehash() -> None:
    assert not needs_rehash(hash_password("value"))
    assert needs_rehash("garbage")
