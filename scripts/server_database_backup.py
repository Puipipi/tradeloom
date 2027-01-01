"""Online backup for the native server workbench."""
from contextlib import contextmanager
import _winapi
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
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


ARCHIVE = re.compile(r"tradeloom-(\d{8}T\d{12}Z)-([0-9a-f]{32})\.dump")
PENDING = re.compile(r"\.pending-[0-9a-f]{32}")
ARCHIVE_TIMEOUT = 120
TOOL_TIMEOUT = 5
# Use the identical snapshot for the sample and pg_dump. No order fields leave PostgreSQL.
ORDER_SAMPLE = """SELECT encode(sha256(convert_to(json_build_array(id, number)::text, 'UTF8')), 'hex')
                  FROM public.enterprise_portal_tradeorder ORDER BY id LIMIT 1"""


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
    if "tradeloom_windows_owner_v1" in session:
        from enterprise_portal.local_owner import verified_backup
        return verified_backup(session, user)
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


def archive_info(path):
    match = ARCHIVE.fullmatch(path.name)
    if not match:
        return None
    info = plain_path(path, stat.S_ISREG)
    created = datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    if info.st_size > 0:
        return {"name": path.name, "jobId": match[2], "bytes": info.st_size, "createdAt": created.isoformat()}


def latest_archive(directory):
    if directory is None:
        return None
    for path in sorted(directory.iterdir(), reverse=True):
        try:
            archive = archive_info(path)
        except (OSError, ValueError):
            continue
        if archive:
            return archive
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


def create_archive(directory, config, secrets, recheck):
    from django.db import connections, transaction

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
            sample = None
            with transaction.atomic(), database.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.execute("SELECT pg_export_snapshot(), to_regclass('public.enterprise_portal_tradeorder')")
                snapshot, order_table = cursor.fetchone()
                if order_table:
                    cursor.execute(ORDER_SAMPLE)
                    row = cursor.fetchone()
                    sample = row[0] if row else None
                tool(dump, [
                    "--no-password", "--host=127.0.0.1", f"--port={int(config['postgres_port'])}",
                    f"--username={secrets['database_user']}", f"--dbname={name}", f"--snapshot={snapshot}",
                    "--format=custom", "--lock-wait-timeout=10s", f"--file={temporary}",
                ], {**env, "PGPASSWORD": secrets["database_password"], "PGCONNECT_TIMEOUT": "5"}, ARCHIVE_TIMEOUT)
            tool(restore, ["--list", temporary], env, TOOL_TIMEOUT)
            if plain_path(temporary, stat.S_ISREG).st_size == 0:
                raise OSError("Empty archive")
            signature = signature_path(target)
            digest = archive_digest(temporary, target.name, secrets)
            if not recheck():
                return {"ok": False, "code": "denied"}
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
                save_evidence(target, digest, secrets, {"created": True, "sample": sample})
                temporary.rename(target)
            except BaseException:
                signature.unlink(missing_ok=True)
                target.with_suffix(".evidence").unlink(missing_ok=True)
                raise
        finally:
            temporary.unlink(missing_ok=True)
        return {"ok": True, "directory": str(directory),
                "latest": describe(directory, archive_info(target), secrets)}


def evidence_mac(archive, signature, secrets, body):
    message = b"tradeloom-backup-evidence-v1\0" + archive.name.encode("ascii") + b"\0" + signature + body
    return hmac.digest(secrets["django_secret_key"].encode(), message, "sha256")


def load_evidence(archive, signature, secrets):
    path = archive.with_suffix(".evidence")
    try:
        info = plain_path(path, stat.S_ISREG)
    except FileNotFoundError:
        return {}  # Original signed pairs predate the optional evidence record.
    if info.st_nlink != 1 or info.st_size > 1024:
        raise ValueError("Invalid backup evidence")
    with path.open("rb") as stream:
        record = stream.read(1025)
    mac, body = record[:32], record[32:]
    if len(record) > 1024 or not hmac.compare_digest(mac, evidence_mac(archive, signature, secrets, body)):
        raise ValueError("Backup evidence differs")
    return json.loads(body)


