# Database Backup, Restore & Migration Guide (`signal-watch`)

`signal-watch` stores its durable Book of Business, scans, contacts, raw evidence, and assessments in a local SQLite database configured via `SIGNAL_WATCH_DB_PATH` (default: `data/signals.db`, running in `WAL` journal mode).

---

## 1. Online Backup Procedure (Safe While Running)

Because SQLite runs in WAL mode (`signals.db`, `signals.db-wal`, `signals.db-shm`), **do not** copy `signals.db` with plain `cp`/`Copy-Item` while the backend is running—you could miss uncheckpointed WAL pages. Use SQLite's online backup API via Python instead:

### Windows PowerShell
```powershell
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
New-Item -ItemType Directory -Force -Path data\backups | Out-Null
backend\.venv\Scripts\python.exe -c "
import sqlite3
src = sqlite3.connect('data/signals.db')
dst = sqlite3.connect('data/backups/signals-$stamp.db')
with dst:
    src.backup(dst)
dst.close()
src.close()
print('Backup complete: data/backups/signals-$stamp.db')
"
```

### macOS / Linux
```bash
stamp=$(date +%Y%m%d-%H%M%S)
mkdir -p data/backups
backend/.venv/bin/python -c "
import sqlite3
src = sqlite3.connect('data/signals.db')
dst = sqlite3.connect('data/backups/signals-${stamp}.db')
with dst:
    src.backup(dst)
dst.close()
src.close()
print('Backup complete: data/backups/signals-${stamp}.db')
"
```

### Verify Backup Integrity
```powershell
backend\.venv\Scripts\python.exe -c "
import sqlite3
conn = sqlite3.connect('data/backups/signals-<STAMP>.db')
print('integrity_check:', conn.execute('PRAGMA integrity_check').fetchone()[0])
print('migrations:', conn.execute('SELECT version, name, applied_at FROM schema_migrations ORDER BY version').fetchall())
print('accounts:', conn.execute('SELECT COUNT(*) FROM accounts').fetchone()[0])
print('signals:', conn.execute('SELECT COUNT(*) FROM signals').fetchone()[0])
conn.close()
"
```

---

## 2. Restore Procedure

1. **Stop the backend server** so no open connections hold WAL locks.
2. **Preserve the current files** before overwriting:
   ```powershell
   Move-Item data\signals.db data\signals.db.pre-restore -Force
   Remove-Item data\signals.db-wal, data\signals.db-shm -ErrorAction SilentlyContinue
   ```
3. **Restore the verified backup**:
   ```powershell
   Copy-Item data\backups\signals-<STAMP>.db data\signals.db -Force
   ```
4. **Verify integrity and restart the backend**:
   ```powershell
   backend\.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('data/signals.db'); print(c.execute('PRAGMA integrity_check').fetchone())"
   ```
   Starting the backend automatically runs `db.init_db()`, verifies applied versions in `schema_migrations`, and flags any interrupted in-flight scans for safe recovery.

---

## 3. Repeatable Schema Migrations

- Migrations are versioned in `backend/app/migrations.py` and tracked in the `schema_migrations(version, name, applied_at)` table.
- Always run an online backup (Section 1) before upgrading to a new release.
- Re-running `db.init_db()` is idempotent: already-applied migration versions are skipped safely, and historical `scans`, `contacts`, `activities`, and `signals` (including workflow statuses, `agent_notes`, and `dismiss_reason`) are never overwritten or deleted.
