"""All study observations and identifiers here are fictional."""

import json
from io import StringIO

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from ctxbudgeter import BudgetExceededError, CompilerConfig, ContextPack, TokenCounter
from ctxbudgeter.bio import (
    Claim,
    IntegrityError,
    Ledger,
    Notice,
    Population,
    Protocol,
    ResearchRun,
    compile_scientific,
)
from ctxbudgeter.cli import app


def paper(key="a", **kwargs):
    defaults = dict(
        claim_id=key,
        source_id="10.1234/" + key,
        source_version=1,
        population=Population(age_range=(65, 80), sample_size=240),
        study_design="observational",
        intervention="Y",
        comparator="Z",
        outcome="X",
        result_direction="positive",
        inference="association",
        effect_size="r=0.2",
        uncertainty="wide CI",
        limitations=("short follow-up", "long term unknown"),
        follow_up="6 weeks",
        original="private original " * 200,
    )
    return Claim(**(defaults | kwargs))


def derived(key, *parents, kind="conclusion", **kwargs):
    return Claim(
        claim_id=key,
        source_id="lab/" + key,
        source_version=1,
        kind=kind,
        statement="Synthetic " + key,
        depends_on=parents,
        **kwargs,
    )


def test_safely_compress_and_recover():
    c = paper(protected_fields=("population", "uncertainty", "limitations"), required=True)
    state = Ledger(claims=(c,))
    result = compile_scientific(state, token_budget=2000)
    data = json.loads(result.text)
    for key in (
        "population",
        "study_design",
        "source_id",
        "source_version",
        "inference",
        "uncertainty",
        "effect_size",
        "limitations",
        "follow_up",
        "result_direction",
        "evidence_status",
        "source_integrity",
        "comparator",
        "outcome",
    ):
        assert data[key] == c.model_dump(mode="json", exclude_none=True)[key]
    assert "private" not in result.text
    assert result.used_tokens == TokenCounter().count(result.text)
    assert result.used_tokens < TokenCounter().count(c.original)
    assert state.index()[data["claim_id"]].original == c.original
    assert (
        compile_scientific(state, token_budget=result.used_tokens + 5, reserved_output_tokens=5)
        == result
    )
    with pytest.raises(BudgetExceededError):
        compile_scientific(state, token_budget=result.used_tokens, reserved_output_tokens=1)


@pytest.mark.parametrize(
    "changes",
    [
        {"population": None},
        {"uncertainty": "   "},
        {"source_version": 0},
        {"unexpected": "typo"},
        {"protected_fields": ("method",)},
        {"population": {"age_range": [80, 65]}},
        {"protected_fields": ("result_direction",), "result_direction": "unknown"},
        {"protected_fields": ("age_range",), "population": {"sample_size": 1}},
        {"omission_risk": float("inf")},
        {"routes": ("any",)},
        {"contradicts": ("a",)},
    ],
)
def test_malformed_claims_refused(changes):
    with pytest.raises(ValidationError):
        paper(**changes)


def test_invalid_graph_and_protocol():
    for claims in [
        (paper(), paper()),
        (paper(contradicts=("missing",)),),
        (derived("a", "b"), derived("b", "a")),
        (derived("x", "missing"),),
    ]:
        with pytest.raises(ValueError):
            Ledger(claims=claims)
    with pytest.raises(ValueError):
        Ledger(claims=(paper(),), protocol=Protocol(evidence_fields=("method",)))
    with pytest.raises(ValueError):
        Ledger(claims=(paper(),), protocol=Protocol(required_ids=("unknown",)))


def test_conflict_closure_is_symmetric_transitive_and_all_or_nothing():
    a = paper(comparison_id="group", cohort_id="one")
    b = paper(
        "b",
        comparison_id="group",
        cohort_id="one",
        result_direction="null",
        study_design="RCT",
        method="adjusted",
        contradicts=("c",),
    )
    c = paper("c", population=Population(description="other population"))
    state = Ledger(claims=(a, b, c, derived("d", "c")), protocol=Protocol(required_ids=("d",)))
    result = compile_scientific(state, token_budget=2000)
    assert set(result.included) == set("abcd")
    rows = [json.loads(line) for line in result.text.splitlines()]
    assert rows[1]["conflicting_claims"] == ["a", "c"]
    assert rows[0]["study_design"] != rows[1]["study_design"]
    assert rows[2]["population"]["description"] == "other population"
    assert rows[1]["method"] == "adjusted"
    assert result.shared_cohorts == (("one", ("a", "b")),)
    with pytest.raises(BudgetExceededError):
        compile_scientific(state, token_budget=result.used_tokens - 1)
    optional = Ledger(claims=(a, b, c))
    assert not compile_scientific(optional, token_budget=250).text


