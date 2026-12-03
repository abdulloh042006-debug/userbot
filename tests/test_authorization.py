import pytest

from abdulloh_assistant.security.authorization import (
    DENIAL_MESSAGE,
    OwnerAuthorizer,
    UnauthorizedError,
)

OWNER = 777000111


def test_owner_is_authorized():
    auth = OwnerAuthorizer(OWNER)
    assert auth.is_owner(OWNER)
    auth.require_owner(OWNER)  # does not raise


@pytest.mark.parametrize(
    "sender", [1, 0, -OWNER, OWNER + 1, None, "777000111", 777000111.0, True, b"1", [OWNER]]
)
def test_everyone_else_is_rejected(sender):
    auth = OwnerAuthorizer(OWNER)
    assert not auth.is_owner(sender)
    with pytest.raises(UnauthorizedError):
        auth.require_owner(sender)


def test_denial_exposes_nothing_internal():
    err = UnauthorizedError()
    assert str(err) == DENIAL_MESSAGE
    for word in ("owner", "777", "id", "config", "database", "telegram"):
        assert word not in str(err).lower()


def test_true_does_not_match_owner_id_one():
    auth = OwnerAuthorizer(1)
    assert auth.is_owner(1)
    assert not auth.is_owner(True)


@pytest.mark.parametrize("bad", [0, -1, True])
def test_invalid_owner_id_rejected(bad):
    with pytest.raises(ValueError):
        OwnerAuthorizer(bad)
