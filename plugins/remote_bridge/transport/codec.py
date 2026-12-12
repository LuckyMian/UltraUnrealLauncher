"""Envelope 编解码：标准 JSON 信封 + 宽松兜底（纯文本 / 非标准 JSON / 二进制）。"""
from __future__ import annotations

import base64
import json
from typing import Any

from ..contracts.models import Envelope


def encode(envelope: Envelope | None, raw_text: str | None = None) -> str:
    """把出站消息编码为文本帧。raw_text 非空时原样发送纯文本。"""
    if raw_text is not None:
        return str(raw_text)
    if envelope is None:
        raise ValueError("envelope 与 raw_text 不能同时为空")
    return json.dumps(envelope.to_dict(), ensure_ascii=False, default=str)


def _looks_like_envelope(data: Any) -> bool:
    return isinstance(data, dict) and ("type" in data or "protocol" in data) and (
        "payload" in data or "topic" in data or "msg_id" in data or "protocol" in data
    )


def decode(message: str | bytes, *, source: str = "") -> tuple[Envelope, str]:
    """把入站帧解码为 Envelope，返回 (envelope, raw_text)。任何输入都不会抛异常。"""
    if isinstance(message, (bytes, bytearray, memoryview)):
        data = bytes(message)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            preview = base64.b64encode(data[:256]).decode("ascii")
            env = Envelope(
                type="raw",
                topic="raw.binary",
                payload={"size": len(data), "base64_preview": preview},
                source=source,
            )
            return env, f"<binary {len(data)} bytes>"
    else:
        text = str(message)

    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return Envelope(type="raw", topic="raw.text", payload={"text": text}, source=source), text

    if _looks_like_envelope(parsed):
        try:
            env = Envelope.from_dict(parsed)
            if not env.source:
                env.source = source
            return env, text
        except Exception:  # noqa: BLE001 - 宽松兜底
            pass
    return Envelope(type="raw", topic="raw.json", payload={"json": parsed}, source=source), text
