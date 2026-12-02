"""Run the commercial workflow against a disposable SQLite database and loopback Django."""
import os
from pathlib import Path
import sys
import tempfile
import secrets
import socket
import subprocess
from contextlib import contextmanager


@contextmanager
def disposable_database():
    binary = os.environ.get("TRADELOOM_TEST_PG_BIN")
    if not binary:
        yield {"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}
        return
    with tempfile.TemporaryDirectory(prefix="commercial-pg-") as directory:
        root = Path(directory)
        data = root / "db"
        password = secrets.token_hex(32)
        pwfile = root / "pw"
        pwfile.write_text(password, encoding="ascii")
        def pg(tool, *args):
            subprocess.run([str(Path(binary) / (tool + ".exe")), *map(str,args)], check=True,
                           stdout=subprocess.DEVNULL, timeout=60)
        pg("initdb","-D",data,"-U","commercial_test","--pwfile",pwfile,"--auth=scram-sha-256",
           "--encoding=UTF8","--locale=C")
        pwfile.unlink()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",0))
            port = listener.getsockname()[1]
        pg("pg_ctl","-D",data,"-l",root/"server.log","-o",f"-h 127.0.0.1 -p {port}","-w","start")
        try:
            yield {"ENGINE":"django.db.backends.postgresql","HOST":"127.0.0.1","PORT":port,
                   "NAME":"postgres","USER":"commercial_test","PASSWORD":password}
        finally:
            pg("pg_ctl","-D",data,"-m","fast","-w","stop")


def main(database):
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    from django.conf import settings
    settings.DATABASES = {"default":database}
    settings.TEST_RUNNER = "django.test.runner.DiscoverRunner"
    import django
    django.setup()
    from django.core.management import call_command
    call_command("makemigrations",check=True,dry_run=True)
    call_command("test", "workbench.tests.test_commercial_integration",
                 "workbench.tests.test_market_assistant","workbench.tests.test_quotation_domain",
                 "workbench.tests.test_ordinary_prospecting","workbench.tests.test_prospect_discovery.PublicPipelineTests",
                 "workbench.tests.test_prospect_discovery.ModelBoundaryTests",
                 *(["workbench.tests.test_prospect_discovery.ConcurrentProspectingTests"]
                   if database["ENGINE"].endswith("postgresql") else []), verbosity=1)


if __name__ == "__main__":
    with disposable_database() as database:
        main(database)
