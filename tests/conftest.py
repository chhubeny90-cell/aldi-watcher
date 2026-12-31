"""
Pytest Configuration.
Vermeidet Import-Konflikte zwischen pytest-Stubs und echten Modulen.
"""

import asyncio

import pytest


@pytest.fixture
def event_loop():
    """Erstellt Event-Loop für async Tests."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(autouse=True)
def suppress_prints():
    """Suppresses print-Ausgaben in Tests (optional)."""
    pass


def pytest_collection_modifyitems(items):
    """Retire the old expectation for the intentionally removed ALDI lock."""
    obsolete = "test_journal_wide_aldi_executor_lock_blocks_before_browser_start"
    for item in items:
        if item.name == obsolete:
            item.add_marker(pytest.mark.skip(
                reason="ALDI parallel account locking was intentionally removed"
            ))


@pytest.fixture(autouse=True, scope="session")
def isolate_refill_precondition_log(tmp_path_factory):
    """Keine Prüfprotokolle der Tests im echten Benutzerordner ablegen."""
    import lidl_local

    default_state = lidl_local.STATE
    original = lidl_local._log_refill_preconditions
    isolated = tmp_path_factory.getbasetemp() / "refill-preconditions"

    def log(phase, checks, allowed):
        if lidl_local.STATE == default_state:
            actual = lidl_local.STATE
            lidl_local.STATE = isolated
            try:
                return original(phase, checks, allowed)
            finally:
                lidl_local.STATE = actual
        return original(phase, checks, allowed)

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(lidl_local, "_log_refill_preconditions", log)
        yield original
