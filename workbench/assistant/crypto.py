"""中心助手连接凭据的可逆混淆存储。

本地部署约定：凭据只做混淆不做强加密（无第三方依赖），密钥材料来自
Django SECRET_KEY；每次加密使用随机 nonce，HMAC 校验完整性。DB 文件与
备份都应视为与 SECRET_KEY 同级敏感物。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os

from django.conf import settings

_FORMAT_VERSION = 1
_NONCE_BYTES = 16


class AssistantCryptoError(ValueError):
    """凭据密文缺失、被篡改或与当前 SECRET_KEY 不匹配。"""


def _keystream(nonce: bytes, length: int) -> bytes:
    material = settings.SECRET_KEY.encode("utf-8")
    blocks = []
    counter = 0
    while sum(len(block) for block in blocks) < length:
        blocks.append(hashlib.sha256(nonce + counter.to_bytes(4, "big") + material).digest())
        counter += 1
    return b"".join(blocks)[:length]


def encrypt_credentials(credentials: dict) -> dict:
    plaintext = json.dumps(credentials, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, _keystream(nonce, len(plaintext))))
    mac = hmac.new(nonce + settings.SECRET_KEY.encode("utf-8"), ciphertext, hashlib.sha256).digest()
    return {
        "v": _FORMAT_VERSION,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        "mac": base64.b64encode(mac).decode("ascii"),
    }


def decrypt_credentials(payload) -> dict:
    if not isinstance(payload, dict) or set(payload) != {"v", "nonce", "ciphertext", "mac"} \
            or payload["v"] != _FORMAT_VERSION:
        raise AssistantCryptoError("凭据密文格式无效")
    try:
        nonce = base64.b64decode(payload["nonce"], validate=True)
        ciphertext = base64.b64decode(payload["ciphertext"], validate=True)
        mac = base64.b64decode(payload["mac"], validate=True)
    except (ValueError, TypeError):
        raise AssistantCryptoError("凭据密文格式无效") from None
    if len(nonce) != _NONCE_BYTES or not ciphertext:
        raise AssistantCryptoError("凭据密文格式无效")
    expected = hmac.new(nonce + settings.SECRET_KEY.encode("utf-8"), ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise AssistantCryptoError("凭据密文校验失败：密文被篡改或 SECRET_KEY 已更换")
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, _keystream(nonce, len(ciphertext))))
    try:
        credentials = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AssistantCryptoError("凭据密文内容无效") from None
    if not isinstance(credentials, dict):
        raise AssistantCryptoError("凭据密文内容无效")
    return credentials
