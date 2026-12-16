"""Version 1 of the photographic controls shared by the model and native compiler."""

import math
import unicodedata
from pathlib import PureWindowsPath

LIMITS = {
    "exposure_ev": (-1.5, 1.5),
    "contrast": (-0.30, 0.30),
    "saturation": (-0.30, 0.30),
    "warmth": (-1.0, 1.0),
}


def validate_recipe(values: object) -> dict[str, float]:
    if not isinstance(values, dict) or values.keys() != LIMITS.keys():
        raise ValueError("The recipe must contain exposure_ev, contrast, saturation and warmth.")
    result = {}
    for key, (low, high) in LIMITS.items():
        value = values[key]
        if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
            raise ValueError(f"{key} must be a finite number from {low:g} to {high:g}.")
        result[key] = float(value)
    return result


def validate_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("Choose a style name.")
    name = unicodedata.normalize("NFC", name.strip())
    if (
        not name or len(name.encode("utf-8")) > 96 or name.startswith(".") or name.endswith(".")
        or any(c in '/\\:*?"<>|' or unicodedata.category(c).startswith("C") for c in name)
        or PureWindowsPath(name).is_reserved()
    ):
        raise ValueError("Use a short display name that is also valid as a filename.")
    return name
