"""Exercise the Windows backup helper against an isolated live PostgreSQL cluster."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO = Path(__file__).resolve().parents[2]
WINDOWS = Path(os.environ["SYSTEMROOT"])
POWERSHELL = WINDOWS / "System32/WindowsPowerShell/v1.0/powershell.exe"
ICACLS = WINDOWS / "System32/icacls.exe"


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def run(args, *, env=None, stdin=None, protocol=False, timeout=45):
    result = subprocess.run(
        list(map(str, args)), input=stdin, env=env, cwd=REPO,
        stdout=subprocess.PIPE if protocol else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=timeout,
    )
    if protocol:
        return json.loads(result.stdout.decode("utf-8-sig"))
    if result.returncode:
        raise RuntimeError(f"Fixture command failed: {Path(args[0]).name}, exit {result.returncode}")


def check(name, outcome):
    if not outcome:
        raise RuntimeError(name)
    print(name, flush=True)


def checked_trial_result(result):
    # Both trial paths first prove the identity of the temporary cluster. Permit only
    # the documented diagnostics, never a path, arbitrary exception message or extra key.
    fields = dict(result)
    decoder = fields.pop("data_directory_decoder", None)
    relative = fields.pop("data_directory_relative", None)
    utf8 = fields.pop("utf8_samefile", None)
    acp = fields.pop("windows_acp_samefile", None)
    expected = {"utf-8": (True, False), "windows-acp": (False, True),
                "pid-and-control-identity": (False, False)}
    check("restore used a recognized private cluster identity",
          all(type(x) is bool for x in (relative, utf8, acp)) and expected.get(decoder) == (utf8, acp))
    return fields


def observe_trial(verify, directory):
    trial_port = None
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(verify)
        while not pending.done():
            for pid_file in directory.glob(".restore-*/cluster/postmaster.pid"):
                try:
                    raw = pid_file.read_text(encoding="utf-8").splitlines()
                    current_port = int(raw[3])
                    with socket.create_connection(("127.0.0.1", current_port), timeout=.2):
                        trial_port = current_port
                except (OSError, IndexError, ValueError):
                    pass
            time.sleep(.03)
        result = pending.result()
    return result, trial_port


def check_trial_cleanup(directory, trial_port, source_port):
    check("trial listened on an independent loopback port", trial_port is not None and trial_port != source_port)
    with socket.socket() as probe:
        probe.settimeout(.5)
        check("trial listener stopped", probe.connect_ex(("127.0.0.1", trial_port)) != 0)
    check("trial scratch directory removed", not list(directory.glob(".restore-*")))


def main(runtime_source, fixture_parent):
    with tempfile.TemporaryDirectory(prefix="tl-backup-fixture-", dir=fixture_parent) as work:
        root = Path(work)
        sid_rights = os.environ["USERDOMAIN"] + "\\" + os.environ["USERNAME"] + ":(OI)(CI)F"
        run([ICACLS, root, "/inheritance:r", "/grant:r", sid_rights])
        app = root / "app"
        app.mkdir()
        for entry in ("config", "enterprise_portal", "workbench"):
            shutil.copytree(REPO / entry, app / entry, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(REPO / "manage.py", app)
        runtime = root / "runtime"
        shutil.copytree(runtime_source / "postgresql", runtime / "postgresql")
        shutil.copytree(runtime_source / "python", runtime / "python")
        packages = runtime / "python-packages"
        env = os.environ.copy()
        env["TL_BACKUP_FIXTURE_PACKAGES"] = str(runtime_source / "python-packages")
        env["TL_BACKUP_FIXTURE_LINK"] = str(packages)
        run([POWERSHELL, "-NoProfile", "-Command",
             "New-Item -ItemType Junction -Path $env:TL_BACKUP_FIXTURE_LINK -Target $env:TL_BACKUP_FIXTURE_PACKAGES | Out-Null"],
            env=env)
        web_port, db_port = port(), port()
        while web_port == db_port:
            db_port = port()
        pgdata = root / "postgres-data"
        pgbin = runtime / "postgresql/bin"
        python = runtime / "python/python.exe"
        password, django_secret = secrets.token_hex(32), secrets.token_hex(48)
        secrets_dir = root / "secrets"
        secrets_dir.mkdir()
        password_file = secrets_dir / "initdb-password"
        password_file.write_text(password, encoding="ascii")
        run([pgbin / "initdb.exe", "-D", pgdata, "-U", "postgres", f"--pwfile={password_file}",
             "--auth-local=scram-sha-256", "--auth-host=scram-sha-256", "--encoding=UTF8", "--no-locale"])
        password_file.unlink()
        server = None
        run([pgbin / "pg_ctl.exe", "-D", pgdata, "-l", root / "pg.log",
             "-o", f"-h 127.0.0.1 -p {db_port}", "-w", "-t", "15", "start"])
        try:
            env.update({
                "PYTHONPATH": str(packages), "DJANGO_SETTINGS_MODULE": "config.enterprise_settings",
                "TRADELOOM_ENTERPRISE_SECRET_KEY": django_secret, "TRADELOOM_ENTERPRISE_DATA_ROOT": str(root),
                "TRADELOOM_ENTERPRISE_ALLOWED_HOSTS": "127.0.0.1,localhost", "TRADELOOM_ENTERPRISE_BIND_HOST": "127.0.0.1",
                "TRADELOOM_DB_NAME": "tradeloom_enterprise", "TRADELOOM_DB_USER": "tradeloom_enterprise",
                "TRADELOOM_DB_PASSWORD": password, "TRADELOOM_DB_HOST": "127.0.0.1", "TRADELOOM_DB_PORT": str(db_port),
                "TRADELOOM_ENTERPRISE_HTTPS": "0", "TRADELOOM_OPERATIONS_VAULT_DIR": str(root / "operations-vault"),
            })
            admin_env = {**env, "PGPASSWORD": password}
            psql = [pgbin / "psql.exe", "-h", "127.0.0.1", "-p", db_port, "-U", "postgres", "-v", "ON_ERROR_STOP=1"]
            sql = f"CREATE ROLE tradeloom_enterprise LOGIN PASSWORD '{password}';\n"
            sql += "CREATE DATABASE tradeloom_enterprise OWNER tradeloom_enterprise;\n"
            sql += "CREATE DATABASE backup_restore_test OWNER tradeloom_enterprise;\n"
            run([*psql, "-d", "postgres"], env=admin_env, stdin=sql.encode("ascii"))
            configuration = {
                "install_root": str(root), "app_root": str(app), "runtime_root": str(runtime),
                "postgres_data": str(pgdata), "http_port": web_port, "postgres_port": db_port,
                "https_enabled": False,
            }
            (root / "server-config.json").write_text(json.dumps(configuration), encoding="utf-8")
            (secrets_dir / "service-secrets.json").write_text(json.dumps({
                "django_secret_key": django_secret, "database_password": password,
                "database_name": "tradeloom_enterprise", "database_user": "tradeloom_enterprise",
            }), encoding="utf-8")
            run([python, "-B", app / "manage.py", "migrate", "--noinput"], env=env)
            fixture_script = r"""
