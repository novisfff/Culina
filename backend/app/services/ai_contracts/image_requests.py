from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

from app.core.enums import ImageGenerationMode, MealType, MediaEntityType

STANDARD_IMAGE_SIZE = "1536*1152"

ENTITY_SIZES_BY_MODE = {
    ImageGenerationMode.TEXT: {
        MediaEntityType.USER: STANDARD_IMAGE_SIZE,
        MediaEntityType.FAMILY: STANDARD_IMAGE_SIZE,
        MediaEntityType.INGREDIENT: STANDARD_IMAGE_SIZE,
        MediaEntityType.FOOD: STANDARD_IMAGE_SIZE,
        MediaEntityType.RECIPE: STANDARD_IMAGE_SIZE,
        MediaEntityType.RECIPE_SCENE: STANDARD_IMAGE_SIZE,
        MediaEntityType.FOOD_SCENE: STANDARD_IMAGE_SIZE,
        MediaEntityType.MEAL_LOG: STANDARD_IMAGE_SIZE,
    },
    ImageGenerationMode.REFERENCE: {
        MediaEntityType.USER: STANDARD_IMAGE_SIZE,
        MediaEntityType.FAMILY: STANDARD_IMAGE_SIZE,
        MediaEntityType.INGREDIENT: STANDARD_IMAGE_SIZE,
        MediaEntityType.FOOD: STANDARD_IMAGE_SIZE,
        MediaEntityType.RECIPE: STANDARD_IMAGE_SIZE,
        MediaEntityType.RECIPE_SCENE: STANDARD_IMAGE_SIZE,
        MediaEntityType.FOOD_SCENE: STANDARD_IMAGE_SIZE,
        MediaEntityType.MEAL_LOG: STANDARD_IMAGE_SIZE,
    },
}


@dataclass(slots=True)
class ImageGenerationRequest:
    entity_type: MediaEntityType
    mode: ImageGenerationMode
    title: str = ""
    category: str = ""
    notes: str = ""
    tags: list[str] = field(default_factory=list)
    scene: str = ""
    meal_type: MealType | None = None
    food_names: list[str] = field(default_factory=list)
    ingredient_names: list[str] = field(default_factory=list)
    reference_image_bytes: bytes | None = None
    reference_filename: str | None = None
    size: str = ""
    quality: str = "standard"
    output_format: str = "png"
    background: str = "opaque"


def normalize_image_generation_request(request: ImageGenerationRequest) -> ImageGenerationRequest:
    """Use the actual provider dimensions for both billing and generation."""

    return replace(request, size=ENTITY_SIZES_BY_MODE[request.mode][request.entity_type])


def format_openai_size(size: str) -> str:
    if not size:
        return "auto"
    normalized = size.strip().lower().replace("*", "x")
    if normalized in {"auto", "1024x1024", "1536x1024", "1024x1536"}:
        return normalized
    width_text, separator, height_text = normalized.partition("x")
    if not separator:
        return "auto"
    try:
        width = int(width_text)
        height = int(height_text)
    except ValueError:
        return "auto"
    if width <= 0 or height <= 0:
        return "auto"
    ratio = width / height
    if ratio > 1.15:
        return "1536x1024"
    if ratio < 0.87:
        return "1024x1536"
    return "1024x1024"


LEGACY_OPENAI_IMAGE_MODEL_PREFIXES = (
    "dall-e-",
    "flux",
    "cogview",
    "kolors",
)


def uses_legacy_openai_image_style(model: str, configured_style: object) -> bool:
    style = str(configured_style or "auto").strip().lower()
    if style == "legacy_openai":
        return True
    if style == "gpt_image":
        return False
    lowered = model.strip().lower()
    return lowered.startswith(LEGACY_OPENAI_IMAGE_MODEL_PREFIXES)


def request_to_payload(request: ImageGenerationRequest) -> dict:
    payload = asdict(request)
    payload.pop("reference_image_bytes", None)
    payload.pop("reference_filename", None)
    payload["entity_type"] = request.entity_type.value
    payload["mode"] = request.mode.value
    payload["meal_type"] = request.meal_type.value if request.meal_type else None
    return payload
