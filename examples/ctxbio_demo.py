"""Run with python examples/ctxbio_demo.py. All study data are fictional."""

from io import StringIO

from ctxbudgeter import ContextPack
from ctxbudgeter.bio import Ledger, compile_scientific, example_ledger


def main() -> None:
    """Demonstrate agent handoff, local persistence and a later retraction."""
    ledger = example_ledger()
    compiled = compile_scientific(ledger, token_budget=2000, route="agent")
    pack = ContextPack(model="claude-sonnet-4.6", token_budget=2000, reserved_output_tokens=300)
    pack.add_item(compiled.as_item())
    assert pack.compile().prompt == compiled.text
    print("Agent received", compiled.included)
    print("Shared participants", compiled.shared_cohorts)
    print("Negative history", [claim.claim_id for claim in ledger.negatives()])

    # Simulate restoring local state after a handoff and refreshing a notice feed.
    resumed = Ledger.restore(ledger.checkpoint())
    notices = StringIO(
        "Record ID,OriginalPaperDOI,RetractionNature\n"
        "1,https://doi.org/10.0000/CTXBIO-DEMO,Retraction\n"
    )
    revised = resumed.import_watch(notices)
    for task in revised.review_queue():
        print(task.action, task.claim_id, "unaffected inputs", task.unaffected_inputs)
    result = compile_scientific(revised, token_budget=2000)
    print("Available after review holds", result.included)
    assert result.included == ("independent",)
    assert revised.index()["trial"].original == ledger.index()["trial"].original


if __name__ == "__main__":
    main()
