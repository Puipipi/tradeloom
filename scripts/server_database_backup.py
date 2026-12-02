"""Online backup for the native server workbench."""
from contextlib import contextmanager
import _winapi
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hmac
import json
import msvcrt
import os
from pathlib import Path
import re
import secrets as random_secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from uuid import uuid4


ARCHIVE = re.compile(r"tradeloom-(\d{8}T\d{12}Z)-[0-9a-f]{32}\.dump")
PENDING = re.compile(r"\.pending-[0-9a-f]{32}")
ARCHIVE_TIMEOUT = 120
TOOL_TIMEOUT = 5


def authorized(session_key):
    from django.contrib.auth import get_user
    from django.contrib.sessions.backends.db import SessionStore
    from enterprise_portal.email_binding import normalize_address
    from enterprise_portal.email_login import is_verified_enterprise_session
    from enterprise_portal.models import EmailBindingChallenge
    from enterprise_portal.policy import can_view_business_workflows

    if not isinstance(session_key, str) or not re.fullmatch(r"[a-z0-9]{32}", session_key):
        return False
    session = SessionStore(session_key=session_key)
    user = get_user(SimpleNamespace(session=session))
    request = SimpleNamespace(session=session, user=user)
    if not (user.is_superuser and can_view_business_workflows(user)
            and user.has_usable_password() and is_verified_enterprise_session(request)):
        return False
    try:
        address = normalize_address(user.email)
    except ValueError:
        return False
    return EmailBindingChallenge.objects.filter(user=user, verified_email=address).exists()


def plain_path(path, kind):
    info = path.lstat()
    if (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not kind(info.st_mode)):
        raise OSError("Unexpected file type")
    return info


def backup_directory(root, create):
    for ancestor in (*reversed(root.parents), root):
        plain_path(ancestor, stat.S_ISDIR)
    directory = root
    for component in ("backups", "database"):
        directory /= component
        if create:
            directory.mkdir(exist_ok=True)
        try:
            plain_path(directory, stat.S_ISDIR)
        except FileNotFoundError:
            if create:
                raise
            return None
    return directory


def latest_archive(directory):
    if directory is None:
        return None
    for path in sorted(directory.iterdir(), reverse=True):
        match = ARCHIVE.fullmatch(path.name)
        if not match:
            continue
        try:
            info = plain_path(path, stat.S_ISREG)
            created = datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
        except (OSError, ValueError):
            continue
        if info.st_size > 0:
            return {"name": path.name, "bytes": info.st_size, "createdAt": created.isoformat()}
    return None


def tools_environment():
    # Ignore libpq overrides inherited from the desktop or service helper.
    return {key: value for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}


