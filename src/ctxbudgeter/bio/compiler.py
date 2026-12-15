"""Constraint-first selection of complete, route-authorized evidence bundles."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass

from pydantic import StrictInt

from ..compiler import BudgetExceededError
from ..item import ContextItem
from ..scanner import ContextScanner
from ..tokenizer import TokenCounter
from .ledger import Ledger
from .schema import Claim, Record, Route


class IntegrityError(ValueError):
    """Mandatory evidence is unavailable or cannot be routed intact."""


class Compilation(Record):
    """Only text (or as_item) is for the destination. The audit stays local."""

    text: str
    used_tokens: int
    tokenizer_backend: str
    route: Route
    included: tuple[str, ...]
    decisions: tuple[tuple[str, str], ...]
    shared_cohorts: tuple[tuple[str, tuple[str, ...]], ...]
    omitted_risk: float
    latency_ms: float
    objective: float

    def as_item(self, name: str = "ctxbio") -> ContextItem:
        """Pass the complete bundle to a ContextPack as a single required item."""
        if not self.text:
            raise IntegrityError("no evidence selected")
        return ContextItem(
            name=name,
            content=self.text,
            kind="data",
            required=True,
            compressible=False,
            sensitivity="internal",
            source="ctxbio",
            priority=100,
            freshness=1.0,
            relevance=1.0,
            cache_policy="dynamic",
            metadata={"ctxbudgeter.atomic": True, "route": self.route},
        )


class _Request(Record):
    route: Route
    budget: StrictInt
    reserved: StrictInt


def _peers(index: dict[str, Claim], held: set[str]) -> dict[str, set[str]]:
    """Symmetric links among live claims. Only the curator defines comparability."""
    peers: dict[str, set[str]] = defaultdict(set)
    comparisons: dict[str, list[Claim]] = defaultdict(list)
    for key, c in index.items():
        if key in held:
            continue
        for peer in c.contradicts:
            if peer not in held:
                peers[key].add(peer)
                peers[peer].add(key)
        if c.comparison_id and c.result_direction in {"positive", "negative", "null", "mixed"}:
            for other in comparisons[c.comparison_id]:
                if c.result_direction != other.result_direction:
                    peers[key].add(other.claim_id)
                    peers[other.claim_id].add(key)
            comparisons[c.comparison_id].append(c)
    return peers


# Only scientific fields can reach the destination. New local fields stay private by default.
_FIELDS = {
    "claim_id",
    "source_id",
    "source_version",
    "kind",
    "statement",
    "population",
    "study_design",
    "intervention",
    "comparator",
    "outcome",
    "result_direction",
    "inference",
    "effect_size",
    "uncertainty",
    "limitations",
    "follow_up",
    "method",
    "evidence_status",
    "source_integrity",
    "cohort_id",
    "depends_on",
    "comparison_id",
    "approach_id",
    "retry_reason",
}


def _render(c: Claim, peers: set[str], history: tuple[str, ...]) -> str:
    row = c.model_dump(mode="json", include=_FIELDS, exclude_none=True)
    if peers:
        row["conflicting_claims"] = sorted(peers)
    if history:
        row["prior_negative_results"] = history
    if c.cohort_id:
        row["independence"] = "do not count matching cohort IDs independently"
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _closure(roots: set[str], links: dict[str, set[str]]) -> set[str]:
    pending = list(roots)
    result = set()
    while pending:
        key = pending.pop()
        if key not in result:
            result.add(key)
            pending.extend(links[key])
    return result


@dataclass(frozen=True)
class _Candidate:
    root: str
    bundle: set[str]
    density: float


def compile_scientific(
    ledger: Ledger,
    *,
    token_budget: int,
    reserved_output_tokens: int = 0,
    model: str = "claude-sonnet-4.6",
    route: Route = "local",
) -> Compilation:
    """Compile JSON Lines for one destination. Refuse unsafe mandatory compression."""
    request = _Request(route=route, budget=token_budget, reserved=reserved_output_tokens)
    if request.budget <= 0 or not 0 <= request.reserved <= request.budget:
        raise ValueError("invalid token budget or output reserve")
    available = request.budget - request.reserved
    state = Ledger.model_validate(ledger)
    index = state.index()
    order = state.order()
    held = {task.claim_id for task in state.review_queue()}
    peers = _peers(index, held)
    history = {
        k: tuple(i for i in ids if i not in held) for k, ids in state.retry_history().items()
    }
    links = {k: peers[k].union(c.depends_on, history.get(k, ())) for k, c in index.items()}
    counter = TokenCounter(model)
    scanner = ContextScanner()
    protocol = state.protocol
    required = set(protocol.required_ids)
    reasons: dict[str, str] = {}
    lines: dict[str, str] = {}
    for key, claim in index.items():
        if claim.required:
            required.add(key)
        if key in held:
            reasons[key] = "pending_review"
        elif request.route not in claim.routes:
            reasons[key] = "route_denied"
        else:
            line = _render(claim, peers[key], history.get(key, ()))
            if scanner.scan(line).findings:
                reasons[key] = "scanner_denied"
            else:
                lines[key] = line

    def render(keys: set[str]) -> str:
        return "\n".join(lines[k] for k in order if k in keys)

    selected = _closure(required, links)
    if not selected.issubset(lines):
        raise IntegrityError("mandatory evidence bundle unavailable for this route")
    text = render(selected)
    used = counter.count(text)
    if used > available:
        raise BudgetExceededError(f"mandatory evidence needs {used} tokens, {available} available")
    for key in selected:
        reasons[key] = "required" if key in required else "required_support_or_conflict"

    # Tokenizing the whole prompt for every candidate is quadratic even for
    # independent papers. Estimate marginal cost once per JSON line instead.
    costs = {k: counter.count(v + "\n") for k, v in lines.items()}

    def benefit(keys: set[str]) -> float:
        return sum(
            protocol.risk_weight * index[k].omission_risk
            - protocol.latency_weight * index[k].latency_ms
            for k in sorted(keys)
        )

    candidates = []
    for key in order:
        if key in reasons:
            continue
        bundle = _closure({key}, links) - selected
        if not bundle.issubset(lines):
            reasons[key] = "unavailable_support_or_conflict"
            continue
        density = benefit(bundle) / max(1, sum(costs[k] for k in bundle))
        candidates.append(_Candidate(key, bundle, density))

    accepted: list[set[str]] = []
    estimated = used
    for candidate in sorted(candidates, key=lambda c: (-c.density, c.root)):
        if candidate.root in selected:
            continue
        new = candidate.bundle - selected
        cost = sum(costs[k] for k in new)
        if not selected and len(new) == 1:
            cost = counter.count(lines[candidate.root])
        if estimated + cost > available:
            reasons[candidate.root] = "budget"
        elif benefit(new) <= cost:
            reasons[candidate.root] = "cost_exceeds_benefit"
        else:
            selected.update(new)
            accepted.append(new)
            estimated += cost
            for key in new:
                reasons[key] = "risk_selected" if key == candidate.root else "support_or_conflict"

    # Token boundaries can change across lines. Roll back whole additions
    # in reverse order so every remaining dependency and conflict is intact.
    text = render(selected)
    used = counter.count(text)
    while used > available and accepted:
        removed = accepted.pop()
        selected.difference_update(removed)
        for key in removed:
            reasons[key] = "budget"
        text = render(selected)
        used = counter.count(text)

    cohorts: dict[str, list[str]] = defaultdict(list)
    for key in order:
        cohort = index[key].cohort_id
        if key in selected and cohort:
            cohorts[cohort].append(key)
    risk = sum(c.omission_risk for k, c in index.items() if k not in selected)
    latency = sum(c.latency_ms for k, c in index.items() if k in selected)
    return Compilation(
        text=text,
        used_tokens=used,
        tokenizer_backend=counter.backend,
        route=request.route,
        included=tuple(k for k in order if k in selected),
        decisions=tuple((k, reasons[k]) for k in order),
        shared_cohorts=tuple((k, tuple(v)) for k, v in cohorts.items() if len(v) > 1),
        omitted_risk=risk,
        latency_ms=latency,
        objective=used + protocol.risk_weight * risk + protocol.latency_weight * latency,
    )
