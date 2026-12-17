"""M12 acceptance (store level): backup contents, passphrase-wrapped keys, restore into an empty instance, refusal
of damaged / newer archives before anything is touched, roll-back of a failed swap, retention, pre-migration backup,
schedule."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import zipfile
from datetime import datetime, timezone

import pytest

from ttywall.settings import SettingsStore, backup, db as dbmod
from ttywall.settings.backup import BackupError
from ttywall.settings.process import ProcessSettings
from ttywall.transport.pairing import DisplayService
from ttywall.web import passwords
from ttywall.web.tls import ensure_certificate

SECRET = "plain-secret-value-4711"
PASS = "correct horse battery"
KEY = "d" * 64


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for v in ("TTYWALL_SECRET_KEY", "TTYWALL_SECRET_KEY_FILE", "TTYWALL_DATA_DIR"):
        monkeypatch.delenv(v, raising=False)


def populate(dd):
    """A realistic instance: a source with a secret, a user, a paired display, a TLS certificate, an SSH key."""
    st = SettingsStore.open(ProcessSettings(data_dir=str(dd)))
    st.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    st.set_secret("plugins", "clk", "token", SECRET)
    st.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) VALUES (?,?,?,0,1)",
                  ("alice", passwords.hash_password("alice-password-1"), "admin"))
    st.db.execute("INSERT INTO sessions (id_hash, user_id, created, expires) VALUES ('h', 1, 1, 9e9)")
    st.audit("t", "something")
    disp = DisplayService(st)
    row, key = disp.create("wall1")
    tls = ensure_certificate(str(dd))
    (dd / "ssh_host_key").write_bytes(b"-----BEGIN FAKE SSH KEY-----\nabc\n")
    return st, key, tls


def tree(dd):
    """Every file of the data directory with a hash (a fingerprint of the state)."""
    out = {}
    for p in sorted(dd.rglob("*")):
        if p.is_file() and not p.name.endswith(("-wal", "-shm")) and "backups" not in p.parts:
            out[str(p.relative_to(dd))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def make(st, dd, **kw):
    return backup.build_archive(backup.from_db(st.db), kind="manual", data_dir=dd, box=st.box, **kw)


def members(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


# ---- contents ---------------------------------------------------------------------------------


def test_backup_without_passphrase_holds_no_key_and_no_clear_credential(tmp_path):
    st, key, tls = populate(tmp_path)
    data = make(st, tmp_path)
    parts = members(data)
    assert set(parts) == {"manifest.json", "ttywall.db"}
    raw = st.box.export_key()
    needles = [raw, raw.hex().encode(), base64.b64encode(raw), base64.urlsafe_b64encode(raw).rstrip(b"="),
               SECRET.encode(), b"PRIVATE KEY", b"FAKE SSH KEY", key.encode()]
    blobs = [data, *parts.values()]
    for blob in blobs:
        for n in needles:
            assert n not in blob
    # the database image is searched too (it is stored compressed in the zip)
    for n in needles:
        assert n not in parts["ttywall.db"]
    m = json.loads(parts["manifest.json"])
    assert m["keys"] is False and m["schema"] == st.db.version and m["instance_id"] == st.meta("instance_id")
    st.close()


def test_snapshot_drops_sessions_pairing_audit_but_keeps_the_rest(tmp_path):
    import sqlite3

    st, key, tls = populate(tmp_path)
    parts = members(make(st, tmp_path))
    conn = sqlite3.connect(":memory:")
    conn.deserialize(parts["ttywall.db"])
    for t in backup.STRIPPED_TABLES:
        assert conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM displays").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM secrets").fetchone()[0] == 1
    st.close()


def test_wrapped_backup_carries_keys_only_encrypted(tmp_path):
    st, key, tls = populate(tmp_path)
    data = make(st, tmp_path, passphrase=PASS)
    parts = members(data)
    assert set(parts) == {"manifest.json", "ttywall.db", "keys.enc"}
    raw = st.box.export_key()
    for blob in (data, *parts.values()):
        for n in (raw, base64.urlsafe_b64encode(raw).rstrip(b"="), b"PRIVATE KEY", b"FAKE SSH KEY", PASS.encode()):
            assert n not in blob
    m = json.loads(parts["manifest.json"])
    assert sorted(m["keys"]) == sorted(["secret.key", "tls/server.crt", "tls/server.key", "ssh_host_key"])
    with pytest.raises(BackupError) as e:
        backup.build_archive(backup.from_db(st.db), kind="manual", data_dir=tmp_path, box=st.box, passphrase="short")
    assert e.value.code == "weak_passphrase"
    st.close()


# ---- restore into a new, empty instance --------------------------------------------------------


def test_wrapped_backup_restores_a_complete_instance_elsewhere(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir(), dst.mkdir()
    st, key, tls = populate(src)
    data = make(st, src, passphrase=PASS)
    st.close()
    out = backup.restore_offline(dst, data, PASS)
    assert out["safety_backup"] is None and out["key_note"] is None
    st2 = SettingsStore.open(ProcessSettings(data_dir=str(dst)))
    try:
        assert st2.get_object("plugins", "clk").doc["type"] == "clock"
        assert st2.get_secret("plugins", "clk", "token") == SECRET  # same master key came along
        assert st2.secret_info()[0]["needs_reentry"] is False
        row = st2.db.one("SELECT password_hash FROM users WHERE name='alice'")
        assert passwords.verify_password("alice-password-1", row["password_hash"])
        # paired displays reconnect without pairing: same key hash, same certificate (their pin)
        assert DisplayService(st2).authenticate(key) is not None
        assert ensure_certificate(str(dst)).fingerprint == tls.fingerprint
        assert (dst / "ssh_host_key").read_bytes() == (src / "ssh_host_key").read_bytes()
        assert st2.db.one("SELECT count(*) c FROM sessions")["c"] == 0
    finally:
        st2.close()
    assert oct(os.stat(dst / "secret.key").st_mode & 0o777) == "0o600"
    assert oct(os.stat(dst / "tls" / "server.key").st_mode & 0o777) == "0o600"


def test_backup_without_keys_restores_settings_and_says_needs_reentry(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir(), dst.mkdir()
    st, key, tls = populate(src)
    data = make(st, src)
    st.close()
    # the new instance has another master key (generated on first start)
    st_new = SettingsStore.open(ProcessSettings(data_dir=str(dst)))
    kid = st_new.box.key_id
    st_new.close()
    out = backup.restore_offline(dst, data, None, current_key_id=kid)
    assert "needs re-entry" in out["key_note"]
    st2 = SettingsStore.open(ProcessSettings(data_dir=str(dst)))
    try:
        assert st2.get_object("plugins", "clk") is not None
        assert [s["needs_reentry"] for s in st2.secret_info()] == [True]
        assert DisplayService(st2).authenticate(key) is not None  # key hashes are in the database
        assert ensure_certificate(str(dst)).fingerprint != tls.fingerprint  # no TLS key in this backup
    finally:
        st2.close()
    # supplying the same master key (Kubernetes Secret, environment) makes the sources work
    monkeypatch.setenv("TTYWALL_SECRET_KEY", base64.urlsafe_b64encode(st.box.export_key()).decode())
    st3 = SettingsStore.open(ProcessSettings(data_dir=str(dst)))
    assert st3.get_secret("plugins", "clk", "token") == SECRET
    st3.close()


def test_restore_over_existing_data_keeps_a_safety_backup_and_the_old_keys(tmp_path):
    st, key, tls = populate(tmp_path)
    data = make(st, tmp_path, passphrase=PASS)
    old_key_text = (tmp_path / "secret.key").read_text()
    st.put_object("plugins", "later", {"id": "later", "type": "clock"}, actor="t")  # a change after the backup
    st.close()
    # other key files in the data directory: replaced by the backup's (here identical), old ones kept aside
    out = backup.restore_offline(tmp_path, data, PASS, current_key_id="x")
    assert out["safety_backup"].endswith("-prerestore.zip")
    st2 = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    assert st2.get_object("plugins", "later") is None and st2.get_object("plugins", "clk") is not None
    st2.close()
    saved = backup.read_backup(tmp_path, out["safety_backup"])
    assert backup.inspect(saved).manifest["kind"] == "prerestore"
    assert (tmp_path / "secret.key").read_text().strip() == old_key_text.strip()
    kept = list((tmp_path / "backups").glob("pre-restore-keys-*/secret.key"))
    assert len(kept) == 1


# ---- refusal before anything is touched ---------------------------------------------------------


def rezip(data, **changes):
    parts = members(data)
    parts.update(changes)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, v in parts.items():
            z.writestr(n, v)
    return out.getvalue()


def test_refused_archives_leave_the_data_directory_untouched(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir(), dst.mkdir()
    st, key, tls = populate(src)
    good = make(st, src)
    wrapped = make(st, src, passphrase=PASS)
    st.close()
    st_b, _, _ = populate(dst)
    st_b.close()
    before = tree(dst)
    parts = members(good)
    m = json.loads(parts["manifest.json"])
    newer = rezip(good, **{"manifest.json": json.dumps({**m, "schema": 99})})
    bad_db = bytearray(parts["ttywall.db"])
    bad_db[len(bad_db) // 2] ^= 0xFF
    cases = {
        "not a zip": (b"this is not a zip file at all", None, "bad_archive"),
        "truncated": (good[: len(good) // 2], None, "bad_archive"),
        "bit flip in the database": (rezip(good, **{"ttywall.db": bytes(bad_db)}), None, "corrupt"),
        "newer version": (newer, None, "too_new"),
        "extra member": (rezip(good, **{"../evil": b"x"}), None, "bad_archive"),
        "no database": (rezip(good, **{"ttywall.db": b""}), None, "corrupt"),
        "passphrase missing": (wrapped, None, "needs_passphrase"),
        "passphrase wrong": (wrapped, "not the passphrase", "wrong_passphrase"),
        "keys part damaged": (rezip(wrapped, **{"keys.enc": b"\0" * 80}), PASS, "wrong_passphrase"),
    }
    for label, (data, pw, code) in cases.items():
        with pytest.raises(BackupError) as e:
            backup.restore_offline(dst, data, pw)
        assert e.value.code == code, label
        assert tree(dst) == before, label
        assert not (dst / backup.STAGED).exists(), label
    assert not (dst / "backups").exists() or not list((dst / "backups").glob("*prerestore*"))


def test_a_database_that_fails_the_integrity_check_is_refused(tmp_path):
    import sqlite3

    st, *_ = populate(tmp_path)
    good = make(st, tmp_path)
    st.close()
    # a database that is valid SQLite but whose index disagrees with its table: integrity_check is not "ok"
    conn = sqlite3.connect(":memory:")
    conn.deserialize(members(good)["ttywall.db"])
    conn.execute("PRAGMA writable_schema=ON")
    conn.execute("CREATE TABLE junk (a)")
    img = conn.serialize()
    conn.close()
    m = json.loads(members(good)["manifest.json"])
    m["db_sha256"] = hashlib.sha256(img).hexdigest()
    data = rezip(good, **{"ttywall.db": img, "manifest.json": json.dumps(m)})
    backup.inspect(data)  # an extra table alone is fine
    c2 = sqlite3.connect(":memory:")
    c2.deserialize(img)
    c2.execute("CREATE INDEX junk_a ON junk (a)")
    c2.execute("INSERT INTO junk VALUES (1)")
    img2 = bytearray(c2.serialize())
    c2.close()
    # damage a page of the image: the check must notice (or the file cannot be read at all)
    img2[4096 * 2 + 10] ^= 0xFF
    m["db_sha256"] = hashlib.sha256(bytes(img2)).hexdigest()
    bad = rezip(good, **{"ttywall.db": bytes(img2), "manifest.json": json.dumps(m)})
    with pytest.raises(BackupError) as e:
        backup.inspect(bad)
    assert e.value.code == "corrupt"


def test_failed_swap_rolls_back_to_the_previous_state(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir(), dst.mkdir()
    st, *_ = populate(src)
    data = make(st, src, passphrase=PASS)
    st.close()
    st_b, _, _ = populate(dst)
    st_b.put_object("plugins", "mine", {"id": "mine", "type": "clock"}, actor="t")
    st_b.close()
    before = tree(dst)
    real = backup.shutil.copyfile
    calls = {"n": 0}

    def flaky(a, b, *k, **kw):
        calls["n"] += 1
        if calls["n"] == 3:  # database and master key are in place by now: the third file fails
            raise OSError(28, "No space left on device")
        return real(a, b, *k, **kw)

    monkeypatch.setattr(backup.shutil, "copyfile", flaky)
    with pytest.raises(OSError):
        backup.restore_offline(dst, data, PASS)
    monkeypatch.undo()
    assert tree(dst) == before
    assert not (dst / backup.STAGED).exists() and not (dst / backup.UNDO).exists()
    st2 = SettingsStore.open(ProcessSettings(data_dir=str(dst)))
    assert st2.get_object("plugins", "mine") is not None
    st2.close()


def test_a_swap_that_died_half_way_is_rolled_back_at_the_next_attempt(tmp_path):
    st, *_ = populate(tmp_path)
    st.close()
    before = tree(tmp_path)
    # simulate: originals moved to the undo directory, a new database already installed, then the process died
    undo = tmp_path / backup.UNDO
    undo.mkdir()
    os.replace(tmp_path / "ttywall.db", undo / "ttywall.db")
    (tmp_path / "ttywall.db").write_bytes(b"half written")
    assert backup.apply_staged(tmp_path) is None
    assert tree(tmp_path) == before and not undo.exists()


def test_incomplete_staging_is_discarded(tmp_path):
    (tmp_path / backup.STAGED / "files").mkdir(parents=True)
    (tmp_path / backup.STAGED / "files" / "ttywall.db").write_bytes(b"x")
    assert backup.apply_staged(tmp_path) is None
    assert not (tmp_path / backup.STAGED).exists()


# ---- retention, schedule, pre-migration ---------------------------------------------------------


def test_retention_keeps_n_scheduled_and_never_prunes_manual(tmp_path, monkeypatch):
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    backup.set_schedule(st.db, {"keep": 3})
    t = {"now": 1_800_000_000.0}
    monkeypatch.setattr(backup.time, "time", lambda: t["now"])
    names = []
    for i in range(6):
        t["now"] += 86400
        names.append(backup.run_scheduled(st.db, tmp_path, datetime.fromtimestamp(t["now"], timezone.utc)).name)
        if i < 2:
            backup.create_backup(backup.from_db(st.db), tmp_path, kind="manual")
            t["now"] += 1
    left = backup.list_backups(tmp_path)
    sched = sorted(b["name"] for b in left if b["kind"] == "scheduled")
    assert sched == sorted(names[-3:])
    assert len([b for b in left if b["kind"] == "manual"]) == 2
    assert all(b["readable"] and b["schema"] == st.db.version for b in left)
    assert all(oct(os.stat(tmp_path / "backups" / b["name"]).st_mode & 0o777) == "0o600" for b in left)
    st.close()


def test_schedule_due_once_per_day_and_validated(tmp_path):
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    assert backup.get_schedule(st.db) == {"enabled": True, "time": "03:00", "keep": 7}
    day = lambda h, m: datetime(2026, 12, 17, h, m, tzinfo=timezone.utc)  # noqa: E731
    assert not backup.due(st.db, day(2, 59))
    assert backup.due(st.db, day(3, 0))
    backup.run_scheduled(st.db, tmp_path, day(3, 0))
    assert not backup.due(st.db, day(23, 0))  # already made today
    assert backup.due(st.db, datetime(2026, 12, 18, 3, 1, tzinfo=timezone.utc))
    backup.set_schedule(st.db, {"enabled": False})
    assert not backup.due(st.db, datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc))
    for bad in ({"time": "25:00"}, {"keep": 0}, {"keep": "7"}, {"enabled": "yes"}, {"x": 1}):
        with pytest.raises(BackupError):
            backup.set_schedule(st.db, bad)
    st.close()


def test_staleness_warning(tmp_path):
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    created = float(st.meta("created"))
    assert backup.staleness(st.db, tmp_path, now=created + 3600) is None  # brand new
    assert "No backup exists" in backup.staleness(st.db, tmp_path, now=created + 3 * 86400)
    p = backup.create_backup(backup.from_db(st.db), tmp_path, kind="scheduled")
    assert backup.staleness(st.db, tmp_path, now=p.stat().st_mtime + 86400) is None
    assert "days old" in backup.staleness(st.db, tmp_path, now=p.stat().st_mtime + 3 * 86400)
    backup.set_schedule(st.db, {"enabled": False})
    assert backup.staleness(st.db, tmp_path, now=p.stat().st_mtime + 9 * 86400) is None
    st.close()


def test_pre_migration_backup_is_made_and_pruned_to_three(tmp_path, monkeypatch):
    SettingsStore.open(ProcessSettings(data_dir=str(tmp_path))).close()
    assert backup.list_backups(tmp_path) == []  # a fresh database needs no pre-migration backup
    steps = list(dbmod.MIGRATIONS)
    n = 0
    for i in range(4):  # four successive upgrades of the code
        steps.append(("CREATE TABLE extra%d (a)" % i,))
        monkeypatch.setattr(dbmod, "MIGRATIONS", list(steps))
        monkeypatch.setattr(dbmod, "SCHEMA_VERSION", len(steps))
        SettingsStore.open(ProcessSettings(data_dir=str(tmp_path))).close()
        n += 1
        pre = [b for b in backup.list_backups(tmp_path) if b["kind"] == "premigration"]
        assert len(pre) == min(n, 3)
        assert pre[0]["schema"] == len(steps) - 1  # the state BEFORE this migration
    # opening again at the same schema makes none
    SettingsStore.open(ProcessSettings(data_dir=str(tmp_path))).close()
    assert len([b for b in backup.list_backups(tmp_path) if b["kind"] == "premigration"]) == 3


def test_database_newer_than_the_code_still_refuses_to_start(tmp_path):
    from ttywall.settings import SchemaTooNew

    SettingsStore.open(ProcessSettings(data_dir=str(tmp_path))).close()
    import sqlite3

    c = sqlite3.connect(tmp_path / "ttywall.db")
    c.execute("PRAGMA user_version = 99")
    c.close()
    with pytest.raises(SchemaTooNew):
        SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    assert backup.list_backups(tmp_path) == []


def test_scheduled_backup_names_the_master_key_so_a_restore_elsewhere_can_warn(tmp_path):
    st, *_ = populate(tmp_path)
    p = backup.run_scheduled(st.db, tmp_path, datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc), st.box)
    ins = backup.inspect(p.read_bytes())
    assert ins.manifest["key_id"] == st.box.key_id and ins.keys == {} and not ins.manifest["keys"]
    assert "needs re-entry" in backup.key_note(ins, "another-key-id", False)
    assert "needs re-entry" in backup.key_note(ins, None, False)  # no key yet: a new one will be generated
    assert backup.key_note(ins, st.box.key_id, False) is None
    st.close()


def test_offline_restore_refuses_while_the_database_is_open(tmp_path):
    st, *_ = populate(tmp_path)
    data = make(st, tmp_path)
    before = tree(tmp_path)
    with pytest.raises(BackupError) as e:
        backup.restore_offline(tmp_path, data)
    assert e.value.code == "in_use" and tree(tmp_path) == before
    st.close()
    assert backup.database_in_use(tmp_path / "ttywall.db") is False