def test_graph_holds_and_unaffected_inputs():
    base = Ledger(
        claims=(
            paper(),
            paper("b"),
            derived("h", "a", kind="hypothesis"),
            derived("e", "h", kind="experiment", approach_id="foo"),
            derived("r", "e", kind="result"),
            derived("z", "r", "b"),
        )
    )
    notice = Notice(source_id="https://doi.org/10.1234/A", change="retracted", reference="notice")
    state = base.update(notice)
    assert not base.review_queue()
    tasks = state.review_queue()
    assert [t.claim_id for t in tasks] == ["a", "h", "e", "r", "z"]
    assert tasks[-1].unaffected_inputs == ("b",)
    assert tasks[-1].triggers == (notice,)
    assert tasks[-1].action == "reassess"
    assert state.index()["a"].original == base.index()["a"].original
    assert compile_scientific(state, token_budget=2000).included == ("b",)
    with pytest.raises(IntegrityError):
        compile_scientific(state.append(derived("new", "z", required=True)), token_budget=2000)


def test_version_scoped_update_and_preserved_original():
    old = paper(source_integrity="superseded")
    new = paper("v2", source_id=old.source_id, source_version=2)
    state = Ledger(claims=(old, new, derived("other", "a")))
    assert compile_scientific(state, token_budget=2000).included == ("v2",)
    corrected = state.update(
        Notice(source_id=old.source_id, source_version=2, change="corrected", reference="erratum")
    )
    assert not compile_scientific(corrected, token_budget=2000).text


WATCH = """Record ID,OriginalPaperDOI,RetractionDOI,RetractionNature
11,10.1234/A,unavailable,Retraction
12,unavailable,10.1234/B,Retraction
13,10.1234/C,10.1234/errata,Correction
14,10.1234/A,,Reinstatement
15,10.1234/C,,Expression of concern
"""


def test_watch_matches_original_doi_only_and_is_idempotent():
    state = Ledger(claims=(paper(source_id="doi:10.1234/a"), paper("b"), paper("c")))
    updated = state.import_watch(StringIO(WATCH))
    assert updated == updated.import_watch(StringIO(WATCH))
    assert [n.change for n in updated.notices] == [
        "retracted",
        "corrected",
        "reinstated",
        "concern",
    ]
    assert updated.notices[0].reference.endswith("/11")
    assert compile_scientific(updated, token_budget=2000).included == ("b",)
    for bad in ["bogus", WATCH.replace("Reinstatement", "new type"), WATCH + "1,10.1234/B\n"]:
        with pytest.raises(ValueError):
            state.import_watch(StringIO(bad))


@pytest.mark.parametrize("direction", ["failed", "null", "negative", "rejected"])
def test_negative_memory_prevents_unjustified_retries(direction):
    experiment = derived("e", kind="experiment", approach_id="test")
    result = derived("r", "e", kind="result", result_direction=direction)
    state = Ledger(claims=(experiment, result))
    assert state.negatives("test") == (result,)
    assert state.negatives("other") == ()
    assert not compile_scientific(state, token_budget=1).text
    with pytest.raises(ValueError, match="retry_reason"):
        state.append(derived("again", kind="experiment", approach_id="test"))
    retried = state.append(
        derived("again", kind="experiment", approach_id="test", retry_reason="new dataset")
    )
    assert retried.negatives() == (result,)
    rows = compile_scientific(retried, token_budget=2000).text.splitlines()
    retry = next(json.loads(row) for row in rows if json.loads(row)["claim_id"] == "again")
    assert retry["prior_negative_results"] == ["r"]