def tool(executable, arguments, env, timeout, capture=False):
    return subprocess.run(
        [str(executable), *map(str, arguments)], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=timeout, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


@contextmanager
def backup_lock(directory):
    lock_path = directory / ".backup-lock"
    try:
        lock_path.touch(exist_ok=False)
    except FileExistsError:
        pass
    if plain_path(lock_path, stat.S_ISREG).st_nlink != 1:
        raise OSError("Unsupported backup lock")
    with lock_path.open("r+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
        else:
            yield True


def create_archive(directory, config, secrets):
    from django.db import connections

    with backup_lock(directory) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy"}
        for stale in directory.iterdir():
            if PENDING.fullmatch(stale.name):
                plain_path(stale, stat.S_ISREG)
                stale.unlink()
        database = connections["default"]
        with database.cursor() as cursor:
            cursor.execute("SELECT current_setting('server_version_num')::integer, current_database()")
            version, name = cursor.fetchone()
        connections.close_all()
        if name != secrets["database_name"] or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
            raise ValueError("Unexpected database")
        binary = Path(config["runtime_root"]) / "postgresql" / "bin"
        dump, restore = binary / "pg_dump.exe", binary / "pg_restore.exe"
        env = tools_environment()
        for executable in (dump, restore):
            plain_path(executable, stat.S_ISREG)
            output = tool(executable, ["--version"], env, TOOL_TIMEOUT, capture=True).stdout
            build = re.search(rb"\(PostgreSQL\) (\d+)\.(\d+)\b", output)
            if not build or int(build[1]) * 10000 + int(build[2]) != version:
                raise ValueError("Database tool version mismatch")
        marker = uuid4().hex
        target = directory / f"tradeloom-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{marker}.dump"
        temporary = directory / f".pending-{marker}"
        try:
            with temporary.open("xb"):
                pass
            tool(dump, [
                "--no-password", "--host=127.0.0.1", f"--port={int(config['postgres_port'])}",
                f"--username={secrets['database_user']}", f"--dbname={name}",
                "--format=custom", "--lock-wait-timeout=10s", f"--file={temporary}",
            ], {**env, "PGPASSWORD": secrets["database_password"], "PGCONNECT_TIMEOUT": "5"}, ARCHIVE_TIMEOUT)
            tool(restore, ["--list", temporary], env, TOOL_TIMEOUT)
            if plain_path(temporary, stat.S_ISREG).st_size == 0:
                raise OSError("Empty archive")
            signature = signature_path(target)
            digest = archive_digest(temporary, target.name, secrets)
            with signature.open("xb") as record:
                try:
                    record.write(digest)
                    record.flush()
                    os.fsync(record.fileno())
                except BaseException:
                    record.close()
                    signature.unlink(missing_ok=True)
                    raise
            try:
                temporary.rename(target)
            except BaseException:
                signature.unlink(missing_ok=True)
                raise
        finally:
            temporary.unlink(missing_ok=True)
        return {"ok": True}



def signature_path(archive):
    return archive.with_suffix(".hmac")


def read_signature(archive):
    record = signature_path(archive)
    try:
        info = plain_path(record, stat.S_ISREG)
        if info.st_nlink != 1 or info.st_size != 32:
            return None
        with record.open("rb") as stream:
            signature = stream.read(33)
        return signature if len(signature) == 32 else None
    except OSError:
        return None


def archive_digest(archive, published_name, secrets, copy_to=None):
    if plain_path(archive, stat.S_ISREG).st_nlink != 1:
        raise OSError("Unsupported backup archive")
    digest = hmac.new(secrets["django_secret_key"].encode(), digestmod="sha256")
    digest.update(b"tradeloom-backup-v1\0" + published_name.encode("ascii") + b"\0")
    deadline = time.monotonic() + 25
    with archive.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            if time.monotonic() > deadline:
                raise TimeoutError("Archive verification timed out")
            digest.update(block)
            if copy_to is not None:
                copy_to.write(block)
    return digest.digest()


class JobAccounting(ctypes.Structure):
    _fields_ = [
        ("times", ctypes.c_int64 * 4),
        ("faults", wintypes.DWORD),
        ("total", wintypes.DWORD),
        ("active", wintypes.DWORD),
        ("terminated", wintypes.DWORD),
    ]


class JobLimits(ctypes.Structure):
    class Basic(ctypes.Structure):
        _fields_ = [
            ("times", ctypes.c_int64 * 2),
            ("flags", wintypes.DWORD),
            ("working_set", ctypes.c_size_t * 2),
            ("processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    _fields_ = [
        ("basic", Basic),
        ("io", ctypes.c_uint64 * 6),
        ("memory", ctypes.c_size_t * 4),
    ]


class TrialJob:
    """Own the pg_ctl descendants even if this helper is killed."""
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.create = self.api("CreateJobObjectW", [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE)
        self.set = self.api("SetInformationJobObject", [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD])
        self.query = self.api("QueryInformationJobObject", [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID])
        self.assign = self.api("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE])
        self.terminate = self.api("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT])
        self.resume = self.api("ResumeThread", [wintypes.HANDLE], wintypes.DWORD)
        self.handle = self.create(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = JobLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.set(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            _winapi.CloseHandle(self.handle)
            raise error

    def api(self, name, arguments, result=wintypes.BOOL):
        function = getattr(self.kernel, name)
        function.argtypes = arguments
        function.restype = result
        return function

    def run(self, executable, arguments, cwd, env, timeout):
        command = subprocess.list2cmdline([str(executable), *arguments])
        with open(os.devnull, "r+b") as null:
            handle = msvcrt.get_osfhandle(null.fileno())
            os.set_handle_inheritable(handle, True)
            startup = subprocess.STARTUPINFO(
                dwFlags=subprocess.STARTF_USESTDHANDLES,
                hStdInput=handle, hStdOutput=handle, hStdError=handle,
                lpAttributeList={"handle_list": [handle]},
            )
            process, thread, _, _ = _winapi.CreateProcess(
                str(executable), command, None, None, True,
                subprocess.CREATE_NO_WINDOW | 4,  # CREATE_SUSPENDED
                env, str(cwd), startup,
            )
        try:
            if not self.assign(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
            if self.resume(thread) != 1:
                raise ctypes.WinError(ctypes.get_last_error())
            if (_winapi.WaitForSingleObject(process, timeout * 1000) != 0
                    or _winapi.GetExitCodeProcess(process)):
                raise OSError("Trial PostgreSQL command failed")
        except BaseException:
            try:
                _winapi.TerminateProcess(process, 1)
            except OSError:
                pass  # The process may already have exited.
            raise
        finally:
            _winapi.CloseHandle(thread)
            _winapi.CloseHandle(process)

    def close(self):
        try:
            if not self.terminate(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            deadline = time.monotonic() + 8
            info = JobAccounting()
            while time.monotonic() < deadline:
                if not self.query(self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not info.active:
                    return
                time.sleep(0.1)
            raise TimeoutError("Trial PostgreSQL processes still active")
        finally:
            _winapi.CloseHandle(self.handle)


class TrialCleanupError(OSError):
    pass


def trial_restore(scratch, config, company_id, archive_name):
    binary = Path(config["runtime_root"]) / "postgresql" / "bin"
    initdb, ctl, postgres, psql, restore = (
        binary / (name + ".exe") for name in ("initdb", "pg_ctl", "postgres", "psql", "pg_restore")
    )
    for executable in (initdb, ctl, postgres, psql, restore):
        plain_path(executable, stat.S_ISREG)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    if port == int(config["postgres_port"]):
        raise OSError("Source PostgreSQL port selected")
    env = tools_environment()
    env["COMSPEC"] = str(Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe")
    password = random_secrets.token_hex(32)
    password_file = scratch / "trial-password"
    password_file.write_text(password + "\n", encoding="ascii")
    job = TrialJob()
    started = False
    try:
        try:
            job.run(initdb, ["-D", "cluster", "-U", "trial_restore", "--auth=scram-sha-256",
                             "--pwfile=trial-password", "--no-locale", "--encoding=UTF8"],
                    scratch, env, 25)
        finally:
            password_file.unlink(missing_ok=True)
        job.run(ctl, ["-D", "cluster", "-l", "postgres.log",
                      "-o", f"-h 127.0.0.1 -p {port}", "-w", "-t", "15", "start"], scratch, env, 20)
        started = True
        client = ["--host=127.0.0.1", f"--port={port}", "--username=trial_restore", "--no-password"]
        client_env = {**env, "PGPASSWORD": password, "PGCONNECT_TIMEOUT": "3", "PGCLIENTENCODING": "UTF8"}

        def query(database, sql):
            output = tool(psql, [*client, f"--dbname={database}", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", sql],
                          client_env, TOOL_TIMEOUT, capture=True).stdout
            return output.rstrip(b"\r\n").decode("utf-8")

        # Check the authenticated server before issuing any writes over the connection.
        if not os.path.samefile(query("postgres", "SHOW data_directory"), scratch / "cluster"):
            raise OSError("Unexpected trial database server")
        query("postgres", "CREATE DATABASE tradeloom_trial TEMPLATE template0")
        if query("tradeloom_trial", "SELECT to_regclass('public.django_migrations') IS NULL") != "t":
            raise ValueError("Trial database is not empty")
        tool(restore, [*client, "--dbname=tradeloom_trial", "--single-transaction", "--exit-on-error",
                       "--no-owner", "--no-privileges", scratch / archive_name], client_env, 120)
        if query("tradeloom_trial", "SELECT company_id FROM public.enterprise_portal_companyidentity WHERE id=1") != company_id:
            raise ValueError("Restored company differs")
        for table in ("auth_user", "auth_group", "django_migrations", "enterprise_portal_enterpriseentry", "workbench_task"):
            query("tradeloom_trial", f"SELECT EXISTS (SELECT 1 FROM public.{table})")
    finally:
        try:
            if started:
                job.run(ctl, ["-D", "cluster", "-m", "fast", "-w", "-t", "12", "stop"], scratch, env, 15)
        finally:
            try:
                job.close()
            except OSError as error:
                raise TrialCleanupError("Trial shutdown could not be confirmed") from error


def verify_latest(directory, config, secrets):
    from django.db import connections
    from enterprise_portal.models import CompanyIdentity

    with backup_lock(directory) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy"}
        archive = latest_archive(directory)
        if not archive:
            return {"ok": False, "code": "unverified"}
        source = directory / archive["name"]
        signature = read_signature(source)
        if signature is None:
            return {"ok": False, "code": "unverified"}
        company_id = str(CompanyIdentity.objects.values_list("company_id", flat=True).get(pk=1))
        connections.close_all()
        scratch = Path(tempfile.mkdtemp(prefix=".restore-", dir=directory))
        cleanup_confirmed = True
        try:
            with (scratch / archive["name"]).open("xb") as destination:
                digest = archive_digest(source, archive["name"], secrets, copy_to=destination)
            if not hmac.compare_digest(digest, signature):
                return {"ok": False, "code": "unverified"}
            trial_restore(scratch, config, company_id, archive["name"])
        except TrialCleanupError:
            cleanup_confirmed = False
            raise
        finally:
            if cleanup_confirmed:
                shutil.rmtree(scratch)
        return {"ok": True, "directory": str(directory), "latest": {**archive, "verifiable": True}, "verified": True}


def handle(root, config, secrets, action, source=None):
    try:
        line = (sys.stdin if source is None else source).readline(1025)
        payload = json.loads(line)
        if (len(line) > 1024 or not isinstance(payload, dict) or set(payload) != {"sessionKey"}
                or not authorized(payload["sessionKey"])):
            return {"ok": False, "code": "denied"}
        directory = backup_directory(root, create=action == "backup-start")
        if action == "backup-start":
            result = create_archive(directory, config, secrets)
            if not result["ok"]:
                return result
        if action == "backup-verify":
            if directory is None:
                return {"ok": False, "code": "unverified"}
            return verify_latest(directory, config, secrets)
        latest = latest_archive(directory)
        if latest:
            latest["verifiable"] = read_signature(directory / latest["name"]) is not None
        return {"ok": True, "directory": str(root / "backups" / "database"), "latest": latest}
    except (json.JSONDecodeError, RecursionError):
        return {"ok": False, "code": "denied"}
    except TrialCleanupError:
        return {"ok": False, "code": "cleanup"}
    except Exception:
        return {"ok": False, "code": "failed"}
