"""USD prices per call, for the Reflection turn log's cost column (decision D3).

One table, per million tokens: (input, cached input, output). An estimate for
logging and budget reports, never for billing anyone.

``estimate_cost_usd`` follows :class:`solverah.infra.llm.structured.Usage`'s
conventions: cached tokens are a SUBSET of input tokens and are billed at the
cached rate instead of the input rate; reasoning tokens are part of output
tokens and are billed as output. A model missing from the table gives ``None``
and a logged warning, never an exception -- a cost line must not fail a turn.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Dict, Optional, Tuple

from .structured import Usage

__all__ = ["PRICES_USD_PER_MTOK", "estimate_cost_usd"]

logger = logging.getLogger("solverah.llm.pricing")

#: model id -> (input, cached input, output), USD per 1M tokens.
#: Verified 2026-12-07 against https://developers.openai.com/api/docs/pricing
#: (read by Sebastian for decision D3). Re-verify before relying on a report;
#: a new model needs its row here.
PRICES_USD_PER_MTOK: Dict[str, Tuple[Decimal, Decimal, Decimal]] = {
    "gpt-6.2-sol": (Decimal("2.00"), Decimal("0.10"), Decimal("10.00")),
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.01"), Decimal("0.50")),
    "gpt-6.2-astra": (Decimal("8.00"), Decimal("0.40"), Decimal("40.00")),
    "gpt-6.1-terra": (Decimal("1.00"), Decimal("0.05"), Decimal("5.00")),
}

_PER = Decimal(1_000_000)
_QUANTUM = Decimal("0.000001")


def estimate_cost_usd(model: str, usage: Usage) -> Optional[Decimal]:
    """Estimated USD for one call, to the micro-dollar, or ``None`` for an unknown model."""
    prices = PRICES_USD_PER_MTOK.get(model)
    if prices is None:
        logger.warning("no price for model %r; turn cost will be recorded as unknown", model)
        return None
    input_price, cached_price, output_price = prices
    cached = max(0, min(usage.cached_input_tokens, usage.input_tokens))
    uncached = max(0, usage.input_tokens - cached)
    cost = (
        Decimal(uncached) * input_price
        + Decimal(cached) * cached_price
        + Decimal(max(0, usage.output_tokens)) * output_price
    ) / _PER
    return cost.quantize(_QUANTUM)
