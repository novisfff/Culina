from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


AudioSurface = Literal["main_ai", "recipe_cook_page"]


class AudioTranscriptionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    language: str | None = None
    duration_seconds: float | None = None


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: AudioSurface
    text: str = Field(min_length=1, max_length=300)
    voice: str | None = None