def save_evidence(archive, signature, secrets, evidence):
    body = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("ascii")
    temporary = archive.parent / f".pending-{uuid4().hex}"
    stream = temporary.open("xb")
    try:
        with stream:
            stream.write(evidence_mac(archive, signature, secrets, body) + body)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(archive.with_suffix(".evidence"))
    finally:
        temporary.unlink(missing_ok=True)


def describe(directory, archive, secrets):
    source = directory / archive["name"]
    signature = read_signature(source)
    if signature is None:
        return {**archive, "verifiable": False}
    try:
        evidence = load_evidence(source, signature, secrets)
    except (OSError, ValueError):
        return {**archive, "verifiable": False, "invalidEvidence": True}
    return {**archive, "verifiable": True, "creationRecorded": bool(evidence.get("created")),
            "hasSample": bool(evidence.get("sample")),
            "offlineCheckedAt": evidence.get("offlineCheckedAt"),
            "localAt": evidence.get("localAt"), "offlineAt": evidence.get("offlineAt")}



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


class TrialRestoreFailure(Exception):
    """Safe restore diagnostics limited to a stage and exception type."""
    def __init__(self, stage, error_type, path_diagnostics=None):
        self.stage = stage
        self.error_type = error_type
        self.path_diagnostics = path_diagnostics or {}


