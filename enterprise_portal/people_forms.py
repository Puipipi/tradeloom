"""TradeLoom account and group editors. Authorization is rechecked on each write."""
import logging
import re

from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm, UsernameField
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .email_login import is_verified_enterprise_session
from .policy import is_enterprise_owner
from .registrar_sessions import change_registrar_status
from .registrar_setup import REGISTRAR, _factory_ids

User = get_user_model()
audit = logging.getLogger("tradeloom.operations.audit")
FIXED_GROUPS = {REGISTRAR, "企业老板", "服务运维员"}


def _protected_group(name):
    return name in FIXED_GROUPS or name.startswith("工厂:")


def _staff(request):
    user = request.user
    if getattr(request, "_verified_people_staff", None) is user:
        return True
    if not (admin.site.has_permission(request) and is_verified_enterprise_session(request)
            and not user.groups.filter(name=REGISTRAR).exists()):
        return False
    request._verified_people_staff = user
    return True


def can_manage_account(request, target=None):
    actor = request.user
    if not _staff(request) or not (actor.has_perm("auth.view_user") or is_enterprise_owner(actor)):
        return False
    manager = admin.site.get_model_admin(User)
    if not manager.has_change_permission(request, target):
        return False
    if target is None:
        # UserAdmin also requires change_user when creating an account.
        return manager.has_add_permission(request)
    if any(group.name == REGISTRAR for group in target.groups.all()):
        return False
    return actor.is_superuser or not (target.is_superuser or target.is_staff or is_enterprise_owner(target))


def can_manage_group(request, target=None):
    if not _staff(request) or not (request.user.is_superuser or is_enterprise_owner(request.user)):
        return False
    manager = admin.site.get_model_admin(Group)
    if target is None:
        return manager.has_add_permission(request)
    return not _protected_group(target.name) and manager.has_change_permission(request, target)


class NewAccount(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "last_name", "first_name", "groups")
        labels = {"username": "账号名", "last_name": "姓", "first_name": "名", "groups": "所属用户组"}
        widgets = {"groups": forms.CheckboxSelectMultiple}


