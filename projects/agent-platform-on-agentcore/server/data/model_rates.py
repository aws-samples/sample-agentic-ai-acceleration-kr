"""Bedrock token tariff for the Anthropic and OpenAI models, versioned in the repository.

**Why a table and not an API.** The Price List API publishes no rates for
Sonnet 5, Opus 5.x or Opus 4.8, and for Haiku 4.5 only the regional (`standard`)
rows — measured 2026-09-23 against `AmazonBedrock` and `AmazonBedrockService`.
Cost Explorer, on the other hand, shows every one of these models billed at
exact round rates, and the `global-standard` routing is a constant factor of
1.1 below regional `standard` across all of them (Sonnet 5 output $10.00 vs
$11.00, Opus 5 output $25.00 vs $27.50, Haiku 4.5 input $1.00 vs $1.10). So the
rate is a deterministic function of (model family, routing, tier), and the
routing is a function of the model id prefix we invoke with. That function is
this module.

**The bill verifies the table, and extends it under a rule.** The static table
below is the card as committed. `billing_service.reconcile` re-derives every
(family, routing, tier) rate from Cost Explorer **per day** every six hours; a
day's rate is cost ÷ tokens for that one day, so a price change at a day boundary
never blends into a neighbour (measured 2026-09-24: 66 daily lines across six
families, every one an exact 4-decimal value). A rate the table does not have —
a new model, or a changed price — is *learned* only when the same exact value
was billed on two consecutive complete days; it is then stored with the first of
those days as its effective date (`RATES#learned`) and overlaid here by
`set_learned_rates`. Until then a turn on that model is priced at *nothing* — the
caller records it without a cost and the dashboard says "가격 미등록", which is a
true statement where a guess would not be — and the learned rate reprices it.

Every rate therefore has an effective date, and `resolve_rate(model_id, day)`
prices a turn at the rate in force on *its* day, never at today's.

Costs are integer micro-dollars. Tokens × USD-per-million is exact in `Decimal`;
the only rounding is half-up at the micro, so sums over turns never drift.
"""
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, TypedDict

RATE_CARD_VERSION = "2026-12-13.2"

TIERS = ("input", "output", "cache_read", "cache_write")
# A second card for the calls whose prompt crossed the family's long-context
# threshold. Bedrock bills those on their own usagetypes
# (`…-input-tokens-long-ctx-global-standard`), and *every* tier of such a call —
# its output too — moves to the long card, so it is four more tiers, not one.
LONG_TIERS = tuple(f"long_{tier}" for tier in TIERS)
# Every tier a rate can carry.
RATE_TIERS = TIERS + LONG_TIERS
# Counter attribute each tier is stored under in the usage table. A long counter
# is a *subset* of its plain one: `input_tokens` stays the turn's whole input and
# `long_input_tokens` is the part of it sent in long-context calls, so every
# token total already on the dashboard stays the total it was.
TIER_COUNTER = {tier: f"{tier}_tokens" for tier in RATE_TIERS}
LONG_COUNTERS = tuple(TIER_COUNTER[tier] for tier in LONG_TIERS)

# family -> prompt size (input + cache read + cache write, in tokens) above which
# a call is billed on the long card. Measured 2026-10-10: Cost Explorer bills
# Haiku 5.5 at 0.10/0.50 on the plain global-standard lines and 0.50/2.50 on the
# `long-ctx` ones, the split Anthropic publishes at a 100K-token prompt. A family
# absent here has one card at every prompt length.
LONG_CONTEXT_THRESHOLDS: Dict[str, int] = {
    "claude-haiku-5-5": 100_000,
}

_D = Decimal