@contextmanager
def private_initdb_share_stage(anchor, share):
    helper = Path(__file__).with_name("PrivatePostgresShareStage.ps1")
    plain_path(helper, stat.S_ISREG)
    powershell = Path(os.environ["SYSTEMROOT"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    plain_path(powershell, stat.S_ISREG)
    env = tools_environment()
    base = [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
            "-File", str(helper)]
    created = subprocess.run(
        [*base, "-Operation", "Create", "-AnchorPath", str(anchor), "-SharePath", str(share)],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=30, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if created.returncode:
        raise OSError("Private PostgreSQL share staging failed")
    direct = False
    try:
        result = json.loads(created.stdout.decode("ascii"))
        stage = result["path"]
        staged_share = result["share"]
        if set(result) != {"ok", "path", "share"} or result["ok"] is not True:
            raise OSError("Private PostgreSQL share staging identity failed")
        if stage is None:
            if (not re.fullmatch(r"[A-Za-z]:\\[\x20-\x7e]+", staged_share)
                    or not os.path.samefile(staged_share, share)):
                raise OSError("Direct PostgreSQL share identity failed")
            direct = True
        elif (not re.fullmatch(r"[A-Za-z]:\\[\x20-\x7e]+", stage)
                or not re.fullmatch(r"tradeloom-initdb-[0-9a-f]{32}", Path(stage).name)
                or staged_share != str(Path(stage) / "share") or not Path(stage).name.startswith("tradeloom-initdb-")):
            raise OSError("Private PostgreSQL share staging identity failed")
        if not direct:
            plain_path(Path(stage), stat.S_ISDIR)
            plain_path(Path(staged_share), stat.S_ISDIR)
    except Exception as error:
        raise OSError("Private PostgreSQL share staging returned invalid metadata") from error
    if direct:
        yield Path(staged_share)
        return
    try:
        yield Path(staged_share)
    finally:
        removed = subprocess.run(
            [*base, "-Operation", "Remove", "-StagePath", stage],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if removed.returncode or Path(stage).exists():
            raise TrialCleanupError("Private PostgreSQL share staging cleanup could not be confirmed")


def trial_restore(scratch, config, company_id, archive_name, sample=None):
    binary = Path(config["runtime_root"]) / "postgresql" / "bin"
    initdb, ctl, postgres, psql, restore, controldata = (
        binary / (name + ".exe") for name in ("initdb", "pg_ctl", "postgres", "psql", "pg_restore", "pg_controldata")
    )
    for executable in (initdb, ctl, postgres, psql, restore, controldata):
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
    phase = "initdb"
    path_diagnostics = {"data_directory_decoder": "not_run", "data_directory_relative": False,
                       "utf8_samefile": False, "windows_acp_samefile": False}
    try:
        with private_initdb_share_stage(scratch, binary.parent / "share") as staged_share:
            try:
                job.run(initdb, ["-D", "cluster", "-U", "trial_restore", "--auth=scram-sha-256",
                                 "--pwfile=trial-password", "--no-locale", "--encoding=UTF8", "-L", staged_share],
                        scratch, env, 25)
            finally:
                password_file.unlink(missing_ok=True)
        phase = "postgres-start"
        job.run(ctl, ["-D", "cluster", "-l", "postgres.log",
                      "-o", f"-h 127.0.0.1 -p {port}", "-w", "-t", "15", "start"], scratch, env, 20)
        started = True
        client = ["--host=127.0.0.1", f"--port={port}", "--username=trial_restore", "--no-password"]
        client_env = {**env, "PGPASSWORD": password, "PGCONNECT_TIMEOUT": "3", "PGCLIENTENCODING": "UTF8"}

        def query_bytes(database, sql):
            output = tool(psql, [*client, f"--dbname={database}", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", sql],
                          client_env, TOOL_TIMEOUT, capture=True).stdout
            return output.rstrip(b"\r\n")

        def query(database, sql):
            return query_bytes(database, sql).decode("utf-8")

        # Check the authenticated server before issuing any writes over the connection.
        phase = "data-directory-identity"
        reported = query_bytes("postgres", "SHOW data_directory")
        acp = ctypes.windll.kernel32.GetACP()
        decoded = []
        other_existing_path = False
        path_matched = False
        for decoder, encoding in (("utf-8", "utf-8"), ("windows-acp", f"cp{acp}")):
            try:
                value = reported.decode(encoding)
            except UnicodeDecodeError:
                continue
            candidate = Path(value)
            relative = not candidate.is_absolute()
            if relative:
                candidate = scratch / candidate
            try:
                os.stat(candidate)
            except FileNotFoundError:
                decoded.append((decoder, relative, False))
                continue
            matches = os.path.samefile(candidate, scratch / "cluster")
            decoded.append((decoder, relative, matches))
            if matches:
                path_diagnostics = {
                    "data_directory_decoder": decoder,
                    "data_directory_relative": relative,
                    "utf8_samefile": any(item[0] == "utf-8" and item[2] for item in decoded),
                    "windows_acp_samefile": any(item[0] == "windows-acp" and item[2] for item in decoded),
                }
                path_matched = True
                break
            other_existing_path = True
        if not path_matched and other_existing_path:
            raise ValueError("Reported trial data directory resolved to a different path")
        # If PostgreSQL displayed an unresolvable path encoding, prove the same
        # private cluster by matching the exact local postmaster.pid bytes remotely.
        pid_path = scratch / "cluster" / "postmaster.pid"
        pid_info = plain_path(pid_path, stat.S_ISREG)
        if pid_info.st_nlink != 1 or pid_info.st_size > 4096:
            raise OSError("Unexpected trial postmaster identity file")
        pid_bytes = pid_path.read_bytes()
        pid_lines = pid_bytes.splitlines()
        if (len(pid_lines) < 4 or not pid_lines[0].isdigit()
                or pid_lines[3] != str(port).encode("ascii")):
            raise ValueError("Trial postmaster identity file does not match the selected port")
        local_pid_digest = hashlib.sha256(pid_bytes).hexdigest()
        remote_pid_digest = query(
            "postgres", "SELECT encode(sha256(pg_read_binary_file('postmaster.pid')), 'hex')"
        )
        if (not re.fullmatch(r"[0-9a-f]{64}", remote_pid_digest)
                or not hmac.compare_digest(local_pid_digest, remote_pid_digest)
                or pid_path.read_bytes() != pid_bytes):
            raise ValueError("Trial postmaster identity file did not match the authenticated server")
        if not path_matched:
            path_diagnostics = {
                "data_directory_decoder": "pid-and-control-identity",
                "data_directory_relative": any(item[1] for item in decoded),
                "utf8_samefile": any(item[0] == "utf-8" and item[2] for item in decoded),
                "windows_acp_samefile": any(item[0] == "windows-acp" and item[2] for item in decoded),
            }
        phase = "postgres-system-identity"
        control_env = {**env, "LC_ALL": "C"}
        control = tool(controldata, ["-D", str(scratch / "cluster")], control_env,
                       TOOL_TIMEOUT, capture=True).stdout
        expected_id = re.search(rb"Database system identifier:\s*([0-9]+)", control)
        if not expected_id or query("postgres", "SELECT system_identifier FROM pg_control_system()") != expected_id.group(1).decode("ascii"):
            raise OSError("Unexpected trial database system identity")
        phase = "create-trial-database"
        query("postgres", "CREATE DATABASE tradeloom_trial TEMPLATE template0")
        if query("tradeloom_trial", "SELECT to_regclass('public.django_migrations') IS NULL") != "t":
            raise ValueError("Trial database is not empty")
        phase = "restore-archive"
        tool(restore, [*client, "--dbname=tradeloom_trial", "--single-transaction", "--exit-on-error",
                       "--no-owner", "--no-privileges", scratch / archive_name], client_env, 120)
        phase = "restored-company-identity"
        if query("tradeloom_trial", "SELECT company_id FROM public.enterprise_portal_companyidentity WHERE id=1") != company_id:
            raise ValueError("Restored company differs")
        phase = "restored-table-checks"
        for table in ("auth_user", "auth_group", "django_migrations", "enterprise_portal_enterpriseentry", "workbench_task"):
            query("tradeloom_trial", f"SELECT EXISTS (SELECT 1 FROM public.{table})")
        if sample:
            phase = "restored-order-sample"
            if not hmac.compare_digest(query("tradeloom_trial", ORDER_SAMPLE), sample):
                raise ValueError("Restored order differs")
    except TrialCleanupError:
        raise
    except Exception as error:
        allowed_stages = {"initdb", "postgres-start", "data-directory-identity", "postgres-system-identity", "create-trial-database",
                          "restore-archive", "restored-company-identity", "restored-table-checks", "restored-order-sample"}
        allowed_types = {"OSError", "UnicodeDecodeError", "ValueError", "TimeoutError", "RuntimeError",
                         "FileNotFoundError", "PermissionError", "CalledProcessError"}
        stage = phase if phase in allowed_stages else "other"
        error_type = type(error).__name__
        raise TrialRestoreFailure(stage, error_type if error_type in allowed_types else "other", path_diagnostics) from error
    finally:
        try:
            if started:
                job.run(ctl, ["-D", "cluster", "-m", "fast", "-w", "-t", "12", "stop"], scratch, env, 15)
        finally:
            try:
                job.close()
            except OSError as error:
                raise TrialCleanupError("Trial shutdown could not be confirmed") from error
    return path_diagnostics


def file_identity(path):
    plain_path(path.parent, stat.S_ISDIR)
    info = plain_path(path, stat.S_ISREG)
    if info.st_nlink != 1:
        raise OSError("Unexpected archive link")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def verify_latest(directory, config, secrets, recheck, job_id=None, copy="local"):
    from django.db import connections
    from enterprise_portal.models import CompanyIdentity

    with backup_lock(directory) as acquired:
        if not acquired:
            return {"ok": False, "code": "busy"}
        archive = latest_archive(directory)
        if not archive:
            return {"ok": False, "code": "unverified"}
        if job_id is not None and job_id != archive["jobId"]:
            return {"ok": False, "code": "changed"}
        original = source = directory / archive["name"]
        signature = read_signature(original)
        if signature is None:
            return {"ok": False, "code": "unverified"}
        try:
            evidence = load_evidence(original, signature, secrets)
        except (OSError, ValueError):
            return {"ok": False, "code": "unverified"}
        if copy == "offline":
            # Never open a supplied path, write to the returned copy or fetch remote data.
            source = directory / "offline" / archive["name"]
            try:
                plain_path(source.parent, stat.S_ISDIR)
                info = plain_path(source, stat.S_ISREG)
                plain_path(signature_path(source), stat.S_ISREG)
            except FileNotFoundError:
                return {"ok": False, "code": "missing-copy"}
            if (info.st_nlink != 1 or info.st_size != archive["bytes"]
                    or not hmac.compare_digest(read_signature(source) or b"", signature)):
                return {"ok": False, "code": "bad-copy"}
        inspected = file_identity(source)
        company_id = str(CompanyIdentity.objects.values_list("company_id", flat=True).get(pk=1))
        connections.close_all()
        scratch = Path(tempfile.mkdtemp(prefix=".restore-", dir=directory))
        cleanup_confirmed = True
        failure = None
        try:
            with (scratch / archive["name"]).open("xb") as destination:
                digest = archive_digest(source, archive["name"], secrets, copy_to=destination)
            if not hmac.compare_digest(digest, signature):
                return {"ok": False, "code": "bad-copy" if copy == "offline" else "unverified"}
            checked_at = int(time.time())
            if not recheck():
                return {"ok": False, "code": "denied"}
            restore_diagnostics = trial_restore(scratch, config, company_id, archive["name"], evidence.get("sample"))
        except TrialRestoreFailure as error:
            failure = {"ok": False, "code": "failed", "trial_restore_stage": error.stage,
                       "trial_restore_exception": error.error_type, **error.path_diagnostics}
        except TrialCleanupError:
            cleanup_confirmed = False
            raise
        finally:
            if cleanup_confirmed:
                shutil.rmtree(scratch)
        if not recheck():
            return {"ok": False, "code": "denied"}
        # A user may have replaced the copy while PostgreSQL was running the trial.
        if (file_identity(source) != inspected or not hmac.compare_digest(read_signature(original) or b"", signature)
                or (copy == "offline" and not hmac.compare_digest(read_signature(source) or b"", signature))):
            return {"ok": False, "code": "changed"}
        if copy == "offline":
            evidence["offlineCheckedAt"] = checked_at
            if failure:
                # Record integrity separately. Never advance the last successful restore on failure.
                save_evidence(original, signature, secrets, evidence)
                return {**failure, "code": "copy-only", "jobId": archive["jobId"], "checkedAt": checked_at}
        if failure:
            return failure
        evidence[copy + "At"] = int(time.time())
        save_evidence(original, signature, secrets, evidence)
        return {"ok": True, "directory": str(directory), "latest": describe(directory, archive, secrets),
                "verified": True, "checkedCopy": copy, **restore_diagnostics}


def handle(root, config, secrets, action, source=None):
    try:
        line = (sys.stdin if source is None else source).readline(1025)
        payload = json.loads(line)
        if (len(line) > 1024 or not isinstance(payload, dict)
                or action not in ("backup-start", "backup-verify", "backup-status")):
            return {"ok": False, "code": "denied"}
        if set(payload) != {"sessionKey"} and not (
                action == "backup-verify" and set(payload) == {"sessionKey", "jobId", "copy"}
                and isinstance(payload["jobId"], str) and re.fullmatch("[a-f0-9]{32}", payload["jobId"])
                and payload["copy"] in ("local", "offline")):
            return {"ok": False, "code": "denied"}

        def recheck():
            return authorized(payload["sessionKey"])

        if not recheck():
            return {"ok": False, "code": "denied"}
        directory = backup_directory(root, create=action == "backup-start")
        if action == "backup-start":
            return create_archive(directory, config, secrets, recheck)
        if action == "backup-verify":
            if directory is None:
                return {"ok": False, "code": "unverified"}
            return verify_latest(directory, config, secrets, recheck, payload.get("jobId"), payload.get("copy", "local"))
        latest = latest_archive(directory)
        if latest:
            latest = describe(directory, latest, secrets)
        return {"ok": True, "directory": str(root / "backups" / "database"), "latest": latest}
    except (json.JSONDecodeError, RecursionError):
        return {"ok": False, "code": "denied"}
    except TrialCleanupError:
        return {"ok": False, "code": "cleanup"}
    except Exception:
        return {"ok": False, "code": "failed"}