class EditAccount(forms.ModelForm):
    class Meta:
        model = User
        fields = ("username", "last_name", "first_name", "is_active", "groups", "user_permissions")
        field_classes = {"username": UsernameField}
        labels = {**NewAccount.Meta.labels, "is_active": "允许登录", "user_permissions": "账号直接权限"}
        widgets = {"groups": forms.CheckboxSelectMultiple, "user_permissions": forms.CheckboxSelectMultiple}

    def clean_username(self):
        name = self.cleaned_data["username"]
        if User.objects.filter(username__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("该账号名已被使用。")
        return name


class EditGroup(forms.ModelForm):
    class Meta:
        model = Group
        fields = ("name", "permissions")
        labels = {"name": "用户组名称", "permissions": "用户组权限"}
        widgets = {"permissions": forms.CheckboxSelectMultiple}

    def clean_name(self):
        name = self.cleaned_data["name"]
        if _protected_group(name):
            raise forms.ValidationError("此名称用于固定角色或工厂范围，请使用其他名称。")
        return name


def _configure(form, actor, target, source_group):
    if not actor.is_superuser:
        for name in ("groups", "permissions", "user_permissions", "is_active"):
            form.fields.pop(name, None)
    elif isinstance(target, User) and target.is_superuser:
        # A superuser's sign-in, status and grants are never changed here.
        for name in ("is_active", "groups", "user_permissions"):
            form.fields.pop(name, None)
    if "groups" in form.fields:
        field = form.fields["groups"]
        field.queryset = Group.objects.exclude(name=REGISTRAR).order_by("name")
        if form.is_bound:
            field.queryset = field.queryset.select_for_update()
        if (source_group and not target and not _protected_group(source_group.name)
                and not source_group.permissions.exclude(
                    content_type__app_label="enterprise_portal", codename="view_enterpriseentry").exists()):
            form.initial["groups"] = [source_group.pk]
    for name in ("permissions", "user_permissions"):
        if name in form.fields:
            field = form.fields[name]
            field.queryset = field.queryset.select_related("content_type").order_by(
                "content_type__app_label", "content_type__model", "codename")
            field.label_from_instance = lambda p: f"{p.name} · {p.content_type.app_label}.{p.codename}"
    form.order_fields(["username", "last_name", "first_name", "password1", "password2", "is_active"])


def _back_url(account, pk, source_group):
    if source_group:
        account, pk = False, source_group.pk
    pane, key = ("accounts", "user") if account else ("members", "group")
    path = reverse("enterprise-console-pane", args=[pane])
    return path + (f"?{key}={pk}" if pk else "")


def _save(request, manager, form, adding, previous_status):
    obj = form.save(commit=False)
    # The editor locks existing targets before binding. An omitted groups
    # section is a partial edit and must not disclose factory memberships.
    before = None
    if "groups" in form.fields:
        before = "[]" if adding else _factory_ids(obj)
    if "is_active" in form.changed_data and previous_status is not None:
        # Revoke old sessions on both disable and re-enable, even across a quick toggle.
        obj.is_active = previous_status
        change_registrar_status(obj, form.cleaned_data["is_active"])
    manager.save_model(request, obj, form, not adding)
    manager.save_related(request, form, [], not adding)
    message = manager.construct_change_message(request, form, [], adding)
    if adding:
        manager.log_addition(request, obj, message)
    else:
        manager.log_change(request, obj, message)
    action = "add" if adding else "change"
    event = (f"people_edit actor_id={request.user.pk} target_type={obj._meta.model_name} "
             f"target_id={obj.pk} action={action}")
    if before is not None:
        after = _factory_ids(obj)
        if before != "[]" or after != "[]":
            event += f" factory_ids_before={before} factory_ids_after={after}"
    transaction.on_commit(lambda: audit.info(event), robust=True)
    return obj.pk


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
@sensitive_post_parameters("password1", "password2")
@transaction.atomic
def people_form(request, *, account, pk=None):
    model = User if account else Group
    check = can_manage_account if account else can_manage_group
    writing = request.method == "POST"
    if writing:
        request.user = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk)
    if not _staff(request):
        raise PermissionDenied
    records = model.objects.select_for_update() if writing else model.objects
    target = get_object_or_404(records, pk=pk) if pk is not None else None
    if not check(request, target):
        raise PermissionDenied
    source_group = None
    if account and "from_group" in request.GET:
        value = request.GET.get("from_group")
        if not is_enterprise_owner(request.user):
            raise PermissionDenied
        if len(request.GET.getlist("from_group")) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", value):
            return HttpResponseBadRequest("请选择有效用户组。")
        source_group = get_object_or_404(Group.objects.select_for_update() if writing else Group, pk=value)
    previous_status = target.is_active if account and target else None
    form_class = (EditAccount if target else NewAccount) if account else EditGroup
    form = form_class(request.POST if writing else None, instance=target)
    _configure(form, request.user, target, source_group)
    if writing:
        # Missing sections must not clear existing grants on a partial submission.
        optional = set(form.fields).intersection({"groups", "permissions", "user_permissions", "is_active"})
        allowed = set(form.fields) | {"csrfmiddlewaretoken"} | {f"present_{key}" for key in optional}
        if (set(request.POST) - allowed or any(len(request.POST.getlist(k)) != 1 for k in request.POST
                                              if k not in ("groups", "permissions", "user_permissions"))):
            return HttpResponseBadRequest("表单字段无效，请重新打开页面。")
        if account and target:
            for key in ("first_name", "last_name"):
                if key not in request.POST:
                    form.fields.pop(key)
        for key in optional:
            if key not in request.POST and f"present_{key}" not in request.POST:
                form.fields.pop(key)
        if form.is_valid():
            try:
                with transaction.atomic():
                    saved = _save(request, admin.site.get_model_admin(model), form, pk is None, previous_status)
            except IntegrityError:
                form.add_error(None, "名称已被使用，请核对后重试。")
            else:
                return redirect(_back_url(account, saved, source_group))
    return render(request, "enterprise_portal/people_form.html", {
        "form": form, "account": account, "editing": bool(pk),
        "title": ("修改" if pk else "新增") + ("账号" if account else "用户组"),
        "back_url": _back_url(account, pk, source_group),
        "back_label": "用户组" if source_group or not account else "账号",
        "can_bind": request.user.is_superuser,
    })