# family -> routing -> tier -> USD per 1M tokens.
#
# `global` is global-standard. A missing `regional` row is derived as
# global × REGIONAL_MULTIPLIER; a present one (Price List published) wins.
MODEL_RATES: Dict[str, Dict[str, Dict[str, Decimal]]] = {
    "claude-sonnet-5": {
        "global": {
            "input": _D("2.00"), "output": _D("10.00"),
            "cache_read": _D("0.20"), "cache_write": _D("2.50"),
        },
    },
    "claude-opus-5": {
        "global": {
            "input": _D("5.00"), "output": _D("25.00"),
            "cache_read": _D("0.50"), "cache_write": _D("6.25"),
        },
    },
    "claude-opus-4-8": {
        "global": {
            "input": _D("5.00"), "output": _D("25.00"),
            "cache_read": _D("0.50"), "cache_write": _D("6.25"),
        },
    },
    "claude-haiku-4-5": {
        "global": {
            "input": _D("1.00"), "output": _D("5.00"),
            "cache_read": _D("0.10"), "cache_write": _D("1.25"),
        },
        # Price List `AmazonBedrockService`, regionCode us-east-1, read 2026-09-23.
        "regional": {
            "input": _D("1.10"), "output": _D("5.50"),
            "cache_read": _D("0.11"), "cache_write": _D("1.375"),
        },
    },
    # The 5.5 generation is every model a new stack offers by default, and
    # until 2026-10-18 none of it was on the card: a fresh deployment priced no
    # turn until the bill had shown each tier on two consecutive days (bst,
    # 2026-10-18: the first turns had no cost). These are the rates the bill
    # taught the us-east-1 stack, each confirmed by a regional line at x1.1.
    "claude-sonnet-5-5": {
        "global": {
            "input": _D("2.00"), "output": _D("10.00"),
            "cache_read": _D("0.10"), "cache_write": _D("2.50"),
        },
    },
    "claude-opus-5-5": {
        "global": {
            "input": _D("4.00"), "output": _D("20.00"),
            "cache_read": _D("0.20"), "cache_write": _D("5.00"),
        },
    },
    # Fable 5.2, added 2026-12-13 before any stack here ran it, at the list
    # price Anthropic publishes. (Fable 5 and 5.1 are left out: superseded and
    # never run here, so no turn needs them.) Every family above was billed on Bedrock
    # global-standard at exactly its list price, so these are expected to hold;
    # the bill corrects any that does not, as it would a learned rate.
    "claude-fable-5-2": {
        "global": {
            "input": _D("8.00"), "output": _D("40.00"),
            "cache_read": _D("0.20"), "cache_write": _D("10.00"),
        },
    },
    # OpenAI on Bedrock, read 2026-12-13 from the Price List
    # (`AmazonBedrockFoundationModels`, us-east-1, `…_global_standard-Units`);
    # each regional `standard` row there is exactly x1.1, so none is listed.
    # Cache write is the published 30-minute write. Only the newest of each
    # line (Astra, Sol, Terra, Luna) is listed, plus 5.6, which the console
    # offers; older GPT-6.x the stack never ran are left out. The Price List also has
    # `long_ctx` rows, but not the prompt size they start at, so no long card
    # is registered: a call over it is priced at these plain rates.
    "gpt-5.6-sol": {"global": {
        "input": _D("5.00"), "output": _D("30.00"), "cache_read": _D("0.50"), "cache_write": _D("6.25"),
    }},
    "gpt-5.6-terra": {"global": {
        "input": _D("2.00"), "output": _D("12.00"), "cache_read": _D("0.20"), "cache_write": _D("2.50"),
    }},
    "gpt-5.6-luna": {"global": {
        "input": _D("0.20"), "output": _D("1.20"), "cache_read": _D("0.02"), "cache_write": _D("0.25"),
    }},
    "gpt-6-luna": {"global": {
        "input": _D("0.10"), "output": _D("0.50"), "cache_read": _D("0.01"), "cache_write": _D("0.125"),
    }},
    "gpt-6.1-terra": {"global": {
        "input": _D("1.00"), "output": _D("5.00"), "cache_read": _D("0.05"), "cache_write": _D("1.25"),
    }},
    "gpt-6.2-sol": {"global": {
        "input": _D("2.00"), "output": _D("10.00"), "cache_read": _D("0.10"), "cache_write": _D("2.50"),
    }},
    "gpt-6.2-astra": {"global": {
        "input": _D("8.00"), "output": _D("40.00"), "cache_read": _D("0.40"), "cache_write": _D("10.00"),
    }},
    "claude-haiku-5-5": {
        "global": {
            "input": _D("0.10"), "output": _D("0.50"),
            "cache_read": _D("0.01"), "cache_write": _D("0.125"),
            # Calls over LONG_CONTEXT_THRESHOLDS bill every tier on this card.
            "long_input": _D("0.50"), "long_output": _D("2.50"),
            "long_cache_read": _D("0.05"), "long_cache_write": _D("0.625"),
        },
    },
}

