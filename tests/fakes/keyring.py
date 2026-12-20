"""An in-memory keyring backend, so tests never touch the real credential store."""

from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.items:
            raise PasswordDeleteError("not found")
        del self.items[(service, username)]


class BrokenKeyring(KeyringBackend):
    """A credential store that fails every call, like a locked or missing vault."""

    priority = 1  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        raise RuntimeError("vault unavailable")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise RuntimeError("vault unavailable")

    def delete_password(self, service: str, username: str) -> None:
        raise RuntimeError("vault unavailable")
