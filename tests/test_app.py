"""The ``token`` commands: save, check and remove the GitHub token (ADR-0003)."""

from collections.abc import Callable

import httpx
import pytest
from fakes.github import FINE_GRAINED_TOKEN, FakeGitHub
from fakes.keyring import BrokenKeyring, MemoryKeyring

import second_wind
from second_wind.app import main
from second_wind.sync.github import GitHubClient
from second_wind.sync.token import TokenStore


class Run:
    """Runs ``main`` with a fake credential store, a fake GitHub and captured output."""

    def __init__(self, github: FakeGitHub | None = None, vault=None) -> None:
        self.github = github or FakeGitHub()
        self.github.token = FINE_GRAINED_TOKEN
        self.vault = vault if vault is not None else MemoryKeyring()
        self.store = TokenStore(self.vault)
        self.lines: list[str] = []
        self.prompts: list[str] = []
        self.typed = FINE_GRAINED_TOKEN
        self.transport: httpx.BaseTransport = self.github.transport()

    def make_client(self, token: str) -> GitHubClient:
        return GitHubClient(token, transport=self.transport)

    def read_secret(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.typed

    def __call__(self, *argv: str) -> int:
        return main(
            list(argv),
            store=self.store,
            make_client=self.make_client,
            read_secret=self.read_secret,
            out=self.lines.append,
        )

    @property
    def output(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def run() -> Run:
    return Run()


def answer(status: int, **kwargs) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _request: httpx.Response(status, **kwargs)


def test_no_command_prints_the_version(run: Run) -> None:
    assert run() == 0
    assert second_wind.__version__ in run.output


def test_token_set_reads_the_token_hidden_checks_it_and_saves_it(run: Run) -> None:
    run.github.login = "dragon-keeper"
    run.github.headers["github-authentication-token-expiration"] = "2027-03-01 12:00:00 UTC"
    assert run("token", "set") == 0
    assert len(run.prompts) == 1
    assert run.store.get() == FINE_GRAINED_TOKEN
    assert "dragon-keeper" in run.output
    assert "2027-03-01" in run.output
    assert run.github.paths() == ["/user"]
    assert FINE_GRAINED_TOKEN not in run.output


def test_token_set_without_expiry_still_saves_and_suggests_one(run: Run) -> None:
    assert run("token", "set") == 0
    assert run.store.get() == FINE_GRAINED_TOKEN
    assert "expiry" in run.output.lower()


def test_token_set_refuses_a_classic_token_without_calling_github(run: Run) -> None:
    run.typed = "ghp_classictoken"
    assert run("token", "set") == 1
    assert run.store.get() is None
    assert run.github.requests == []
    assert "ghp_classictoken" not in run.output


def test_token_set_refuses_a_token_github_rejects(run: Run) -> None:
    run.transport = httpx.MockTransport(answer(401, json={"message": "Bad credentials"}))
    assert run("token", "set") == 1
    assert run.store.get() is None
    assert FINE_GRAINED_TOKEN not in run.output


def test_token_set_offline_saves_nothing(run: Run) -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    run.transport = httpx.MockTransport(offline)
    assert run("token", "set") == 1
    assert run.store.get() is None


def test_token_set_keeps_the_old_token_when_the_new_one_fails(run: Run) -> None:
    run.store.set(FINE_GRAINED_TOKEN + "old")
    run.transport = httpx.MockTransport(answer(401, json={"message": "Bad credentials"}))
    assert run("token", "set") == 1
    assert run.store.get() == FINE_GRAINED_TOKEN + "old"


def test_token_set_reports_a_broken_credential_store() -> None:
    run = Run(vault=BrokenKeyring())
    assert run("token", "set") == 1
    assert FINE_GRAINED_TOKEN not in run.output


def test_token_status_without_a_token_says_how_to_add_one(run: Run) -> None:
    assert run("token", "status") == 1
    assert "token set" in run.output
    assert run.github.requests == []


def test_token_status_shows_the_owner_and_expiry_never_the_token(run: Run) -> None:
    run.store.set(FINE_GRAINED_TOKEN)
    run.github.login = "dragon-keeper"
    run.github.headers["github-authentication-token-expiration"] = "2027-03-01 12:00:00 UTC"
    assert run("token", "status") == 0
    assert "dragon-keeper" in run.output
    assert "2027-03-01" in run.output
    assert FINE_GRAINED_TOKEN not in run.output


def test_token_status_with_a_rejected_token(run: Run) -> None:
    run.store.set(FINE_GRAINED_TOKEN)
    run.transport = httpx.MockTransport(answer(401, json={"message": "Bad credentials"}))
    assert run("token", "status") == 1
    assert "token set" in run.output


def test_token_status_offline(run: Run) -> None:
    run.store.set(FINE_GRAINED_TOKEN)
    run.transport = httpx.MockTransport(answer(503))
    assert run("token", "status") == 1


def test_token_clear_removes_the_saved_token(run: Run) -> None:
    run.store.set(FINE_GRAINED_TOKEN)
    assert run("token", "clear") == 0
    assert run.store.get() is None
    assert run("token", "clear") == 0
    assert run.github.requests == []


@pytest.mark.parametrize("interruption", [EOFError, KeyboardInterrupt])
def test_token_set_cancelled_at_the_prompt_saves_nothing(run: Run, interruption) -> None:
    def cancel(_prompt: str) -> str:
        raise interruption

    run.read_secret = cancel  # type: ignore[method-assign]
    assert run("token", "set") == 1
    assert run.store.get() is None
    assert run.github.requests == []


def test_token_set_refuses_input_that_would_be_echoed(run: Run) -> None:
    import getpass
    import warnings

    def echoing(_prompt: str) -> str:
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=1)
        return FINE_GRAINED_TOKEN

    run.read_secret = echoing  # type: ignore[method-assign]
    assert run("token", "set") == 1
    assert run.store.get() is None
    assert run.github.requests == []