# Where each family's numbers were read, so a reviewer can re-check them.
RATE_SOURCES: Dict[str, str] = {
    "claude-sonnet-5": "Cost Explorer USE1-anthropic.claude-sonnet-5-mantle-* 2026-09-16..23 (exact round rates)",
    "claude-opus-5": "Cost Explorer USE1-anthropic.claude-opus-5-mantle-* 2026-09-16..23",
    "claude-opus-4-8": "Cost Explorer USE1-anthropic.claude-opus-4-8-mantle-* 2026-09-01..23",
    "claude-haiku-4-5": "Price List AmazonBedrockService (regional rows) + CE global-standard rows",
    "claude-sonnet-5-5": "Cost Explorer global-standard 2026-10-06..14 (input, cache read) + bill (output, cache write); regional 2.20/11.00 from 2026-10-03",
    "claude-opus-5-5": "Bill 2026-09-23 (global); Cost Explorer regional 4.40/22.00/0.22/5.50 2026-09-23..24",
    "claude-fable-5-2": "Anthropic list price 2026-12 (5-minute cache write); not yet seen on a bill",
    "gpt-5.6-sol": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13",
    "gpt-5.6-terra": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13",
    "gpt-5.6-luna": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13",
    "gpt-6-luna": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13",
    "gpt-6.1-terra": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13",
    "gpt-6.2-sol": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13",
    "gpt-6.2-astra": "Price List AmazonBedrockFoundationModels us-east-1 global_standard, read 2026-12-13 (6.3 Astra has a 0 TPM quota on this account, so 6.2 is the Astra offered)",
    "claude-haiku-5-5": "Cost Explorer 2026-10-08..10, plain and long-ctx global-standard lines; regional x1.1",
}

REGIONAL_MULTIPLIER = _D("1.1")

_MICRO = _D(1_000_000)
_ONE_MILLION_TOKENS = _D(1_000_000)

class ResolvedRate(TypedDict):
    family: str
    routing: str
    # Only the tiers a rate exists for. The static card always has all four; a
    # learned family has the tiers the bill has shown so far, and `cost_micros`
    # refuses to price a turn that used a tier this lacks.
    usd_per_1m: Dict[str, Decimal]
    version: str
    source: str
    # tier -> where that one figure came from: the static card, or a dated
    # overlay entry (learned from the bill, fetched from the Price List, or
    # entered by an admin). The rate manager shows this beside each number.
    provenance: Dict[str, "TierProvenance"]


class TierProvenance(TypedDict):
    source: str
    effective_from: Optional[str]


class LearnedRate(TypedDict):
    family: str
    routing: str
    tier: str
    effective_from: str
    usd_per_1m: Decimal
    source: str


# The overlay the bill taught us, process-wide. Sorted by effective date so the
# last entry at or before a day is the one in force. Loaded from `RATES#learned`
# by `UsageService.load_learned_rates` and refreshed by the collector.
_LEARNED: List[LearnedRate] = []
# Families the static card lacks but the overlay has, longest first like
# `_FAMILIES`, so a learned `claude-opus-5-5` beats the static `claude-opus-5`.
_LEARNED_FAMILIES: List[str] = []
# The day used when none is given: "now", which every learned entry precedes.
_LATEST_DAY = "9999-12-31"


_LINE = re.compile(r"^(?:claude-(?P<claude>[a-z]+)-(?P<cmaj>\d{1,2})(?:-(?P<cmin>\d{1,2}))?"
                   r"|gpt-(?P<gmaj>\d{1,2})(?:\.(?P<gmin>\d{1,2}))?-(?P<gpt>[a-z]+))$")


def latest_families() -> List[str]:
    """The newest committed family of each model line — `claude-opus-*`,
    `gpt-*-sol` — which is what the rate manager lists beyond the models a stack
    uses. The older families stay on the card because turns already recorded
    on them are repriced with it; they are just not advertised."""
    best: Dict[str, tuple] = {}
    for family in MODEL_RATES:
        match = _LINE.match(family)
        if not match:
            continue
        if match["claude"]:
            line, version = f"claude-{match['claude']}", (int(match["cmaj"]), int(match["cmin"] or 0))
        else:
            line, version = f"gpt-{match['gpt']}", (int(match["gmaj"]), int(match["gmin"] or 0))
        if line not in best or version > best[line][0]:
            best[line] = (version, family)
    return sorted(family for _, family in best.values())


