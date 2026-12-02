from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

from app.ai.runtime.types import ProviderImageInput, ProviderUserContent, ProviderUserInput


def _image_url_part(image: ProviderImageInput) -> dict[str, Any]:
    encoded = base64.b64encode(image.payload).decode("ascii")
    part: dict[str, Any] = {
        "type": "image_url",
        "image_url": {
            "url": f"data:{image.content_type};base64,{encoded}",
        },
        "_media_id": image.media_id,
    }
    if image.filename:
        part["_filename"] = image.filename
    return part


def _has_image_content_blocks(messages: list[dict[str, Any]]) -> bool:
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, Mapping) and part.get("type") in {"image_url", "input_image"}:
                return True
    return False


def format_image_ref_text(
    *,
    media_id: str,
    extracted_summary: str = "",
    offloaded: bool = True,
) -> str:
    payload: dict[str, Any] = {
        "type": "image_ref",
        "mediaId": media_id,
    }
    if extracted_summary:
        payload["extractedSummary"] = extracted_summary
    if offloaded:
        payload["offloaded"] = True
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def offload_historical_image_blocks(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace raw base64/URL image blocks with compact `image_ref` text pointers."""
    changed = False
    updated: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            updated.append(message)
            continue
        new_parts: list[dict[str, Any]] = []
        message_changed = False
        for part in content:
            if isinstance(part, Mapping) and part.get("type") in {"image_url", "input_image"}:
                media_id = str(part.get("_media_id") or "").strip() or "unknown"
                summary = str(part.get("_filename") or part.get("_alt") or "").strip()
                replacement_type = "input_text" if part.get("type") == "input_image" else "text"
                new_parts.append(
                    {
                        "type": replacement_type,
                        "text": format_image_ref_text(
                            media_id=media_id,
                            extracted_summary=summary,
                            offloaded=True,
                        ),
                    }
                )
                message_changed = True
            else:
                new_parts.append(dict(part) if isinstance(part, Mapping) else part)
        if message_changed:
            changed = True
            copied = dict(message)
            copied["content"] = new_parts
            updated.append(copied)
        else:
            updated.append(message)
    return updated if changed else messages


def openai_chat_content(user: ProviderUserContent, *, supports_vision: bool) -> str | list[dict[str, Any]]:
    if isinstance(user, str):
        return user
    if user.images and not supports_vision:
        raise ValueError("当前 AI 模型暂不支持图片识别，请切换支持视觉输入的模型后再试。")
    if not user.images:
        return user.text
    content: list[dict[str, Any]] = [{"type": "text", "text": user.text}]
    for image in user.images:
        content.append(_image_url_part(image))
    return content


def openai_chat_messages(system: str, user: ProviderUserContent, *, supports_vision: bool) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    if isinstance(user, ProviderUserInput):
        messages.extend(
            {"role": "user", "content": prefix}
            for prefix in user.prefix_messages
            if isinstance(prefix, str) and prefix
        )
        if user.messages:
            if (user.images or _has_image_content_blocks(user.messages)) and not supports_vision:
                raise ValueError("当前 AI 模型暂不支持图片识别，请切换支持视觉输入的模型后再试。")
            copied = [dict(item) for item in user.messages]
            if user.images:
                last_user_idx = next(
                    (idx for idx in range(len(copied) - 1, -1, -1) if copied[idx].get("role") == "user"),
                    None,
                )
                image_parts = [_image_url_part(image) for image in user.images]
                if last_user_idx is not None:
                    last_content = copied[last_user_idx].get("content", "")
                    if isinstance(last_content, list):
                        copied[last_user_idx]["content"] = [*last_content, *image_parts]
                    else:
                        copied[last_user_idx]["content"] = [
                            {"type": "text", "text": str(last_content or "")},
                            *image_parts,
                        ]
                else:
                    copied.append(
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": user.text}, *image_parts],
                        }
                    )
            messages.extend(copied)
            return messages
    messages.append({"role": "user", "content": openai_chat_content(user, supports_vision=supports_vision)})
    return messages


def _responses_input_image_part(image: ProviderImageInput) -> dict[str, Any]:
    encoded = base64.b64encode(image.payload).decode("ascii")
    return {
        "type": "input_image",
        "image_url": f"data:{image.content_type};base64,{encoded}",
        "detail": "auto",
    }


def _responses_parts_from_raw_content(raw_content: Any, *, output_mode: bool = False) -> list[dict[str, Any]]:
    text_type = "output_text" if output_mode else "input_text"
    if isinstance(raw_content, str):
        return [{"type": text_type, "text": raw_content}]
    if not isinstance(raw_content, list):
        return [{"type": text_type, "text": str(raw_content or "")}]
    parts: list[dict[str, Any]] = []
    for part in raw_content:
        if not isinstance(part, Mapping):
            continue
        part_type = part.get("type")
        if part_type in {"text", "input_text", "output_text"}:
            parts.append({"type": text_type, "text": str(part.get("text") or "")})
        elif not output_mode and part_type == "input_image":
            image_url = str(part.get("image_url") or "")
            if image_url:
                parts.append(
                    {
                        "type": "input_image",
                        "image_url": image_url,
                        "detail": str(part.get("detail") or "auto"),
                    }
                )
        elif not output_mode and part_type == "image_url":
            image_url_field = part.get("image_url")
            url = (
                str(image_url_field.get("url") or "")
                if isinstance(image_url_field, Mapping)
                else str(image_url_field or "")
            )
            if url:
                parts.append(
                    {
                        "type": "input_image",
                        "image_url": url,
                        "detail": "auto",
                    }
                )
    return parts or [{"type": text_type, "text": ""}]


def responses_input(user: ProviderUserContent, *, supports_vision: bool) -> list[dict[str, Any]]:
    if isinstance(user, str):
        return [responses_text_message("user", user)]
    if (user.images or _has_image_content_blocks(user.messages)) and not supports_vision:
        raise ValueError("当前 AI 模型暂不支持图片识别，请切换支持视觉输入的模型后再试。")
    messages: list[dict[str, Any]] = [
        responses_text_message("user", prefix)
        for prefix in user.prefix_messages
        if isinstance(prefix, str) and prefix
    ]
    if user.messages:
        last_user_idx = next(
            (idx for idx in range(len(user.messages) - 1, -1, -1) if str(user.messages[idx].get("role") or "user") == "user"),
            None,
        )
        for idx, item in enumerate(user.messages):
            role = str(item.get("role") or "user")
            raw_content = item.get("content", "")
            if role == "assistant":
                messages.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": _responses_parts_from_raw_content(raw_content, output_mode=True),
                    }
                )
            elif role == "system":
                messages.append(
                    {
                        "type": "message",
                        "role": "system",
                        "content": _responses_parts_from_raw_content(raw_content, output_mode=False),
                    }
                )
            else:
                content = _responses_parts_from_raw_content(raw_content, output_mode=False)
                if idx == last_user_idx and user.images:
                    content.extend(_responses_input_image_part(image) for image in user.images)
                messages.append({"type": "message", "role": "user", "content": content})
        if last_user_idx is None and user.images:
            content = [{"type": "input_text", "text": user.text}]
            content.extend(_responses_input_image_part(image) for image in user.images)
            messages.append({"type": "message", "role": "user", "content": content})
        return messages
    if user.images:
        content = [{"type": "input_text", "text": user.text}]
        content.extend(_responses_input_image_part(image) for image in user.images)
        messages.append({"type": "message", "role": "user", "content": content})
    else:
        messages.append(responses_text_message("user", user.text))
    return messages


def responses_system_message(system: str) -> dict[str, Any]:
    return responses_text_message("system", system)


def responses_text_message(role: str, text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "role": role,
        "content": [{"type": "input_text", "text": text}],
    }


def field_value(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def dump_value(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump()
        except Exception:
            pass
    if isinstance(value, dict):
        return value
    if hasattr(value, "__dict__") and not isinstance(value, (str, bytes, bytearray)):
        return {key: item for key, item in vars(value).items() if not key.startswith("_")}
    return value
