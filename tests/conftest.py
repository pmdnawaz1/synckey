import pytest


@pytest.fixture()
def synckey_home(monkeypatch, tmp_path):
    monkeypatch.setenv("SYNCKEY_HOME", str(tmp_path))
    monkeypatch.delenv("SYNCKEY_DB", raising=False)
    return tmp_path


@pytest.fixture()
def ctx(synckey_home):
    from synckey.context import Context
    from synckey.db import sha256

    c = Context()
    c.db.set_meta("unified_key_hash", sha256("sk-synckey-test"))
    yield c
    c.close()
