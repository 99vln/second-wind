"""Keeps the GitHub token in the system credential store (ADR-0003).

On Windows that is Windows Credential Manager. The token is never logged, printed, written to a
file or put in an exception message.
"""

import re

import keyring
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

SERVICE = "second-wind"
ACCOUNT = "github-token"

_PLAINTEXT_BACKENDS = ("keyrings.alt",)
_FINE_GRAINED = re.compile(r"github_pat_[A-Za-z0-9_]+")


class InvalidToken(ValueError):
    """The text is not a fine-grained personal access token. The message never repeats it."""


class TokenStorageError(Exception):
    """The credential store could not be read or written."""


def check_token_format(value: str) -> str:
    """Return the token without surrounding whitespace, if it looks like a fine-grained token.

    Classic tokens (``ghp_...``) are refused: they cannot be limited to read-only access.
    """
    token = value.strip()
    if not _FINE_GRAINED.fullmatch(token):
        raise InvalidToken("not a fine-grained personal access token")
    return token


class TokenStore:
    """Reads, saves and removes the one GitHub token of this PC's player."""

    def __init__(self, backend: KeyringBackend | None = None) -> None:
        self._backend = backend

    def _vault(self) -> KeyringBackend:
        vault = self._backend if self._backend is not None else keyring.get_keyring()
        if type(vault).__module__.startswith(_PLAINTEXT_BACKENDS):
            # keyrings.alt keeps secrets in files, which ADR-0001 rules out.
            raise TokenStorageError(
                f"Refused a file-based credential store ({type(vault).__name__})"
            )
        return vault

    def get(self) -> str | None:
        try:
            return self._vault().get_password(SERVICE, ACCOUNT)
        except TokenStorageError:
            raise
        except Exception as error:
            raise TokenStorageError(_describe(error, "read")) from None

    def set(self, token: str) -> None:
        token = check_token_format(token)
        try:
            self._vault().set_password(SERVICE, ACCOUNT, token)
        except TokenStorageError:
            raise
        except Exception as error:
            raise TokenStorageError(_describe(error, "write")) from None

    def clear(self) -> bool:
        """Remove the token. Returns whether one was saved."""
        try:
            vault = self._vault()
            if vault.get_password(SERVICE, ACCOUNT) is None:
                return False
            vault.delete_password(SERVICE, ACCOUNT)
        except PasswordDeleteError:
            return False
        except TokenStorageError:
            raise
        except Exception as error:
            raise TokenStorageError(_describe(error, "update")) from None
        return True


def _describe(error: Exception, action: str) -> str:
    # Only the error's type: a backend message could, in theory, echo what it was given.
    return f"Could not {action} the credential store ({type(error).__name__})"