@pytest.mark.parametrize("route", ["external", "agent"])
def test_privacy_is_transitive_and_denied_by_default(route):
    private = paper("hidden")
    child = derived("child", "hidden", routes=(route,))
    peer = paper("peer", contradicts=("hidden",), routes=(route,))
    permitted = paper("safe", routes=(route,))
    archive = paper("archive", routes=())
    pii = paper("pii", statement="test@example.org", routes=(route,))
    state = Ledger(claims=(private, child, peer, permitted, archive, pii))
    result = compile_scientific(state, token_budget=3000, route=route)
    assert result.included == ("safe",)
    assert all(
        word not in result.text for word in ("hidden", "private", "test@example.org", "archive")
    )
    assert dict(result.decisions)["pii"] == "scanner_denied"
    assert dict(result.decisions)["child"] == "unavailable_support_or_conflict"
    assert dict(result.decisions)["peer"] == "unavailable_support_or_conflict"
    with pytest.raises(IntegrityError) as exc:
        compile_scientific(
            state.append(derived("required", "child", routes=(route,), required=True)),
            route=route,
            token_budget=3000,
        )
    assert "hidden" not in str(exc.value)


def test_objective_and_budget_selection():
    a = paper(omission_risk=1)
    b = paper("b", omission_risk=5, latency_ms=40)
    budget = compile_scientific(Ledger(claims=(b,)), token_budget=1000).used_tokens
    state = Ledger(claims=(a, b))
    result = compile_scientific(state, token_budget=budget)
    assert result.included == ("b",)
    assert result.omitted_risk == 1 and result.latency_ms == 40
    assert result.objective == budget + 512
    assert dict(result.decisions)["a"] == "budget"
    expensive = Ledger(claims=(a, b), protocol=Protocol(latency_weight=100))
    result = compile_scientific(expensive, token_budget=2000)
    assert result.included == ("a",)
    assert dict(result.decisions)["b"] == "cost_exceeds_benefit"
    with pytest.raises(ValueError):
        compile_scientific(state, token_budget=10, reserved_output_tokens=11)


def test_checkpoint_replays_identically_and_fails_closed():
    run = ResearchRun(
        protocol_version="v1",
        code_version="abcdef",
        datasets=(("data", "v3"),),
        parameters=(("window", "5"),),
        seed=7,
    )
    state = Ledger(claims=(paper(), paper("b", result_direction="null")), run=run).import_watch(
        StringIO(WATCH)
    )
    data = state.checkpoint()
    restored = Ledger.restore(data)
    assert restored == state
    assert restored.checkpoint() == data
    assert restored.run == run
    assert restored.negatives() == state.negatives()
    assert restored.review_queue() == state.review_queue()
    assert compile_scientific(restored, token_budget=1000) == compile_scientific(
        state, token_budget=1000
    )
    with pytest.raises(ValueError, match="checksum"):
        Ledger.restore(data.replace("private", "edited"))
    with pytest.raises(ValueError):
        Ledger.restore(data.replace("ctxbio/1", "ctxbio/2"))
    with pytest.raises(ValueError):
        Ledger(claims=()).checkpoint()


@pytest.mark.asyncio
async def test_pack_never_truncates_an_atomic_bundle():
    result = compile_scientific(Ledger(claims=(paper(),)), token_budget=1000)
    pack = ContextPack(model="claude-sonnet-4.6", token_budget=1000, reserved_output_tokens=0)
    pack.add_item(result.as_item())
    assert pack.compile().prompt == result.text
    small = ContextPack(model="claude-sonnet-4.6", token_budget=40, reserved_output_tokens=0)
    small.set_config(CompilerConfig(allow_truncation=True))
    small.add_item(result.as_item())
    with pytest.raises(BudgetExceededError, match="atomic"):
        small.compile()
    with pytest.raises(BudgetExceededError, match="atomic"):
        await small.acompile()


def test_cli_no_private_audit_or_error_payload(tmp_path):
    path = tmp_path / "ledger.json"
    path.write_text(Ledger(claims=(paper(), paper("b"))).model_dump_json(), encoding="utf8")
    watch = tmp_path / "watch.csv"
    watch.write_text(WATCH, encoding="utf8")
    args = ["bio-compile", str(path), "--budget", "2000", "--watch", str(watch)]
    runner = CliRunner()
    out = runner.invoke(app, args)
    assert out.exit_code == 0
    assert json.loads(out.stdout)["claim_id"] == "b"
    assert "private" not in out.output
    assert runner.invoke(app, [*args, "--route", "agent"]).stdout == ""
    assert runner.invoke(app, [*args, "--route", "unknown"]).exit_code == 2
    path.write_text('{"private":"sensitive"}', encoding="utf8")
    err = runner.invoke(app, args)
    assert err.exit_code == 2 and "sensitive" not in err.output


