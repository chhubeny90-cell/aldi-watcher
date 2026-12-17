from datetime import datetime, timezone
import json
import pytest
from lidl_recovery_state import ProviderHold, RecoveryStateError, heartbeat, booking_marker, atomic_json, retry_after_seconds


def test_hold_survives_restart(tmp_path):
    p = tmp_path / 'hold.json'
    h = ProviderHold(p, clock=lambda: 1000)
    h.fail(minimum=240)
    h = ProviderHold(p, clock=lambda: 1100)
    assert h.remaining() == 140 and h.streak == 1
    h = ProviderHold(p, clock=lambda: 1241)
    assert h.remaining() == 0
    h.success()
    assert ProviderHold(p, clock=lambda: 1241).streak == 0


def test_denial_is_persistent_and_cannot_be_cleared_by_success(tmp_path):
    p = tmp_path / 'hold.json'
    h = ProviderHold(p, clock=lambda: 1000)
    h.fail(denied=True)
    h = ProviderHold(p, clock=lambda: 2000)
    h.success()
    assert ProviderHold(p, clock=lambda: 3000).denied


@pytest.mark.parametrize('bad', ['{', '{"until": "NaN", "streak": 1, "denied": false}', '{"until": 20, "streak": -1, "denied": false}'])
def test_invalid_hold_blocks(tmp_path, bad):
    p = tmp_path / 'hold.json'
    p.write_text(bad)
    with pytest.raises(RecoveryStateError):
        ProviderHold(p)


def test_startup_heartbeat_is_not_a_live_read():
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    h = heartbeat({'status': 'STARTING', 'observed_at': None}, phase='startup', now=now, pid=123)
    assert h['heartbeat_at'] == now.isoformat() and h['watcher_pid'] == 123
    assert h['watchdog_phase'] == 'startup' and h['observed_at'] is None


def test_inflight_marker_survives_process_boundary(tmp_path):
    p = booking_marker(tmp_path)
    atomic_json(p, {'watcher_pid': 1})
    assert json.loads(booking_marker(tmp_path).read_text()) == {'watcher_pid': 1}


def test_retry_after_parses_seconds_and_date():
    now = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
    assert retry_after_seconds('300', now) == 300
    assert retry_after_seconds('Thu, 17 Dec 2026 09:05:00 GMT', now) == 300
    assert retry_after_seconds('invalid', now) == 120


def test_booking_gate_cross_process(tmp_path):
    import os
    import subprocess
    import sys
    from lidl_recovery_state import BookingGate
    p = tmp_path / 'gate.lock'
    script = ("from pathlib import Path; import sys\n"
              "from lidl_recovery_state import BookingGate, BookingGateBusy\n"
              "try:\n    with BookingGate(Path(sys.argv[1])): pass\n"
              "except BookingGateBusy:\n    sys.exit(3)\n")
    env = dict(os.environ)
    env['PYTHONPATH'] = str(__import__('pathlib').Path(__import__('lidl_recovery_state').__file__).parent)
    def attempt():
        return subprocess.run([sys.executable, '-B', '-c', script, str(p)], env=env, timeout=10).returncode
    with BookingGate(p):
        assert attempt() == 3
    assert attempt() == 0


def test_hold_can_extend_without_extra_streak(tmp_path):
    p = tmp_path / 'hold.json'
    h = ProviderHold(p, clock=lambda: 1000)
    h.fail(minimum=120)
    h.extend(minimum=400)
    h = ProviderHold(p, clock=lambda: 1100)
    assert h.remaining() == 300 and h.streak == 1


def test_acceptance_marker_is_persistent_and_content_independent(tmp_path):
    from lidl_recovery_state import acceptance_read_only
    assert not acceptance_read_only(tmp_path)
    marker = tmp_path / 'acceptance-read-only.json'
    marker.write_text('invalid but still blocks')
    assert acceptance_read_only(tmp_path)
    assert marker.exists()
