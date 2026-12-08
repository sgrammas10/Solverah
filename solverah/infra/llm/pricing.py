"""USD prices per call, for the Reflection turn log's cost column (decision D3).

One table, per million tokens: (input, cached input, output). An estimate for
logging and budget reports, never for billing anyone.

``estimate_cost_usd`` follows :class:`solverah.infra.llm.structured.Usage`'s
conventions: cached tokens are a SUBSET of input tokens and are billed at the
cached rate instead of the input rate; cache-write tokens are a second,
disjoint subset of input tokens billed at :data:`CACHE_WRITE_MULTIPLIER` times
the input rate; reasoning tokens are part of output tokens and are billed as
output. A model missing from the table gives ``None`` and a logged warning,
never an exception -- a cost line must not fail a turn.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from typing import Dict, Optional, Tuple

from .structured import Usage

__all__ = ["CACHE_WRITE_MULTIPLIER", "PRICES_USD_PER_MTOK", "estimate_cost_usd", "price_row"]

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

#: Prompt-cache writes at the default 30-minute lifetime cost 1.25x the
#: uncached input rate (developers.openai.com/api/docs/guides/prompt-caching,
#: read 2026-12-07: "input tokens use the uncached-input, cached-input, or
#: cache-write rate"; the write is not an additive fee). Every call made since
#: wave 2A could write: the implicit breakpoint is on by default.
CACHE_WRITE_MULTIPLIER = Decimal("1.25")

_PER = Decimal(1_000_000)
_QUANTUM = Decimal("0.000001")


#: A dated snapshot id the provider reports as the model that served a call
#: (``<alias>-YYYY-MM-DD``); it is priced as its alias.
_SNAPSHOT_SUFFIX = re.compile(r"^(?P<alias>.+)-\d{4}-\d{2}-\d{2}$")


def price_row(model: str) -> Optional[Tuple[Decimal, Decimal, Decimal]]:
    """The price row for *model*, or for its alias when *model* is a dated snapshot.

    A call made with an alias can report the snapshot that served it; pricing
    that as unknown would blank every turn's cost.
    """
    prices = PRICES_USD_PER_MTOK.get(model)
    if prices is None:
        match = _SNAPSHOT_SUFFIX.match(model or "")
        if match:
            prices = PRICES_USD_PER_MTOK.get(match.group("alias"))
    return prices


def estimate_cost_usd(model: str, usage: Usage) -> Optional[Decimal]:
    """Estimated USD for one call, to the micro-dollar, or ``None`` for an unknown model."""
    prices = price_row(model)
    if prices is None:
        logger.warning("no price for model %r; turn cost will be recorded as unknown", model)
        return None
    input_price, cached_price, output_price = prices
    cached = max(0, min(usage.cached_input_tokens, usage.input_tokens))
    written = max(0, min(usage.cache_write_tokens, usage.input_tokens - cached))
    uncached = max(0, usage.input_tokens - cached - written)
    cost = (
        Decimal(uncached) * input_price
        + Decimal(written) * input_price * CACHE_WRITE_MULTIPLIER
        + Decimal(cached) * cached_price
        + Decimal(max(0, usage.output_tokens)) * output_price
    ) / _PER
    return cost.quantize(_QUANTUM)
