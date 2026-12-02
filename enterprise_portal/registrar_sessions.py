"""Revocation state shared by the registrar status and email login flows."""
from uuid import uuid4

from .models import EmailSessionRevocation


def session_generation(user_id):
    return EmailSessionRevocation.objects.filter(user_id=user_id).values_list("generation", flat=True).first()


def change_registrar_status(locked_user, active):
    """Persist a status transition while the caller holds the target user row lock."""
    if locked_user.is_active == active:
        return
    locked_user.is_active = active
    locked_user.save(update_fields=["is_active"])
    EmailSessionRevocation.objects.update_or_create(user=locked_user, defaults={"generation": uuid4()})
