from __future__ import annotations

import os

from django.core.wsgi import get_wsgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

# Enterprise uses a separate authenticated host. Run the sweep only for the desktop.
if os.environ["DJANGO_SETTINGS_MODULE"] == "config.settings":
    from workbench.customers.reminders import start_desktop_reminders
    start_desktop_reminders()
