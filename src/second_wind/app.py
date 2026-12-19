"""Starts Second Wind and connects its parts.

For now the app has only the ``token`` commands, which save, check and remove the GitHub token
(ADR-0003). The sync loop is wired in here together with the window.
"""

import argparse
import getpass
import warnings
from collections.abc import Callable, Sequence
from datetime import datetime

from second_wind import __version__
from second_wind.sync.github import (
    GitHubClient,
    GitHubError,
    GitHubUnreachable,
    RateLimited,
    TokenRejected,
)
from second_wind.sync.token import (
    InvalidToken,
    TokenStorageError,
    TokenStore,
    check_token_format,
)
from second_wind.ui import copy

Output = Callable[[str], None]
ClientFactory = Callable[[str], GitHubClient]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="second_wind", description="Second Wind")
    commands = parser.add_subparsers(dest="command")
    token = commands.add_parser("token", help="manage the GitHub token")
    actions = token.add_subparsers(dest="action", required=True)
    actions.add_parser("set", help="save a new token in the credential store")
    actions.add_parser("status", help="check the saved token with GitHub")
    actions.add_parser("clear", help="remove the saved token")
    return parser


class _Stop(Exception):
    """The command already told the player what went wrong."""


def _check_with_github(
    token: str, make_client: ClientFactory, out: Output
) -> tuple[str, datetime | None]:
    """Ask GitHub who owns the token. Returns (login, expiry).

    ``TokenRejected`` is raised to the caller, which says what to do next. Any other failure is
    explained here and stops the command.
    """
    try:
        with make_client(token) as client:
            return client.current_user(), client.token_expires_at
    except RateLimited:
        out(copy.GITHUB_RATE_LIMITED)
    except GitHubUnreachable:
        out(copy.GITHUB_UNREACHABLE)
    except GitHubError:
        out(copy.GITHUB_UNEXPECTED)
    raise _Stop


def _show_expiry(expires_at: datetime | None, out: Output) -> None:
    if expires_at is None:
        out(copy.ACCESS_NO_EXPIRY)
    else:
        out(copy.ACCESS_EXPIRES.format(date=expires_at.date().isoformat()))


def token_set(
    store: TokenStore, make_client: ClientFactory, read_secret: Callable[[str], str], out: Output
) -> int:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = check_token_format(read_secret(copy.ACCESS_PROMPT))
    except getpass.GetPassWarning:
        out(copy.ACCESS_NEEDS_TERMINAL)
        return 1
    except (EOFError, KeyboardInterrupt):
        out(copy.ACCESS_NOT_SAVED_CANCELLED)
        return 1
    except InvalidToken:
        out(copy.ACCESS_NOT_FINE_GRAINED)
        return 1
    try:
        login, expires_at = _check_with_github(token, make_client, out)
    except TokenRejected:
        out(copy.ACCESS_REJECTED_ON_SET)
        return 1
    store.set(token)
    out(copy.ACCESS_SAVED.format(login=login))
    _show_expiry(expires_at, out)
    return 0


def token_status(store: TokenStore, make_client: ClientFactory, out: Output) -> int:
    token = store.get()
    if token is None:
        out(copy.ACCESS_MISSING)
        return 1
    try:
        login, expires_at = _check_with_github(token, make_client, out)
    except TokenRejected:
        out(copy.ACCESS_STATUS_REJECTED)
        return 1
    out(copy.ACCESS_STATUS.format(login=login))
    _show_expiry(expires_at, out)
    return 0


def token_clear(store: TokenStore, out: Output) -> int:
    out(copy.ACCESS_CLEARED if store.clear() else copy.ACCESS_NOT_SAVED)
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    store: TokenStore | None = None,
    make_client: ClientFactory = GitHubClient,
    read_secret: Callable[[str], str] = getpass.getpass,
    out: Output = print,
) -> int:
    args = _parser().parse_args(argv)
    if args.command != "token":
        out(f"second-wind {__version__}")
        return 0

    store = store or TokenStore()
    try:
        if args.action == "set":
            return token_set(store, make_client, read_secret, out)
        if args.action == "status":
            return token_status(store, make_client, out)
        return token_clear(store, out)
    except TokenStorageError as error:
        out(copy.STORE_FAILED.format(reason=error))
        return 1
    except _Stop:
        return 1
