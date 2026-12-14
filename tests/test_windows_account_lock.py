import os
import subprocess
import sys

import pytest

from lidl_local_database import Database


@pytest.mark.skipif(os.name != "nt", reason="Windows kernel lock")
def test_windows_account_lock_is_exclusive_across_processes(tmp_path):
    db_path = str(tmp_path / "fake_lidl.sqlite")
    db = Database(db_path)
    code = '''
import sys
from lidl_local_database import Database, RechargeLockedError
try:
    with Database(sys.argv[1]).account_lock("lidlconnect", sys.argv[2]):
        print("acquired")
except RechargeLockedError:
    print("busy")
'''
    def child(account):
        run = subprocess.run(
            [sys.executable, "-B", "-c", code, db_path, account],
            capture_output=True, text=True, timeout=10, check=True,
        )
        return run.stdout.strip()

    with db.account_lock("lidlconnect", "fake-sim-1"):
        assert child("fake-sim-1") == "busy"
        assert child("fake-sim-2") == "acquired"
    assert child("fake-sim-1") == "acquired"
