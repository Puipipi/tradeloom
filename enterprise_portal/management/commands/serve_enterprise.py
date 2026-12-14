"""Serve the enterprise application on the Windows install's loopback port."""
import logging
import os
import socket
import threading
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.wsgi import get_wsgi_application
from waitress import create_server as create_waitress_server

from ...owner_sitemap_monitor import MAX_CHECK_SECONDS
from ...owner_sitemap_scheduler import OwnerSitemapScheduler
from ...owner_customer_followup_scheduler import OwnerCustomerFollowupScheduler, MAX_FOLLOWUP_STOP_SECONDS


def create_server(application, *, listen, **options):
    """Bind exclusively before handing a Windows loopback socket to Waitress."""
    if os.name != "nt" or not listen.startswith("127.0.0.1:"):
        return create_waitress_server(application, listen=listen, **options)
    # Waitress normally uses SO_REUSEADDR, which permits duplicate Windows
    # listeners. A competing installation must never share our HTTP port.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", int(listen.rsplit(":", 1)[1])))
        return create_waitress_server(application, sockets=[listener], **options)
    except BaseException:
        listener.close()
        raise


def serve_enterprise(application, listen, *, https):
    """Bind Waitress before starting bounded, in-process owner schedulers."""
    logging.basicConfig()
    options = {"listen": listen}
    if https:
        options.update(
            trusted_proxy="127.0.0.1",
            trusted_proxy_headers={"x-forwarded-proto"},
            clear_untrusted_proxy_headers=True,
        )
    else:
        # In HTTP mode forwarded headers remain visible for the local-console gate.
        options["clear_untrusted_proxy_headers"] = False
    server = create_server(application, **options)
    server.print_listen("Serving on http://{}:{}")

    schedulers = []
    workers = []
    try:
        schedulers = [OwnerSitemapScheduler(), OwnerCustomerFollowupScheduler()]
        workers = [
            threading.Thread(target=scheduler.run, name=name, daemon=True)
            for scheduler, name in zip(
                schedulers,
                ("owner-sitemap-scheduler", "owner-customer-followup-scheduler"),
            )
        ]
        for worker in workers:
            worker.start()
        server.run()
    finally:
        for scheduler in schedulers:
            scheduler.stop()
        deadline = time.monotonic() + min(MAX_CHECK_SECONDS, MAX_FOLLOWUP_STOP_SECONDS)
        for worker in workers:
            if worker.ident is None:
                continue
            worker.join(timeout=max(0, deadline - time.monotonic()))
            if worker.is_alive():
                logging.error("A managed owner scheduler did not stop within its bounded check window.")
        try:
            server.close()
        except OSError:
            logging.warning("The enterprise listener could not be closed cleanly.")


class Command(BaseCommand):
    help = "Run the enterprise WSGI application with Waitress on loopback."

    def add_arguments(self, parser):
        parser.add_argument("listen")

    def handle(self, *args, listen, **options):
        host, separator, port = listen.rpartition(":")
        if not separator or host not in {"127.0.0.1", "localhost", "[::1]"} or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise CommandError("The enterprise listener must use a loopback address and a valid port.")
        if settings.SETTINGS_MODULE != "config.enterprise_settings":
            raise CommandError("The enterprise settings module is required.")
        application = get_wsgi_application()
        serve_enterprise(application, listen, https=os.environ.get("TRADELOOM_ENTERPRISE_HTTPS") == "1")
