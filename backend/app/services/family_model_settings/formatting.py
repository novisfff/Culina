from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from app.core.utils import format_decimal_fixed, format_decimal_fixed_optional

__all__ = [
    "format_decimal_fixed",
    "format_decimal_fixed_optional",
    "format_fx_rates_map",
]


def format_fx_rates_map(values: Mapping[str, Decimal]) -> dict[str, str]:
    return {currency: format_decimal_fixed(rate) for currency, rate in values.items()}
