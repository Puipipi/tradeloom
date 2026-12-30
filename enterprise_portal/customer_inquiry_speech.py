"""Authorized local call transcription, independent of evidence confirmation."""
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore
import wave

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404

from .customer_inquiry_intake import BAD, IntakeForm
from .inquiry_voice_worker import MAX_BYTES, MAX_SECONDS, RATE, read_wav
from .models import OwnerCustomerProfile


_SLOT = BoundedSemaphore(1)
WORKER = Path(__file__).resolve().with_name("inquiry_voice_worker.py")
INVALID = "请使用 1 秒至 15 分钟、32 MiB 内的 16 位 PCM WAV，支持单/双声道及 8、16、44.1、48 kHz。较长录音请分段。"


def _read_result(raw, frames):
    if len(raw) > 49152:
        raise ValueError
    data = json.loads(raw.decode("utf-8"))
    segments = data["segments"]
    if (type(data["frames"]) is not int or data["frames"] != frames or
            not isinstance(segments, list) or len(segments) > MAX_SECONDS // 17 + 1):
        raise ValueError
    last = 0
    lines = []
    for segment in segments:
        start, end, text = (segment[k] for k in ("start", "end", "text"))
        if (type(start) is not int or type(end) is not int or not last <= start < end <= frames
                or not isinstance(text, str) or BAD.search(text) or not text.strip() or len(text.splitlines()) != 1):
            raise ValueError
        last = end
        lines.append(f"未标注：{text.strip()}")
    draft = "\n".join(lines)
    if len(draft) > 12000:
        raise ValueError
    return draft, [f"{s['start']/RATE:.3f}–{s['end']/RATE:.3f}" for s in segments]


def transcribe(upload):
    if not _SLOT.acquire(blocking=False):
        return {}, "本机正在转写另一段录音，请稍后再试。", 429
    try:
        try:
            if not upload.name.lower().endswith(".wav") or upload.size > MAX_BYTES:
                raise ValueError
            raw = upload.read(MAX_BYTES + 1)
            frames = read_wav(raw, header_only=True)
        except (ValueError, EOFError, wave.Error, OSError, OverflowError):
            return {}, INVALID, 400
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
        result = subprocess.run(
            [str(Path(sys.executable).resolve()), "-IBS", "-X", "utf8", str(WORKER)],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=env,
        )
        draft, windows = _read_result(result.stdout, frames)
        if not draft:
            return {}, "未识别到清晰语音，请核对录音或手动填写。", 422
        return {"draft": draft, "windows": windows}, "", 200
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, KeyError, RecursionError):
        return {}, "本机转写未完成，请核实 WAV 文件和离线组件，尝试分段或手动填写。", 503
    finally:
        _SLOT.release()


def preview_voice(request, customer_id):
    from .customer_insights import CUSTOMER_ID, render_detail
    from .customer_operations import _fresh_post_caps, _lock_customer_identity, _contact_conflict

    post = request.POST
    fields = {"operation", "revision", "voice_company", "voice_authorized"}
    if (request.GET or not CUSTOMER_ID.fullmatch(customer_id)
            or set(post) - {"csrfmiddlewaretoken"} != fields
            or any(len(values) != 1 for _, values in post.lists()) or post["voice_authorized"] != "on"
            or set(request.FILES) != {"voice_file"} or len(request.FILES.getlist("voice_file")) != 1):
        return HttpResponseBadRequest("请核对录音授权和客户身份，只选择一个 WAV 文件。")
    upload = request.FILES["voice_file"]
    identity = None
    for phase in range(2):
        with transaction.atomic():
            _lock_customer_identity()
            if not _fresh_post_caps(request, "owner_tools")["customer_insights"]:
                raise PermissionDenied
            profile = get_object_or_404(
                OwnerCustomerProfile.objects.select_for_update().select_related("customer"),
                owner=request.user, customer_id=customer_id, customer__merged_into__isnull=True)
            if (profile.archived or post["revision"] != str(profile.revision)
                    or post["voice_company"] != profile.customer.display_name
                    or phase and identity != (profile.owner_id, profile.pk)):
                return _contact_conflict(request, customer_id)
            if phase:
                form = IntakeForm(profile)
                if not error:
                    form.initial.update(channel="phone", company=post["voice_company"], excerpt=result["draft"])
                response = render_detail(request, customer_id, profile_ui={
                    "tab": "overview", "inquiry_form": form, "voice_windows": result.get("windows"),
                    "inquiry_error": error,
                })
                if response.status_code == 200:
                    response.status_code = status
                return response
            identity = (profile.owner_id, profile.pk)

        result, error, status = transcribe(upload)
