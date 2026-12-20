"""Every line of text the player reads. See the voice guide before changing one."""

ACCESS_PROMPT = "Paste your fine-grained GitHub token (it stays hidden): "
ACCESS_NOT_FINE_GRAINED = (
    "That is not a fine-grained token. Second Wind needs a fine-grained personal access token "
    "with read-only access to Contents and Metadata. Its name starts with github_pat_."
)
ACCESS_NEEDS_TERMINAL = (
    "Run this command in a terminal window, so the token can be typed hidden. Nothing was saved."
)
ACCESS_NOT_SAVED_CANCELLED = "Cancelled. Nothing was saved."
ACCESS_SAVED = "Saved the token for @{login} in the credential store (Windows Credential Manager)."
ACCESS_EXPIRES = "The token expires on {date}."
ACCESS_NO_EXPIRY = (
    "This token has no expiry date. A token with an expiry date is safer; Second Wind reminds "
    "you 7 days before it ends."
)
ACCESS_REJECTED_ON_SET = (
    "GitHub did not accept this token. Check that it is copied whole and has not expired, "
    "then run: uv run python -m second_wind token set"
)
GITHUB_UNREACHABLE = "GitHub could not be reached. Check the connection and try again."
GITHUB_RATE_LIMITED = "GitHub asked to wait a little. Try again in a few minutes."
GITHUB_UNEXPECTED = "GitHub gave an unexpected answer. Try again in a few minutes."
STORE_FAILED = "{reason}. Nothing was changed."
ACCESS_MISSING = "No token is saved yet. Add one with: uv run python -m second_wind token set"
ACCESS_STATUS = "A token for @{login} is saved."
ACCESS_STATUS_REJECTED = (
    "GitHub no longer accepts the saved token. It may have expired or been revoked. "
    "Create a new one and run: uv run python -m second_wind token set"
)
ACCESS_CLEARED = "Removed the saved token."
ACCESS_NOT_SAVED = "No token was saved."
