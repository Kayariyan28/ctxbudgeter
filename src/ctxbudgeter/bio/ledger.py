"""Append-only research snapshots and dependency-aware reassessment."""

from __future__ import annotations

import csv
import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable
from graphlib import TopologicalSorter
from typing import Literal

from pydantic import model_validator

from .schema import Change, Claim, Notice, Protocol, Record, ResearchRun, Text


def _source(value: str) -> str:
    """Treat DOI URLs, doi: prefixes and bare DOI names as aliases."""
    name = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I)
    return name.casefold() if name.startswith("10.") and "/" in name else value


class ReviewTask(Record):
    """Local review queue entry. Unaffected dependencies may still need appraisal."""

    claim_id: str
    triggers: tuple[Notice, ...]
    unaffected_inputs: tuple[str, ...]
    action: Literal["check_source", "reassess"]


class Ledger(Record):
    """Validated research state. Each edit returns a new snapshot."""

    claims: tuple[Claim, ...]
    notices: tuple[Notice, ...] = ()
    protocol: Protocol = Protocol()
    run: ResearchRun | None = None

    @model_validator(mode="after")
    def validate_graph(self) -> Ledger:
        index = self.index()
        if len(index) != len(self.claims):
            raise ValueError("duplicate claim ID")
        if set(self.protocol.required_ids).difference(index):
            raise ValueError("unknown protocol reference")
        for claim in self.claims:
            if set(claim.depends_on + claim.contradicts).difference(index):
                raise ValueError("unknown research reference")
            if claim.kind == "evidence":
                claim.require_fields(self.protocol.evidence_fields)
        for key in self.retry_history():
            if not index[key].retry_reason:
                raise ValueError("repeating an unsuccessful approach requires a retry_reason")
        # Detect cycles without recursion, even for long-running investigations.
        self.order()
        return self

    def index(self) -> dict[str, Claim]:
        """Resolve local audit references, including suspended and private records."""
        return {c.claim_id: c for c in self.claims}

    def order(self) -> tuple[str, ...]:
        """Return a stable dependency-first order."""
        return tuple(
            TopologicalSorter({c.claim_id: c.depends_on for c in self.claims}).static_order()
        )

    @staticmethod
    def _approaches(claim: Claim, index: dict[str, Claim]) -> set[str]:
        keys = {claim.approach_id} if claim.approach_id else set()
        if claim.kind == "result":
            for parent in claim.depends_on:
                experiment = index[parent]
                if experiment.kind == "experiment" and experiment.approach_id:
                    keys.add(experiment.approach_id)
        return keys

    def retry_history(self) -> dict[str, tuple[str, ...]]:
        """Link retries to prior negative outcomes in ledger ingestion order."""
        index = self.index()
        history: dict[str, list[str]] = defaultdict(list)
        retries = {}
        for claim in self.claims:
            if claim.kind == "experiment" and claim.approach_id in history:
                retries[claim.claim_id] = tuple(history[claim.approach_id])
            if claim.negative:
                for approach in self._approaches(claim, index):
                    history[approach].append(claim.claim_id)
        return retries

    def negatives(self, approach_id: str | None = None) -> tuple[Claim, ...]:
        """Recall original null, negative, failed or rejected records locally."""
        index = self.index()
        return tuple(
            c
            for c in self.claims
            if c.negative and (approach_id is None or approach_id in self._approaches(c, index))
        )

    def append(self, *claims: Claim) -> Ledger:
        """Record new observations without rewriting previous evidence."""
        return Ledger(
            claims=self.claims + claims, notices=self.notices, protocol=self.protocol, run=self.run
        )

    def update(self, *notices: Notice) -> Ledger:
        """Accumulate holds idempotently. No notice automatically clears a hold."""
        return Ledger(
            claims=self.claims,
            notices=tuple(dict.fromkeys((*self.notices, *notices))),
            protocol=self.protocol,
            run=self.run,
        )

    def review_queue(self) -> tuple[ReviewTask, ...]:
        """Propagate all applicable notices through dependency edges, never conflict edges."""
        index = self.index()
        by_source: dict[str, list[Notice]] = defaultdict(list)
        for notice in self.notices:
            by_source[_source(notice.source_id)].append(notice)
        for c in self.claims:
            if c.source_integrity != "current":
                by_source[_source(c.source_id)].append(
                    Notice(
                        source_id=c.source_id,
                        source_version=c.source_version,
                        change=c.source_integrity,
                        reference=c.claim_id,
                    )
                )
        tasks: dict[str, ReviewTask] = {}
        for key in self.order():
            claim = index[key]
            direct = [
                n
                for n in by_source[_source(claim.source_id)]
                if n.source_version in (None, claim.source_version)
            ]
            upstream = [n for p in claim.depends_on if p in tasks for n in tasks[p].triggers]
            if direct or upstream:
                tasks[key] = ReviewTask(
                    claim_id=key,
                    triggers=tuple(dict.fromkeys(direct + upstream)),
                    unaffected_inputs=tuple(p for p in claim.depends_on if p not in tasks),
                    action="check_source" if direct else "reassess",
                )
        return tuple(tasks.values())

    def import_watch(self, lines: Iterable[str]) -> Ledger:
        """Stream a local Crossref Retraction Watch CSV and match original paper DOIs."""
        kinds: dict[str, Change] = {
            "retraction": "retracted",
            "correction": "corrected",
            "expression of concern": "concern",
            "reinstatement": "reinstated",
        }
        reader = csv.DictReader(lines, strict=True)
        if not {"OriginalPaperDOI", "RetractionNature"}.issubset(reader.fieldnames or ()):
            raise ValueError("missing Retraction Watch columns")
        known = {_source(c.source_id) for c in self.claims}
        changes = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("malformed Retraction Watch row")
            doi = _source(row["OriginalPaperDOI"].strip())
            if not doi.startswith("10.") or "/" not in doi or doi not in known:
                continue
            kind = kinds.get(row["RetractionNature"].strip().casefold())
            if kind is None:
                raise ValueError("unrecognized Retraction Watch notice")
            ref = row.get("RetractionDOI", "").strip()
            if not ref or ref.casefold() == "unavailable":
                ref = row.get("Record ID", "").strip() or row.get("RecordID", "").strip() or doi
            changes.append(Notice(source_id=doi, change=kind, reference=f"Retraction Watch/{ref}"))
        return self.update(*changes)

    def checkpoint(self) -> str:
        """Return private JSON for trusted storage only. Includes unfiltered originals."""
        if self.run is None:
            raise ValueError("a checkpoint requires research run metadata")
        payload = self.model_dump_json()
        return _Checkpoint(
            format="ctxbio/1", payload=payload, sha256=_digest(payload)
        ).model_dump_json()

    @classmethod
    def restore(cls, data: str) -> Ledger:
        """Verify the checksum and revalidate the complete graph before resuming."""
        envelope = _Checkpoint.model_validate_json(data)
        if _digest(envelope.payload) != envelope.sha256:
            raise ValueError("checkpoint checksum mismatch")
        state = cls.model_validate_json(envelope.payload)
        if state.run is None:
            raise ValueError("checkpoint missing run metadata")
        return state


def _digest(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class _Checkpoint(Record):
    format: Literal["ctxbio/1"]
    payload: Text
    sha256: Text
