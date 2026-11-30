"""What to change in the simulation input so every criterion can be assessed.

HIVE does not edit the model. This module turns the gaps of one analysed run
into a short list of keyword changes for the user:

* outputs saved too rarely for their filter class (from :mod:`sampling`,
  SAE J211-1: at least 10 samples per CFC hertz, e.g. CFC 1000 -> 0.1 ms);
* outputs or entities that are missing, taken from the "not evaluated"
  statuses whose reason names the ``*DATABASE_...`` card to add.
"""

import re
from dataclasses import dataclass
from typing import Dict, List

from restraint_system_analysis import sampling

#: A keyword card named in a status reason, e.g. ``*DATABASE_SECFORC``.
_CARD = re.compile(r"\*[A-Z][A-Z_]+")
#: Reasons without a card name -> the card that provides the missing data.
_REASON_CARDS = (
    ("history node", "*DATABASE_HISTORY_NODE"),
    ("history beam set", "*DATABASE_HISTORY_BEAM_SET"),
    ("d3plot", "*DATABASE_BINARY_D3PLOT"),
)


@dataclass(frozen=True)
class Fix:
    """One change of the simulation input."""

    keyword: str
    change: str
    needed_for: str


def fixes(status: dict) -> List[Fix]:
    """Keyword changes that would make the missing or not valid values available."""
    out: List[Fix] = []

    # Output intervals: one fix per output, with the strictest interval needed.
    by_output: Dict[str, List[sampling.Problem]] = {}
    for problem in sampling.problems(status):
        by_output.setdefault(problem.check.output, []).append(problem)
    for output, problems in by_output.items():
        limit = min(p.limit_ms for p in problems)
        names = ", ".join(dict.fromkeys(p.check.name for p in problems))
        out.append(Fix(sampling.OUTPUT_CARD[output],
                       f"set DT to {limit:.2g} ms or less (now {problems[0].period_ms:.3g} ms)",
                       names))

    # Missing outputs or entities named in the statuses.
    seen = {fix.keyword for fix in out}
    grouped: Dict[str, List[str]] = {}
    reasons: Dict[str, str] = {}
    for row in status.get("statuses", []):
        if row.get("available"):
            continue
        reason = row.get("missing_reason", "")
        cards = _CARD.findall(reason)
        if not cards:
            cards = [card for text, card in _REASON_CARDS if text in reason.lower()]
        for card in cards:
            if card in seen:
                continue
            grouped.setdefault(card, []).append(row.get("name", ""))
            reasons.setdefault(card, reason)
    for card, names in grouped.items():
        out.append(Fix(card, _short(reasons[card]), ", ".join(dict.fromkeys(names))))
    return out


def _short(reason: str) -> str:
    """The reason without a leading 'not found' style prefix, kept short."""
    text = reason.strip().rstrip(".")
    return text if len(text) <= 160 else text[:157] + "..."


__all__ = ["Fix", "fixes"]
