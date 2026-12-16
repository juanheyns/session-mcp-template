"""Tools every fork keeps: which accounts are saved, and who you are signed in as."""
from . import settings
from . import state
from .registry import tool
from .transport import transport_for


@tool
def list_accounts() -> list:
    """List the saved logins (accounts): label, URL and user. Pass a label as `account` to other tools."""
    default = state.resolve_account().get("label") if state.accounts() else None
    return [{**state.account_summary(a), "default": a.get("label") == default} for a in state.accounts()]


@tool
def whoami(account: str | None = None) -> dict:
    """Check the session: who you are signed in as, live from the service."""
    t = transport_for(account)
    data = t.request("GET", settings.WHOAMI_PATH).ok().json()
    return {**settings.identity(data), "account": t.account["label"], "url": t.account["url"], "mode": t.mode}
