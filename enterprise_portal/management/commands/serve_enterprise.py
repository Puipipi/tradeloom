"""Serve the enterprise application on the Windows install's loopback port."""
import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.wsgi import get_wsgi_application
from waitress import serve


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
        if os.environ.get("TRADELOOM_ENTERPRISE_HTTPS") == "1":
            serve(
                get_wsgi_application(),
                listen=listen,
                trusted_proxy="127.0.0.1",
                trusted_proxy_headers={"x-forwarded-proto"},
                clear_untrusted_proxy_headers=True,
            )
        else:
            # Django does not trust forwarded headers in HTTP mode. Keep them
            # visible so the local-console gate can reject proxied requests.
            serve(get_wsgi_application(), listen=listen, clear_untrusted_proxy_headers=False)