def set_learned_rates(entries: Iterable[Mapping[str, Any]]) -> None:
    """Replace the learned overlay. Entries need family, routing, tier,
    effective_from and usd_per_1m (any numeric form); anything malformed is
    dropped rather than allowed to price a turn."""
    global _LEARNED, _LEARNED_FAMILIES
    parsed: List[LearnedRate] = []
    for entry in entries or []:
        try:
            family = str(entry["family"])
            routing = str(entry["routing"])
            tier = str(entry["tier"])
            effective_from = str(entry["effective_from"])
            usd = Decimal(str(entry["usd_per_1m"]))
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
        if tier not in RATE_TIERS or routing not in ("global", "regional") or len(effective_from) != 10 or usd < 0:
            continue
        parsed.append({
            "family": family, "routing": routing, "tier": tier,
            "effective_from": effective_from, "usd_per_1m": usd,
            "source": str(entry.get("source") or "Cost Explorer daily lines"),
        })
    parsed.sort(key=lambda e: (e["effective_from"], e["family"], e["routing"], e["tier"]))
    _LEARNED = parsed
    _LEARNED_FAMILIES = sorted({e["family"] for e in parsed if e["family"] not in MODEL_RATES}, key=len, reverse=True)


def learned_rates() -> List[LearnedRate]:
    """The overlay as loaded, oldest effective date first."""
    return list(_LEARNED)


def known_families() -> List[str]:
    """Every family a rate exists for, longest first so `claude-opus-5-5` cannot
    be claimed by `claude-opus-5`."""
    return sorted(set(MODEL_RATES) | set(_LEARNED_FAMILIES), key=len, reverse=True)


def routing_of(model_id: str) -> str:
    """`global.` bills global-standard; `us.`/`eu.`/`apac.` profiles and bare
    ids bill the invoking region's `standard` tariff."""
    return "global" if model_id.startswith("global.") else "regional"


_PROVIDER_MARKERS = ("anthropic.", "openai.")


def _model_body(model_id: str) -> str:
    """`global.anthropic.claude-sonnet-5` -> `claude-sonnet-5`;
    `anthropic.claude-haiku-4-5-20251001-v1:0` -> `claude-haiku-4-5-20251001-v1:0`;
    `global.openai.gpt-5.6-sol` -> `gpt-5.6-sol`."""
    body = model_id
    for marker in _PROVIDER_MARKERS:
        index = body.find(marker)
        if index >= 0:
            return body[index + len(marker):]
    return body


# `claude-opus-5-5` / `gpt-5.6-sol`, `gpt-6.1-terra`. `gpt-oss-…` has no version
# where this expects one and stays unmatched.
_FAMILY_NAME = re.compile(r"^(claude-[a-z]+-\d{1,2}(?:-\d{1,2})?|gpt-\d{1,2}(?:\.\d{1,2})?-[a-z]+)(?=$|[-:])")


def family_name_of(model_id: Optional[str]) -> Optional[str]:
    """The family a model id *spells*, whether or not any rate exists for it.

    `family_of` answers "which registered tariff prices this"; this answers
    "what would the tariff be called" — so the rate manager can show an
    unregistered model (`global.anthropic.claude-opus-5-5`) as the family an
    admin registers a rate under (`claude-opus-5-5`). Legacy ids that put the
    version before the name (`claude-3-5-sonnet-…`) have no such spelling."""
    if not model_id:
        return None
    match = _FAMILY_NAME.match(_model_body(model_id))
    return match.group(1) if match else None


def long_context_threshold(model_id: Optional[str]) -> Optional[int]:
    """The prompt size above which a call on this model is billed on the long
    card, or None when the model has one card at every length.

    Keyed by the spelled family, not the registered one: the split has to be
    recorded from a family's first turn — before any rate for it exists — or
    the turns that arrive unpriced could never be priced correctly later."""
    family = family_name_of(model_id)
    return LONG_CONTEXT_THRESHOLDS.get(family) if family else None


