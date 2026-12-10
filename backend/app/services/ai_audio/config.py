from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping
from urllib.parse import urlsplit, urlunsplit

from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.family_model_settings.types import ResolvedCapabilityBinding
from app.services.ai_audio.dashscope_protocols import tts_output_format


@dataclass(frozen=True, slots=True)
class ResolvedAudioProviderConfig:
    """Validated non-secret audio options for one immutable family binding.

    Provider endpoint, adapter and model identity are carried by ``binding``.
    The object deliberately has no Settings reference and no credential: a
    caller may resolve a credential only after its usage attempt has obtained a
    durable dispatch permit.
    """

    binding: ResolvedCapabilityBinding
    language_hint: str | None
    hotwords: tuple[str, ...]
    voice: str | None
    output_format: str | None
    speed: float = 1.0


def resolved_audio_provider_config(
    binding: ResolvedCapabilityBinding,
) -> ResolvedAudioProviderConfig:
    if binding.capability not in {"stt", "tts"}:
        raise FamilyModelSettingsError("family_model_capability_disabled")
    options = binding.options if isinstance(binding.options, Mapping) else {}
    language_hint = _optional_string(options.get("language_hint"), max_length=32)
    voice = _optional_string(options.get("voice"), max_length=80)
    output_format = _optional_string(options.get("output_format"), max_length=16)
    speed = _optional_speed(options.get("speed"))
    raw_hotwords = options.get("hotwords", ())
    if not isinstance(raw_hotwords, (list, tuple)):
        raw_hotwords = ()
    hotwords = tuple(
        value
        for item in raw_hotwords
        if (value := _optional_string(item, max_length=80)) is not None
    )
    if len(hotwords) != len(set(hotwords)) or len(hotwords) > 32:
        raise FamilyModelSettingsError("family_model_audio_options_invalid")
    if output_format is not None and output_format not in {"mp3", "opus", "wav", "ogg", "flac", "mp4"}:
        raise FamilyModelSettingsError("family_model_audio_options_invalid")
    if binding.adapter_kind == 'dashscope' and binding.capability == 'tts':
        output_format = tts_output_format(binding.requested_model, output_format)
    return ResolvedAudioProviderConfig(
        binding=binding,
        language_hint=language_hint,
        hotwords=hotwords,
        voice=voice,
        output_format=output_format,
        speed=speed,
    )


def binding_endpoint_url(binding: ResolvedCapabilityBinding, suffix: str) -> str:
    """Append one adapter-owned path without accepting a caller URL."""

    parsed = urlsplit(binding.endpoint.normalized_url)
    base_path = parsed.path.rstrip("/")
    path = f"{base_path}/{suffix.lstrip('/')}"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _optional_string(value: object, *, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized or len(normalized) > max_length:
        return None
    return normalized


def _optional_speed(value: object) -> float:
    if value is None:
        return 1.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FamilyModelSettingsError("family_model_audio_options_invalid")
    speed = float(value)
    if not math.isfinite(speed) or not (0.5 <= speed <= 2.0):
        raise FamilyModelSettingsError("family_model_audio_options_invalid")
    return round(speed, 2)
