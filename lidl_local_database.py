"""Lidl-only Windows journal support; shared ALDI database behavior stays unchanged."""
import hashlib
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from core.database import Database as BaseDatabase, RechargeLockedError, RechargeRecord


class Database(BaseDatabase):
    def acknowledge_at_restart(self, account_key, authorization_ref):
        """Release earlier attempts only after owning the single watcher lock.

        The account lock excludes any in-flight provider operation. Original
        states and errors are retained in an audit table, never marked SUCCESS.
        This must not be called by the polling loop.
        """
        if not authorization_ref or not account_key:
            raise ValueError('restart_acknowledgement_required')
        with self.account_lock('lidlconnect', account_key):
            with self._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute('''CREATE TABLE IF NOT EXISTS lidl_restart_acknowledgements (
                    recharge_id TEXT PRIMARY KEY, original_status TEXT NOT NULL,
                    original_error TEXT, acknowledged_at TEXT NOT NULL,
                    authorization_ref TEXT NOT NULL)''')
                rows = conn.execute('''SELECT r.recharge_id, r.status, r.error_message
                    FROM recharges r WHERE r.provider = 'lidlconnect' AND r.username = ?
                    AND r.status IN ('PENDING','UNKNOWN') AND NOT EXISTS (
                        SELECT 1 FROM recharge_manual_releases m
                        WHERE m.recharge_id = r.recharge_id AND m.provider = r.provider
                        AND m.username = r.username)''', (account_key,)).fetchall()
                now = datetime.now().isoformat()
                for rid, state, error in rows:
                    conn.execute('''INSERT INTO lidl_restart_acknowledgements
                        VALUES (?, ?, ?, ?, ?)''', (rid, state, error, now, authorization_ref))
                    if state == 'PENDING':
                        conn.execute("UPDATE recharges SET status='UNKNOWN', updated_at=? WHERE recharge_id=?",
                                     (now, rid))
                    conn.execute('''INSERT INTO recharge_manual_releases
                        (recharge_id, provider, username, released_at, authorization_ref)
                        VALUES (?, 'lidlconnect', ?, ?, ?)''', (rid, account_key, now, authorization_ref))
                return len(rows)

    def _init_schema(self):
        super()._init_schema()
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS recharge_manual_releases (
                    recharge_id TEXT PRIMARY KEY REFERENCES recharges(recharge_id),
                    provider TEXT NOT NULL CHECK(provider = 'lidlconnect'),
                    username TEXT NOT NULL,
                    released_at TEXT NOT NULL,
                    authorization_ref TEXT NOT NULL CHECK(length(trim(authorization_ref)) > 0)
                )
            """)

    @contextmanager
    def account_lock(self, provider: str, username: str):
        """Exclude recovery while a process can still issue a provider request.

        Nonblocking kernel locks are released even by os._exit/SIGKILL. All
        participating processes must use the same local journal and lock files.
        Never delete the lock file: doing so would create separate lock inodes.
        """
        digest = hashlib.sha256(f'{provider}\0{username}'.encode()).hexdigest()
        path = self.db_path.with_name(self.db_path.name + '.' + digest + '.lock')
        if os.name == 'nt':
            import errno
            import msvcrt
            import stat

            # Never follow a lock-file reparse point or share its identity with
            # another journal. The lock covers byte 0 even in an empty file.
            def verify_lock_path():
                info = path.lstat()
                if (not stat.S_ISREG(info.st_mode)
                        or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise RuntimeError('unsafe_account_lock_path')
                return info

            try:
                verify_lock_path()
            except FileNotFoundError:
                pass
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_BINARY, 0o600)
            try:
                if not os.path.samestat(os.fstat(fd), verify_lock_path()):
                    raise RuntimeError('account_lock_path_changed')
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise RechargeLockedError('account_operation_in_progress') from None
                    raise
                yield
            finally:
                os.close(fd)
            return
        if os.name != 'posix':
            raise RuntimeError('unsupported_account_lock_platform')
        import fcntl
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RechargeLockedError('account_operation_in_progress') from None
            yield
        finally:
            os.close(fd)

    def begin_recharge(self, provider: str, username: str, recent_success_guard_seconds: float = 0) -> str:
        recharge_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""
                SELECT r.recharge_id, r.status FROM recharges AS r
                WHERE r.provider = ? AND r.username = ?
                  AND (r.status = 'PENDING' OR (r.status = 'UNKNOWN' AND NOT EXISTS (
                    SELECT 1 FROM recharge_manual_releases AS m
                    WHERE m.recharge_id = r.recharge_id AND r.provider = 'lidlconnect'
                      AND m.provider = r.provider AND m.username = r.username
                  )))
                ORDER BY r.created_at DESC LIMIT 1
            """, (provider, username)).fetchone()
            if row:
                conn.rollback()
                raise RechargeLockedError(
                    f"Recharge blocked by existing {row[1]} operation {row[0]}"
                )
            if recent_success_guard_seconds > 0:
                cutoff = (datetime.now() - timedelta(seconds=recent_success_guard_seconds)).isoformat()
                recent_success = conn.execute("""
                    SELECT recharge_id FROM recharges
                    WHERE provider = ? AND username = ? AND status = 'SUCCESS'
                      AND updated_at >= ?
                    ORDER BY updated_at DESC LIMIT 1
                """, (provider, username, cutoff)).fetchone()
                if recent_success:
                    conn.rollback()
                    raise RechargeLockedError(
                        f"Recharge blocked by recent SUCCESS operation {recent_success[0]}"
                    )
            conn.execute("""
                INSERT INTO recharges
                (recharge_id, provider, username, status, error_message, created_at, updated_at)
                VALUES (?, ?, ?, 'PENDING', NULL, ?, ?)
            """, (recharge_id, provider, username, now, now))
            conn.commit()
            return recharge_id
        finally:
            conn.close()

    def manually_release_unknown(self, recharge_id: str, provider: str, username: str,
                                 authorization_ref: str):
        """Record an owner-authorized release, without inventing a provider outcome.

        Only this exact Lidl UNKNOWN is released. The original journal row and
        its timestamps remain untouched; new PENDING/UNKNOWN attempts still block.
        """
        if provider != 'lidlconnect':
            raise ValueError('manual_release_provider_not_allowed')
        if not isinstance(username, str) or not username.strip():
            raise ValueError('manual_release_account_required')
        if not isinstance(authorization_ref, str) or not authorization_ref.strip():
            raise ValueError('manual_release_authorization_required')
        authorization_ref = authorization_ref.strip()
        with self.account_lock(provider, username):
            with self._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                record = conn.execute(
                    'SELECT provider, username, status FROM recharges WHERE recharge_id = ?',
                    (recharge_id,),
                ).fetchone()
                if record is None:
                    raise KeyError('manual_release_transaction_missing')
                if record[:2] != (provider, username):
                    raise ValueError('manual_release_target_mismatch')
                if record[2] != 'UNKNOWN':
                    raise ValueError('manual_release_requires_unknown')
                existing = conn.execute(
                    'SELECT provider, username, released_at, authorization_ref '
                    'FROM recharge_manual_releases WHERE recharge_id = ?', (recharge_id,),
                ).fetchone()
                if existing is not None:
                    if (existing[0], existing[1], existing[3]) != (provider, username, authorization_ref):
                        raise ValueError('manual_release_authorization_conflict')
                    released_at = existing[2]
                else:
                    released_at = datetime.now().isoformat()
                    conn.execute(
                        'INSERT INTO recharge_manual_releases '
                        '(recharge_id, provider, username, released_at, authorization_ref) '
                        'VALUES (?, ?, ?, ?, ?)',
                        (recharge_id, provider, username, released_at, authorization_ref),
                    )
                return dict(recharge_id=recharge_id, provider=provider, username=username,
                            released_at=released_at, authorization_ref=authorization_ref)

    def get_blocking_recharges(self, provider: str, username: str):
        """Return unresolved blockers, excluding only explicitly released Lidl UNKNOWNs."""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT r.recharge_id, r.provider, r.username, r.status,
                       r.created_at, r.updated_at, r.error_message
                FROM recharges AS r
                WHERE r.provider = ? AND r.username = ?
                  AND (r.status = 'PENDING' OR (r.status = 'UNKNOWN' AND NOT EXISTS (
                    SELECT 1 FROM recharge_manual_releases AS m
                    WHERE m.recharge_id = r.recharge_id AND r.provider = 'lidlconnect'
                      AND m.provider = r.provider AND m.username = r.username
                  )))
                ORDER BY r.created_at
            """, (provider, username)).fetchall()
        return [RechargeRecord(recharge_id=r[0], provider=r[1], username=r[2], status=r[3],
                               created_at=datetime.fromisoformat(r[4]),
                               updated_at=datetime.fromisoformat(r[5]), error_message=r[6])
                for r in rows]
