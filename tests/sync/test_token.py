"""The token store: the GitHub token lives only in the system credential store (ADR-0003)."""

import pytest
from fakes.github import FINE_GRAINED_TOKEN
from fakes.keyring import BrokenKeyring, MemoryKeyring

from second_wind.sync.token import (
    ACCOUNT,
    SERVICE,
    InvalidToken,
    TokenStorageError,
    TokenStore,
    check_token_format,
)


def test_nothing_saved_reads_as_none() -> None:
    assert TokenStore(MemoryKeyring()).get() is None


def test_saved_token_is_read_back_from_the_credential_store() -> None:
    vault = MemoryKeyring()
    store = TokenStore(vault)
    store.set(FINE_GRAINED_TOKEN)
    assert store.get() == FINE_GRAINED_TOKEN
    assert vault.items == {(SERVICE, ACCOUNT): FINE_GRAINED_TOKEN}


def test_saving_replaces_the_previous_token() -> None:
    store = TokenStore(MemoryKeyring())
    store.set(FINE_GRAINED_TOKEN)
    store.set(FINE_GRAINED_TOKEN + "2")
    assert store.get() == FINE_GRAINED_TOKEN + "2"


def test_clear_removes_the_token_and_says_whether_one_was_saved() -> None:
    store = TokenStore(MemoryKeyring())
    store.set(FINE_GRAINED_TOKEN)
    assert store.clear() is True
    assert store.get() is None
    assert store.clear() is False


def test_surrounding_whitespace_from_a_paste_is_dropped() -> None:
    assert check_token_format(f"  {FINE_GRAINED_TOKEN}\n") == FINE_GRAINED_TOKEN


@pytest.mark.parametrize("value", ["", "   ", "ghp_classictoken", "github_pat_ with space"])
def test_only_fine_grained_tokens_are_accepted(value: str) -> None:
    with pytest.raises(InvalidToken) as error:
        check_token_format(value)
    assert value.strip() == "" or value.strip() not in str(error.value)


def test_store_refuses_a_malformed_token() -> None:
    vault = MemoryKeyring()
    with pytest.raises(InvalidToken):
        TokenStore(vault).set("ghp_classictoken")
    assert vault.items == {}


@pytest.mark.parametrize("action", ["get", "set", "clear"])
def test_credential_store_failures_never_carry_the_token(action: str) -> None:
    store = TokenStore(BrokenKeyring())
    with pytest.raises(TokenStorageError) as error:
        if action == "set":
            store.set(FINE_GRAINED_TOKEN)
        else:
            getattr(store, action)()
    assert FINE_GRAINED_TOKEN not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


def test_a_file_based_credential_store_is_refused() -> None:
    class PlaintextKeyring(MemoryKeyring):
        pass

    PlaintextKeyring.__module__ = "keyrings.alt.file"
    vault = PlaintextKeyring()
    with pytest.raises(TokenStorageError):
        TokenStore(vault).set(FINE_GRAINED_TOKEN)
    assert vault.items == {}
