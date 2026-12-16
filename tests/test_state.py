import stat

import pytest

from myservice.core import state


def acct(label, url="http://127.0.0.1:1", saved_at=1.0):
    return {"label": label, "url": url, "host": "127.0.0.1", "cookies": [], "extra": {}, "saved_at": saved_at}


def test_session_file_is_private(home):
    state.save_account(acct("default"))
    assert stat.S_IMODE(state.session_file().stat().st_mode) == 0o600
    assert stat.S_IMODE(state.state_dir().stat().st_mode) == 0o700


def test_resolve_by_label_url_and_default(home):
    state.save_account(acct("work", "https://work.example.com"))
    state.save_account(acct("home", "https://home.example.com"))
    assert state.resolve_account()["label"] == "work"          # the first one saved is the default
    assert state.resolve_account("home")["label"] == "home"
    assert state.resolve_account("https://home.example.com/")["label"] == "home"
    state.save_config({**state.load_config(), "default_account": "home"})
    assert state.resolve_account()["label"] == "home"
    with pytest.raises(state.NoAccount, match="work, home"):
        state.resolve_account("nope")


def test_not_signed_in(home):
    with pytest.raises(state.NoAccount, match="login"):
        state.resolve_account()


def test_an_older_refresh_does_not_replace_a_newer_login(home):
    state.save_account(acct("default", saved_at=2.0))
    assert not state.save_account(acct("default", saved_at=3.0), expect_saved_at=1.0)
    assert state.find_account("default")["saved_at"] == 2.0
    assert state.save_account(acct("default", saved_at=3.0), expect_saved_at=2.0)


def test_remove_moves_the_default(home):
    state.save_account(acct("a"))
    state.save_account(acct("b"))
    assert state.remove_account("a")
    assert state.resolve_account()["label"] == "b"
    assert not state.remove_account("a")


def test_labels_cannot_leave_the_state_folder(home):
    with pytest.raises(ValueError):
        state.profile_dir("../escape")


def test_flags_from_env_beat_config(home, monkeypatch):
    assert state.writes_enabled() is False
    monkeypatch.setenv("MYSERVICE_WRITES", "1")
    assert state.writes_enabled() is True