def test_seven_day_replay_and_late_retraction():
    run = ResearchRun(protocol_version="study-1", code_version="rev-1")
    state = Ledger(claims=(paper(), paper("replication")), run=run)
    for day in range(1, 8):
        parent = "a" if day == 1 else f"day-{day - 1}"
        state = state.append(derived(f"day-{day}", parent, "replication"))
        for budget in (80, 300, 800, 3000):
            result = compile_scientific(state, token_budget=budget)
            assert TokenCounter().count(result.text) <= budget
            for key in result.included:
                assert set(state.index()[key].depends_on).issubset(result.included)
        state = Ledger.restore(state.checkpoint())
    after = state.import_watch(StringIO(WATCH))
    assert len(after.review_queue()) == 8
    assert compile_scientific(after, token_budget=5000).included == ("replication",)
    assert after.index()["a"].original == paper().original


def test_recount_rolls_back_whole_optional_bundle(monkeypatch):
    # A deliberately non-additive tokenizer exercises the final safety check.
    def count(self, text):
        return 1000 if "\n" in text.rstrip() else 10

    monkeypatch.setattr(TokenCounter, "count", count)
    state = Ledger(claims=(paper(required=True), paper("b", contradicts=("c",)), paper("c")))
    result = compile_scientific(state, token_budget=50)
    assert result.included == ("a",)
    assert dict(result.decisions) == {"a": "required", "b": "budget", "c": "budget"}


def test_installed_review_workflow(tmp_path):
    import os

    from ctxbudgeter.bio import example_ledger, load_ledger

    runner = CliRunner()
    clean = runner.invoke(app, ["bio-example"])
    assert clean.exit_code == 0
    path = tmp_path / "demo.json"
    path.write_text(clean.stdout, encoding="utf-8-sig")
    assert load_ledger(path) == example_ledger()
    review = runner.invoke(app, ["bio-review", str(path), "--fail-on-hold"])
    assert review.exit_code == 0 and json.loads(review.stdout)["pending"] == 0
    after = runner.invoke(app, ["bio-example", "--retracted"])
    path.write_text(after.stdout, encoding="utf-8")
    snapshot = tmp_path / "checkpoint.json"
    args = ["bio-review", str(path), "--fail-on-hold", "--save", str(snapshot)]
    result = runner.invoke(app, args)
    assert result.exit_code == 3
    report = json.loads(result.stdout)
    assert report["pending"] == 3
    assert report["negative_results"] == ["secondary"]
    assert report["review_queue"][-1]["unaffected_inputs"] == ["independent"]
    assert "archived source" not in result.stdout
    assert load_ledger(snapshot) == example_ledger(retracted=True)
    if os.name == "posix":
        assert snapshot.stat().st_mode & 0o077 == 0
    compiled = runner.invoke(app, ["bio-compile", str(snapshot), "-b", "2000"])
    assert json.loads(compiled.stdout)["claim_id"] == "independent"
    assert runner.invoke(app, args).exit_code == 2
    assert load_ledger(snapshot) == example_ledger(retracted=True)


def test_review_saves_watch_and_refuses_tampered_checkpoint(tmp_path):
    from ctxbudgeter.bio import example_ledger, load_ledger

    runner = CliRunner()
    path, watch, snapshot = (tmp_path / name for name in ("a.json", "notice.csv", "out.json"))
    path.write_text(example_ledger().model_dump_json(), encoding="utf-8")
    watch.write_text(
        "OriginalPaperDOI,RetractionNature\n10.0000/ctxbio-demo,Correction\n", encoding="utf-8-sig"
    )
    result = runner.invoke(
        app, ["bio-review", str(path), "--watch", str(watch), "--save", str(snapshot)]
    )
    assert result.exit_code == 0
    assert load_ledger(snapshot).notices[0].change == "corrected"
    assert not load_ledger(path).notices
    snapshot.write_text(
        snapshot.read_text(encoding="utf8").replace("corrected", "retracted"), encoding="utf8"
    )
    for args in [["bio-review", str(snapshot)], ["bio-compile", str(snapshot), "-b", "2000"]]:
        err = runner.invoke(app, args)
        assert err.exit_code == 2 and "fictional" not in err.output.lower()
