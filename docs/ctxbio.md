# CTXBio · Scientific context integrity

> **New projects should start at [Kayariyan28/ctxbio](https://github.com/Kayariyan28/ctxbio).**
> CTXBio has its own Python package, CLI, [demo](https://github.com/Kayariyan28/ctxbio#run-the-demo)
> and [technical whitepaper](https://github.com/Kayariyan28/ctxbio/blob/main/docs/whitepaper.md).
> This guide documents the original CTXBudgeter preview for reproducibility.
> [Migration notes](https://github.com/Kayariyan28/ctxbio/blob/main/CHANGELOG.md) cover the new import path and guarded pack integration.

**CTXBio helps research agents remember what a study actually showed, who it studied
and when its findings need another look.** Use it when a review spans many model calls,
when someone needs to repeat an analysis or when the next agent has a smaller context window.

[Try the example](#try-a-fictional-investigation) · [Follow a retraction](#how-a-notice-propagates) · [Python API](#use-in-an-agent-loop) · [Budget rules](#allocate-context) · [Checkpoints](#refresh-sources-and-resume-safely) · [Evaluation](#research-rationale-and-evaluation)

## What CTXBio protects

Imagine handing off a week of research. Your agent has room for one short note.
In the fictional trial below, a summary like *“Y improves X”* loses the age range,
follow-up and uncertainty. A useful handoff would read more like this.

> The trial reported a two-point improvement in X after six weeks among 240 adults
> aged 65–80. The confidence interval was wide. An adjusted analysis of the same
> participants found no difference. The long-term effect is unknown.

That paragraph illustrates the meaning to preserve. CTXBio sends structured records,
one JSON object per line, so another program can check the fields directly.

| Research problem | What you provide | What CTXBio does |
|---|---|---|
| A short summary loses the study population or effect size | Study details, protected fields and required claim IDs | Keeps supplied scientific fields together. Refuses a required group that cannot fit. |
| A conclusion loses its sources | Versioned source IDs and `depends_on` links | Traces the path from evidence through hypotheses, experiments and results to conclusions. |
| A source changes | A notice or local Retraction Watch CSV | Holds the affected records for review and lists the inputs that remain unaffected. |
| An agent repeats an unsuccessful approach | A stable `approach_id` and recorded outcomes | Recalls prior negative findings and requires a reason to retry the same approach. |
| Reports disagree or reuse participants | Comparison groups, conflict links and cohort IDs | Keeps linked conflicting results together and flags shared cohorts. |
| A handoff could expose restricted data | The destinations allowed for each record | Checks permissions and scans the selected fields. Original text stays in the local ledger. |
| Another researcher needs to resume the work | Protocol, code and data versions, parameters and seed | Saves a checkpoint with the evidence history and checks its integrity on restore. |

### Where it fits

A **ledger** is your local collection of findings and the links between them. For each
model call, the **compiler** selects a set of whole records for the requested destination
and token budget. You can send that text directly or add it to a `ContextPack` as one
required item. The ledger stays available for the next call, even when a record is omitted.

If you already use CTXBudgeter for general prompts, tools or memory, keep your current
setup. Opt into `ctxbudgeter.bio` when you have structured research records to manage.
Your application still extracts claims, verifies the science, authorizes recipients and
refreshes the source feed. CTXBio cannot infer missing study details or validate a clinical decision.

## Try a fictional investigation

The [0.5 preview](https://github.com/Kayariyan28/ctxbudgeter/pull/19) is available from GitHub. Run the following in a
fresh virtual environment with Python 3.10+ and Git. Use an empty directory so shell
redirection cannot replace an existing study file. The example is synthetic and needs no
model credentials. If you already checked out the preview code, you can use
`python -m pip install .` for the first step.

```bash
python -m pip install "ctxbudgeter @ git+https://github.com/Kayariyan28/ctxbudgeter.git@5ad0530e8089055869e529be79ec4436dc5948eb"
ctxbudgeter bio-example > study.json
ctxbudgeter bio-compile study.json --budget 2000 --reserve 300 --route agent
ctxbudgeter bio-example --retracted > updated.json
ctxbudgeter bio-review updated.json --save day-7.json
ctxbudgeter bio-compile day-7.json --budget 2000 --reserve 300 --route agent
```

The first compile returns three records. The second returns just the independent observation.
The private report identifies the source to check, two downstream records to reassess and
the remaining unaffected input. Look for `"pending": 3` in the review and
`"claim_id":"independent"` in the final output. The checkpoint still contains all four
original records. Only three were authorized for the agent before the notice.

The [example ledger](https://github.com/Kayariyan28/ctxbudgeter/blob/5ad0530e8089055869e529be79ec4436dc5948eb/src/ctxbudgeter/bio/example.json) contains a trial, a secondary analysis of the same participants, a separate observational study and a local synthesis. The [demo](https://github.com/Kayariyan28/ctxbudgeter/blob/5ad0530e8089055869e529be79ec4436dc5948eb/examples/ctxbio_demo.py) restores a checkpoint, applies a synthetic retraction and prints the review queue.

| Record | Agent handoff before update | Local use after update |
|---|---|---|
| Trial, ages 65–80 | Included with follow-up and uncertainty | Check source |
| Secondary null analysis | Included with the trial, marked as sharing its cohort | Reassess because it used the trial |
| Observational study, ages 40–60 | Included as an association | Still available |
| Synthesis | Local only | Reassess with the unaffected input identified |

## How a notice propagates

```mermaid
flowchart LR
    N[Retraction notice] --> A[Trial]
    A --> B[Secondary analysis]
    A --> D[Synthesis]
    B --> D
    C[Independent observation] --> D
    classDef hold fill:#fce6d7,stroke:#9c3406,color:#532207
    classDef available fill:#e1f5e7,stroke:#237341,color:#0c4424
    class A,B,D hold
    class C available
```

Arrows show where the evidence was used. A hold travels downstream. It does not flow
backward through the synthesis to the independent observation.

| Operation | Python API | CLI and output |
|---|---|---|
| Load a fixture | `example_ledger(retracted=True)` | `bio-example --retracted` writes fictional JSON |
| Open ledger or checkpoint | `load_ledger(path, watch=csv_path)` | `bio-review` and `bio-compile` accept `--watch` |
| Inspect holds | `state.review_queue()` | `bio-review FILE` prints private JSON including negative result IDs |
| Save a snapshot | `save_checkpoint(state, path)` | `bio-review FILE --save NEW_PATH` refuses to overwrite files |
| Prepare model input | `compile_scientific(state, token_budget=2000)` | `bio-compile FILE -b 2000` writes only authorized JSON Lines |

A successful command exits with code 0. An empty optional selection produces empty stdout.
A refused mandatory bundle or invalid input exits with code 2. For a pipeline gate,
`ctxbudgeter bio-review day-7.json --fail-on-hold` exits with code 3 if any review task
remains, after writing the report and any requested checkpoint. Keep these logs private.
The checkpoint file requests owner-only permissions on POSIX. Use access-controlled
directories on all platforms.

## Use in an agent loop

### Start with your own evidence

This self-contained example builds one fictional record. The compiler must keep it
intact because the record is required. Reduce the budget to 10 to see the refusal.

```python
from ctxbudgeter.bio import Claim, Ledger, Population, compile_scientific

finding = Claim(
    claim_id="obs-1", source_id="fictional-study", source_version=1,
    population=Population(age_range=(40, 60), sample_size=90),
    study_design="observational", outcome="X", intervention="Y",
    inference="association", result_direction="positive", effect_size="r=0.1",
    uncertainty="low precision", limitations=("possible confounding",),
    protected_fields=("age_range", "inference", "effect_size", "limitations"),
    required=True, routes=("local",),
)
local = compile_scientific(Ledger(claims=(finding,)), token_budget=500, route="local")
assert local.included == ("obs-1",)
print(local.text)
```

### Add the bundled investigation to a ContextPack

```python
from ctxbudgeter import ContextPack
from ctxbudgeter.bio import compile_scientific, example_ledger

state = example_ledger()
selection = compile_scientific(state, model="gpt-4.1", token_budget=2000,
                               reserved_output_tokens=300, route="agent")
pack = ContextPack(model="gpt-4.1", token_budget=2000, reserved_output_tokens=300)
pack.add_item(selection.as_item())
assert pack.compile().prompt == selection.text
```

Compile again for every destination, after any change to the ledger, and before reusing a cached context. Replace previous excerpts in the host's active context and caches. CTXBio cannot revoke a copy that has already left the compiler. Keep the ledger and local audit outside any free-form summarization loop. For a live runtime, build the evidence block fresh for the next call.

### Represent the science

- Use a unique immutable `claim_id` per revision. Record `source_id` and a positive `source_version`. Use the original paper DOI as the source ID for automatic matching. Each evidence record requires population information, design, outcome and uncertainty. Mark unreported details explicitly in your inputs. An empty limitations list makes no claim about the absence of limitations.
- Use `protected_fields` for additional mandatory values on a claim or `Protocol.evidence_fields` for all evidence. For example, require age range, sample size, inference, effect size, follow-up and limitations when the protocol depends on them. Values such as `unknown` for direction or `unspecified` for inference fail if explicitly protected. All supplied scientific fields survive selection. The full `original` stays local.
- Record hypotheses, experiments, results and conclusions as distinct nodes with statements. Results and conclusions need upstream IDs in `depends_on`. The graph rejects unknown references, duplicate IDs and dependency cycles.
- Assign a shared `cohort_id` when participant reuse is known. The output warns against counting those records independently. The local audit groups selected IDs by repeated cohort. CTXBio neither infers overlap from text nor calculates pooled effects.
- Connect conflicting findings with `contradicts` in either direction. Assign the same `comparison_id` only to results that merit joint interpretation. Different positive, negative, mixed or null directions in that group trigger joint selection. This is a conservative display rule. A null and a positive estimate may be statistically compatible.
- Append records in the order learned with `state = state.append(claim)`. Give every experiment a stable `approach_id`. A later experiment using the same ID after a failed, null, negative or rejected finding needs a nonempty `retry_reason`. Results inherit approach IDs from their directly linked experiments. Use `state.negatives(approach_id)` for local history. An included retry brings prior live negative findings with it. Rejected records describe history and retain their status.

### Allocate context

1. Mark notice-affected claims and their descendants as pending review. Apply per-record destination permissions and scan the projected text with the existing ContextScanner. Any detection blocks that row, avoiding partial redaction of scientific values.
2. Start with `required=True` records and `Protocol.required_ids`. Recursively include dependencies, live conflict peers and prior live negative results for retries. If any mandatory member is unavailable, raise `IntegrityError`. If the resulting text cannot fit after the output reserve, raise `BudgetExceededError`.
3. For optional bundles, rank estimated benefit per token, breaking ties by claim ID. A bundle's benefit is the weighted omission risk avoided minus the weighted estimated latency. Charge shared records only once. Skip additions whose marginal estimated cost outweighs their benefit or exceeds the remaining budget.
4. Recount the final serialized block and undo whole optional additions in reverse order if necessary. The block produced by `as_item()` also refuses compression and truncation in both ContextPack compilation paths.

The reported objective is `used_tokens + risk_weight × omitted_risk + latency_weight × latency_ms`. Risk is summed over all omitted records, including those made unavailable by hard constraints. Defaults are 512 tokens per risk unit and zero latency weight. The caller assigns risk units and latency estimates. These are policy inputs with no clinical calibration. Greedy selection may miss a better combination. The local `decisions` audit maps every claim ID to an inclusion or exclusion reason. Recover its full record with `state.index()[claim_id]`.

Token limits apply to the evidence block under the selected TokenCounter backend. Allow separately for prompts, tools and provider formatting. Check `tokenizer_backend` because the heuristic and proxy tokenizers can differ from actual model usage. An installed tiktoken may fetch public encoding tables on first use. Pre-cache them for disconnected runs. No evidence is submitted to a model or lookup service by CTXBio.

## Refresh sources and resume safely

```python
from ctxbudgeter.bio import Ledger, Notice, example_ledger

state = example_ledger()

# A manual hold scoped to one source revision
updated = state.update(Notice(source_id="synthetic-observation", source_version=2,
                              change="superseded", reference="review-17"))
for task in updated.review_queue():
    original = updated.index()[task.claim_id]
    print(task.action, task.claim_id, task.unaffected_inputs)  # trusted local log only

# Preserve this private JSON in trusted storage
checkpoint = updated.checkpoint()
restored = Ledger.restore(checkpoint)
assert restored == updated
```

For bulk updates, refresh a local copy of the [Crossref Retraction Watch CSV](https://www.crossref.org/documentation/retrieve-metadata/retraction-watch/) on a schedule controlled by the host. Record its version alongside the run's datasets. Supply it at compilation with `--watch retraction_watch.csv` or persist the resulting snapshot in Python.

```python
from ctxbudgeter.bio import example_ledger

state = example_ledger()  # Substitute your ledger with real source DOIs.
with open("retraction_watch.csv", encoding="utf-8-sig", newline="") as rows:
    state = state.import_watch(rows)
```

The importer matches `OriginalPaperDOI` against known sources, normalizing DOI URLs, prefixes and case. It skips missing original DOIs. Reapply the feed when adding new sources. It treats corrections, retractions, expressions of concern and reinstatements as review events across versions. Imports are idempotent. Missing notices provide no guarantee of freshness. A reinstatement never silently cancels an earlier hold.

A review task lists its triggering notices and unaffected immediate inputs. Suspension does not assign a false truth value. After human appraisal, append new claims with fresh IDs, corrected source references and explicit new dependencies. Replace obsolete protocol requirements in a reviewed new ledger snapshot and retain the previous checkpoint. A source-wide hold still blocks new versions of the same DOI. A trusted reviewer must reconcile notices explicitly before re-enabling that source.

### Trust boundaries

| Material | Handling |
|---|---|
| `selection.text` or `selection.as_item()` | Only for the requested route. Default permission is local model use. Explicitly authorize `external` or `agent` per record. Use `routes=()` for archive only. |
| Ledger, checkpoint, review queue, audit and errors | Private. They can contain original text, restricted IDs, parameters and notices. Store with access control and encryption. Never forward the complete compilation object as model input. |
| Research run | Supply protocol and code versions to checkpoint. Include immutable dataset references, parameters, seed and environment for replay. Source data, code and runtime dependencies must remain separately accessible. |

A checkpoint uses a versioned JSON envelope and SHA-256 to detect accidental corruption. Authenticate its origin separately. Restoration verifies the checksum and revalidates the graph. For untrusted callers, the host must control both route selection and record permissions. The scanner can miss identifiers or flag benign strings. Route labels do not authenticate recipients, de-identify patient data or establish regulatory compliance. Use synthetic or appropriately approved research data.

## Research rationale and evaluation

- The [longitudinal health agent framework](https://pmc.ncbi.nlm.nih.gov/articles/PMC13367785/) motivates preserving provenance and uncertainty as state changes over time.
- [Cochrane Handbook chapter 4](https://www.cochrane.org/authors/handbooks-and-manuals/handbook/current/chapter-04) distinguishes studies from their multiple reports. [Chapter 14](https://www.cochrane.org/authors/handbooks-and-manuals/handbook/current/chapter-14) motivates carrying effect estimates, precision and population boundaries together. The compiler does not perform GRADE assessment.
- In the [VITALITY retrospective study](https://www.bmj.com/content/389/bmj-2024-082068.full), removing retracted trials changed pooled effect direction in 8.4% of replicated meta-analyses. This motivates targeted reassessment of downstream dependencies. [Cochrane's update process](https://www.cochrane.org/about-us/news/cochrane-strengthens-systems-manage-retracted-publications-its-published-reviews) also calls for assessing effects on the synthesis.
- From the preview checkout with development dependencies installed, run [the regression suite](https://github.com/Kayariyan28/ctxbudgeter/blob/5ad0530e8089055869e529be79ec4436dc5948eb/tests/test_bio.py) with `pytest -q tests/test_bio.py` for synthetic integrity checks. These include seven checkpoint cycles, multiple budgets, a late retraction, conflict closure, retry history, privacy leakage checks and replay after corruption. They test software behavior. Evaluating factual extraction, downstream model behavior and scientific decision quality requires a separate curated benchmark and expert review.
