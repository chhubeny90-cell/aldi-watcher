from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def test_authenticated_account_workflow_remains_disabled():
    text = _workflow("accounts.yml")
    assert "ALDI Accounts (disabled)" in text
    assert "Authenticated ALDI account automation is disabled." in text
    assert "ALDI_ACCOUNTS_ENC" not in text
    assert "ALDI_PASS" not in text
    assert "Install Chrome" not in text


def test_mail_monitor_does_not_receive_provider_password():
    text = _workflow("mail-trigger.yml")

    # Der Mail-Workflow ist seit dem 19.12.2026 auf Wunsch des Eigentümers pausiert.
    # Geprüft wird, dass er pausiert bleibt und weder Postfach noch Anbieter erreicht.
    assert "ALDI Usage Mail Monitor (paused)" in text
    assert "secrets." not in text
    assert "ALDI_PASS" not in text
    assert "ALDI_USER" not in text
    assert "usage_mail_notify.py" not in text
    assert "repository_dispatch" not in text

def test_main_workflow_has_no_authenticated_live_refill():
    text = _workflow("run.yml")

    assert "github_live_refill_http.py" not in text
    assert "github_live_refill.py" not in text
    assert "ALDI_MANUAL_AUTH_ONCE" not in text
    assert "ALDI_EXPECTED_ACCOUNT" not in text
    assert "ALDI_PASS:" not in text
    assert "AUTO_BOOK_ENABLED: 'false'" in text
    assert "portal_probe.py" in text


def test_policy_safe_24_7_workflow_cadence_is_preserved():
    mail = _workflow("mail-trigger.yml")
    # Pausierter Mail-Workflow: kein Zeitplan und kein Postfachzugriff.
    assert "ALDI Usage Mail Monitor (paused)" in mail
    assert "schedule:" not in mail
    assert "cron:" not in mail
    triggers = mail.split("\non:", 1)[1].split("\npermissions:", 1)[0]
    assert "workflow_dispatch:" in triggers
    assert "push:" not in triggers and "pull_request:" not in triggers
    assert "schedule:" not in _workflow("run.yml")
    assert "schedule:" not in _workflow("watchdog.yml")
    assert "schedule:" not in _workflow("accounts.yml")

def test_24_7_active_workflows_use_node24_compatible_action_generations():
    for name in ("run.yml", "mail-trigger.yml"):
        text = _workflow(name)
        assert "actions/checkout@v4" not in text
        assert "actions/setup-python@v5" not in text
        assert "browser-actions/setup-chrome@v1" not in text
        assert "actions/upload-artifact@v4" not in text

    run = _workflow("run.yml")
    mail = _workflow("mail-trigger.yml")
    assert "actions/checkout@v7.0.1" in run
    assert "actions/setup-python@v7.1.0" in run
    assert "browser-actions/setup-chrome@v2.2.0" in run
    assert "actions/upload-artifact@v7.0.2" in run
    # Der pausierte Mail-Workflow lädt keinen Code und keine Actions.
    assert "ALDI Usage Mail Monitor (paused)" in mail
    assert "uses:" not in mail

def test_disabled_workflows_have_no_provider_credentials_or_browser_runtime():
    for name in ("accounts.yml", "status-probe.yml", "watchdog.yml"):
        text = _workflow(name)
        assert "ALDI_PASS" not in text
        assert "ALDI_USER" not in text
        assert "browser-actions/setup-chrome" not in text


def test_login_diagnostics_workflow_is_explicitly_disabled():
    text = _workflow("login-format.yml")
    triggers = text.split("\non:", 1)[1].split("\npermissions:", 1)[0]
    assert "workflow_dispatch:" in triggers
    assert "push:" not in triggers and "schedule:" not in triggers and "pull_request:" not in triggers
    assert "ALDI Login Format Diagnostics (disabled)" in text
    assert "permissions:\n  contents: none\n" in text
    assert "jobs:\n  blocked:" in text
    assert "secrets." not in text
    assert "python aldi_public_login_controls.py" not in text
    assert "no provider request was made" in text