def family_of(model_id: str) -> Optional[str]:
    """The rate-card family a model id belongs to, or None.

    A family matches when the body *is* the family, or continues with a
    version/date suffix that is not another version digit: `claude-haiku-4-5`
    followed by `-20251001-v1:0` matches; `claude-opus-5` followed by `-5` does
    not — that is `claude-opus-5-5`, a different model with its own tariff.
    """
    body = _model_body(model_id)
    for family in known_families():
        if body == family:
            return family
        if not body.startswith(family):
            continue
        rest = body[len(family):]
        if rest[:1] == ":":
            return family
        if rest[:1] == "-":
            # A date stamp is 8 digits; a version bump is 1-2. Only the stamp
            # (or a `-v1` style suffix) belongs to this family.
            token = rest[1:].split("-", 1)[0].split(":", 1)[0]
            if token.isdigit() and len(token) >= 8:
                return family
            if token.startswith("v") and token[1:].isdigit():
                return family
    return None


def effective_rate(family: str, routing: str, day: Optional[str] = None) -> Optional[ResolvedRate]:
    """The tariff in force for (family, routing) on `day` (`YYYY-MM-DD`), or None.

    The static card is the base — for a family it knows, all four tiers, with
    the regional row derived as global × 1.1 when the Price List has not
    published one. Learned entries whose effective date is on or before `day`
    are laid over it tier by tier, latest date winning. A learned-only family
    has exactly the tiers the bill has shown; nothing is derived for it.

    `day` defaults to "now" — the latest rate — which is right for a turn being
    recorded and wrong for repricing history, so the ledger always passes one.
    """
    day = day or _LATEST_DAY
    usd: Dict[str, Decimal] = {}
    provenance: Dict[str, TierProvenance] = {}
    version = RATE_CARD_VERSION
    source = RATE_SOURCES.get(family, "")
    table = MODEL_RATES.get(family)
    if table is not None:
        if routing in table:
            usd = dict(table[routing])
        else:
            usd = {tier: per_1m * REGIONAL_MULTIPLIER for tier, per_1m in table["global"].items()}
        provenance = {tier: {"source": f"card:{RATE_CARD_VERSION}", "effective_from": None} for tier in usd}
    learned_from: Optional[str] = None
    for entry in _LEARNED:
        if entry["family"] != family or entry["routing"] != routing or entry["effective_from"] > day:
            continue
        # `_LEARNED` is sorted by effective date, so a later entry overrides.
        usd[entry["tier"]] = entry["usd_per_1m"]
        provenance[entry["tier"]] = {"source": entry["source"], "effective_from": entry["effective_from"]}
        learned_from = max(learned_from or "", entry["effective_from"])
        if not source:
            source = entry["source"]
    if not usd:
        return None
    if learned_from:
        version = f"{RATE_CARD_VERSION}+ce:{learned_from}"
    return {
        "family": family,
        "routing": routing,
        "usd_per_1m": usd,
        "version": version,
        "source": source,
        "provenance": provenance,
    }


def resolve_rate(model_id: Optional[str], day: Optional[str] = None) -> Optional[ResolvedRate]:
    """The tariff a model id was billed at on `day`, or None when unregistered.

    `day` is the turn's business date. Left out, it means "now" — see
    `effective_rate` for why the ledger never leaves it out when repricing."""
    if not model_id:
        return None
    family = family_of(model_id)
    if family is None:
        return None
    return effective_rate(family, routing_of(model_id), day)


def cost_micros(counters: Mapping[str, int], rate: ResolvedRate) -> Optional[int]:
    """Integer micro-dollars for the four tiers, rounded half-up at the micro.

    Tokens counted in a `long_*` counter are priced on the long card and the
    rest of the tier on the plain one.

    None — not 0, not a partial sum — when the turn used a tier the rate has no
    figure for: a learned family whose cache tiers the bill has not shown yet
    cannot price a turn that read from cache, a family whose long card is not
    registered cannot price a turn with a long-context call, and a figure
    missing one tier would be a floor presented as a total."""
    usd = _D(0)
    for tier in TIERS:
        total = int(counters.get(TIER_COUNTER[tier]) or 0)
        long_tokens = min(int(counters.get(TIER_COUNTER[f"long_{tier}"]) or 0), total)
        for name, tokens in ((tier, total - long_tokens), (f"long_{tier}", long_tokens)):
            if not tokens:
                continue
            per_1m = rate["usd_per_1m"].get(name)
            if per_1m is None:
                return None
            usd += _D(tokens) * per_1m / _ONE_MILLION_TOKENS
    return int((usd * _MICRO).quantize(_D(1), rounding=ROUND_HALF_UP))