import json
import sys
from datetime import timedelta
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import django
django.setup()
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import connection
from django.utils import timezone
from enterprise_portal.email_login import VERIFIED, fingerprint
from enterprise_portal.models import EmailBindingChallenge

if sys.argv[2] == 'restore':
    assert get_user_model().objects.filter(username='fixture-owner', is_superuser=True).exists()
    assert get_user_model().objects.get(username='fixture-operator').groups.filter(name='服务运维员').exists()
    with connection.cursor() as cursor:
        cursor.execute('SELECT id, payload FROM backup_fixture ORDER BY id')
        assert cursor.fetchall() == [(1, 'synthetic-workflow'), (2, 'synthetic-order')]
    print(json.dumps(True))
    raise SystemExit

owner = get_user_model().objects.create_superuser('fixture-owner', 'owner@example.invalid', 'fixture-owner-pass')
operator = get_user_model().objects.create_superuser('fixture-operator', 'operator@example.invalid', 'fixture-operator-pass')
operator.groups.add(Group.objects.create(name='服务运维员'))
staff = get_user_model().objects.create_user('fixture-staff', 'staff@example.invalid', 'fixture-staff-pass', is_staff=True)
unbound = get_user_model().objects.create_superuser('fixture-unbound', 'unbound@example.invalid', 'fixture-unbound-pass')
for user in (owner, operator, staff):
    EmailBindingChallenge.objects.create(user=user, verified_email=user.email)

