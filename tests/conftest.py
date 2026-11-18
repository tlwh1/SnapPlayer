"""Keep test managers from adding mock videos to the user's recent library."""

import pytest


@pytest.fixture(autouse=True)
def isolate_session_storage(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv("SESSION_STATE_DB_PATH", str(tmp_path / "session_states.db"))