def session(user, verified=True, legacy=False, expired=False):
    record = SessionStore()
    record[SESSION_KEY] = str(user.pk)
    record[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
    record[HASH_SESSION_KEY] = user.get_session_auth_hash()
    if verified:
        record[VERIFIED] = fingerprint(user)
    if legacy:
        record['_tradeloom_local_console'] = 'legacy-test'
    record.create()
    if expired:
        Session.objects.filter(session_key=record.session_key).update(expire_date=timezone.now()-timedelta(minutes=1))
    return record.session_key

with connection.cursor() as cursor:
    cursor.execute('CREATE TABLE backup_fixture (id integer primary key, payload text)')
    cursor.execute('INSERT INTO backup_fixture VALUES (%s, %s), (%s, %s)',
                   (1, 'synthetic-workflow', 2, 'synthetic-order'))
print(json.dumps(dict(owner=session(owner), staff=session(staff), operator=session(operator),
                      missing=session(owner, verified=False), legacy=session(owner, legacy=True),
                      expired=session(owner, expired=True), unbound=session(unbound))))
"""
            script = root / "fixture.py"
            script.write_text(fixture_script, encoding="utf-8")
            sessions = run([python, "-B", script, app, "seed"], env=env, protocol=True)
            run([python, "-B", app / "manage.py", "collectstatic", "--noinput"], env=env)
            listen_at = f"127.0.0.1:{web_port}"
            serve = ["serve_enterprise", listen_at] if (packages / "waitress/__init__.py").is_file() else [
                "runserver", listen_at, "--noreload", "--insecure",
            ]
            with (root / "web.log").open("w") as log:
                server = subprocess.Popen([str(python), "-B", str(app / "manage.py"), *serve],
                                          cwd=app, env=env, stdout=log,
                                          stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
            (root / "django.pid").write_text(str(server.pid), encoding="ascii")
            health = f"http://127.0.0.1:{web_port}/api/health"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _ in range(100):
                try:
                    with opener.open(health, timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError(f"private web process exited: {server.returncode}")
                    time.sleep(.1)
            else:
                raise RuntimeError("private web health endpoint unavailable")

            def backup(action, session_key, **extra):
                result = run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                              "-File", REPO / "scripts/ServerGuiBackend.ps1", "-DataRoot", root,
                              "-Action", "backup-" + action],
                             stdin=json.dumps({"sessionKey": session_key, **extra}).encode() + b"\n",
                             protocol=True, timeout=290)
                serialized = json.dumps(result)
                assert all(value not in serialized for value in (password, django_secret, session_key))
                return result

            for role in ("staff", "operator", "missing", "legacy", "expired", "unbound"):
                check(f"{role} session refused", backup("start", sessions[role]) == {"ok": False, "code": "denied"})
            check("arbitrary destination refused", backup("start", sessions["owner"], directory="elsewhere")
                  == {"ok": False, "code": "denied"})
            owner = sessions["owner"]
            latest = backup("status", owner)
            check("verified owner sees empty status and destination", latest.get("ok") and latest["latest"] is None)
            directory = root / "backups/database"
            check("status does not create destination", not directory.exists())
            directory.parent.mkdir()
            run([ICACLS, directory.parent, "/grant", "*S-1-1-0:(OI)(CI)RX"])
            try:
                check("an ACL that allows ordinary users is refused",
                      backup("start", owner) == {"ok": False, "code": "failed"} and not directory.exists())
            finally:
                run([ICACLS, directory.parent, "/remove:g", "*S-1-1-0"])
            result = backup("start", owner)
            check("online custom backup published", result.get("ok") and result["latest"]["bytes"] > 0)
            archive = directory / result["latest"]["name"]
            check("status reports same archive", backup("status", owner) == result and archive.is_file())
            marker = archive.with_suffix(".hmac")
            marker_bytes = marker.read_bytes()
            marker.unlink()
            check("legacy archive remains visible and requires a new backup",
                  backup("status", owner)["latest"]["verifiable"] is False
                  and backup("verify", owner) == {"ok": False, "code": "unverified"})
            marker.write_bytes(bytes(32))
            check("changed signature rejected", backup("verify", owner) == {"ok": False, "code": "unverified"})
            marker.write_bytes(marker_bytes)
            original = archive.read_bytes()
            archive.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            check("changed archive rejected", backup("verify", owner) == {"ok": False, "code": "unverified"})
            archive.write_bytes(original)
            for role in ("staff", "operator", "missing", "legacy", "expired", "unbound"):
                check(f"{role} verification refused", backup("verify", sessions[role]) == {"ok": False, "code": "denied"})
            check("arbitrary archive refused", backup("verify", owner, archive=archive.name)
                  == {"ok": False, "code": "denied"})
            verified, trial_port = observe_trial(lambda: backup("verify", owner), directory)
            local_at = verified.get("latest", {}).get("localAt")
            check("local verification has its own time and keeps the creation job",
                  type(local_at) is int and local_at > 0 and result["latest"]["localAt"] is None)
            result = {**result, "latest": {**result["latest"], "localAt": local_at}}
            check(f"isolated empty database restored with matching company and readable critical tables ({verified.get('code', 'ok')})",
                  checked_trial_result(verified) == {**result, "verified": True, "checkedCopy": "local"})
            check_trial_cleanup(directory, trial_port, db_port)
            restore = pgbin / "pg_restore.exe"
            restore.rename(restore.with_suffix(".hidden"))
            try:
                shutil.copy2(pgbin / "psql.exe", restore)
                failed, trial_port = observe_trial(lambda: backup("verify", owner), directory)
                check("restore tool failure exposes only a bounded code and stage",
                      checked_trial_result(failed) == {"ok": False, "code": "failed",
                                                       "trial_restore_stage": "restore-archive",
                                                       "trial_restore_exception": "CalledProcessError"})
                check_trial_cleanup(directory, trial_port, db_port)
            finally:
                restore.unlink(missing_ok=True)
                restore.with_suffix(".hidden").rename(restore)
            check("source database records remain intact", run(
                [python, "-B", script, app, "restore"], env=env, protocol=True))
            import msvcrt
            with (directory / ".backup-lock").open("r+b") as lock:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                check("parallel backup refused", backup("start", owner) == {"ok": False, "code": "busy"})
                check("verification shares backup lock", backup("verify", owner) == {"ok": False, "code": "busy"})
            run([pgbin / "pg_restore.exe", "--exit-on-error", "--no-password", "-h", "127.0.0.1", "-p", db_port,
                 "-U", "tradeloom_enterprise", "-d", "backup_restore_test", archive], env=admin_env)
            check("restored accounts, groups and business rows match", run(
                [python, "-B", script, app, "restore"], env={**env, "TRADELOOM_DB_NAME": "backup_restore_test"},
                protocol=True))
            dump = pgbin / "pg_dump.exe"
            dump.rename(dump.with_suffix(".hidden"))
            check("tool failure exposes only safe error code", backup("start", owner) == {"ok": False, "code": "failed"})
            check("failed backup preserves published file and leaves no temporary archive",
                  backup("status", owner) == result and not list(directory.glob(".pending-*")))
            junction = root / "backups"
            retained = root / "backups-retained"
            junction.rename(retained)
            env["TL_BACKUP_FIXTURE_LINK"] = str(junction)
            env["TL_BACKUP_FIXTURE_PACKAGES"] = str(retained)
            run([POWERSHELL, "-NoProfile", "-Command",
                 "New-Item -ItemType Junction -Path $env:TL_BACKUP_FIXTURE_LINK -Target $env:TL_BACKUP_FIXTURE_PACKAGES | Out-Null"], env=env)
            check("redirected backup location refused", backup("start", owner) == {"ok": False, "code": "failed"})
            junction.rmdir()
            retained.rename(junction)
            with opener.open(health, timeout=2) as response:
                health_data = json.load(response)
                check("same Windows web process and PostgreSQL still healthy",
                      response.status == 200 and server.poll() is None and health_data.get("database_ok") is True)
        finally:
            if server is not None:
                server.terminate()
                server.wait(timeout=15)
            run([pgbin / "pg_ctl.exe", "-D", pgdata, "-m", "fast", "-w", "-t", "15", "stop"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-source", type=Path, required=True)
    parser.add_argument("--fixture-parent", type=Path)
    options = parser.parse_args()
    main(options.runtime_source.resolve(), options.fixture_parent)
