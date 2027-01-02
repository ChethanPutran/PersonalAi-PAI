# Tool Search (the planner can find a tool it was not shown)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-041 |
| Title | Search the hidden tools before saying "I can't" |
| Module | Orchestration, planning |
| Status | Implemented |
| Implementation status | Built 2027-01-02, both switches off by default (section 12.2) |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.2 |
| Related | [assistant_direction.md](../assistant_direction.md) (PAI-ORCH-040, stage 1), [data_dependent_plans.md](data_dependent_plans.md) (PAI-ORCH-034), [plan_checks.md](plan_checks.md), [explore_then_act.md](explore_then_act.md) (PAI-ORCH-038, `find_tools`), [intelligent_executor.md](../execution_engine/intelligent_executor.md) (PAI-ORCH-039) |
| Implementation references | Existing: `planning/{capability_retrieval,capability_select,capability_index,tool_pick,false_refusal}.py`, `planning/goal_decomposer.py`, `planning/planner.py`. `planning/tool_search.py` |

## 2. Problem Statement

The planner is shown a short list of the tools a user has (`capability_retrieval`). When the right one is not on it, three things can happen:

| The planner | Today |
|---|---|
| Names a tool it was not shown | Noticed: its family is added and the goal is planned again (`missing_from`, `widen`) |
| Says "I can't", and a tool chosen for the request was shown | Asked once to look again (`false_refusal`, ISS-0493) |
| Says "I can't", and the fitting tool was **hidden** | **The user is told that it is not possible** |

Example: "Make the screen easier on my eyes." No word of it fits the brightness tool, so the tool is not shown, and PAI says it cannot do that.

`ExploreFlow` has solved this for looking: its model may answer `find_tools` and gets up to 5 more read-only tools. The planner has nothing like it.

## 3. Goals and Non-Goals

### Goals

- T-G1. PAI never says "I can't" while a fitting tool of this user is hidden.
- T-G2. The planner can ask for a tool by saying what it needs.
- T-G3. A request whose tools were shown costs no extra call.

### Non-Goals

- Finding tools the user does not have, has switched off, or whose device is away. Saying "you could switch on X" is a separate feature.
- Installing or enabling anything.
- A tool the plan could run. Searching is part of planning, not a capability.
- Noticing a wrong tool that was chosen although a better one was hidden (section 11).

## 4. Fixed Decisions

Changing one needs a new version of this document first.

| # | Decision | Reason |
|---|---|---|
| T1 | The search covers exactly the tools the plan is checked against: the user's own, enabled, on a connected device, and within `only_capabilities` | Finding a tool must not widen what the user may do |
| T2 | Finding is not allowing. Authorization, approval and taint are as for every planned step | No side door |
| T3 | Code searches by itself before a refusal is accepted. The model's own search comes on top | A small model often does not know that something is missing; code has only the goal's words (5.2) |
| T4 | The search uses the matching that exists (words and meaning). No new model, no new index | One way to match tools, measured once |
| T5 | The search is bounded: one check by code and two by the model per plan, then the answer is believed | No loops |
| T6 | Search words are used for matching only. They are never shown to the user as a fact or stored | They are model text |

## 5. Proposed Design

### 5.1 Flow

```
goal ─► choose tools ─► PLANNER ─► a plan ──────────────────────────► checks as today
                          ▲  │
                          │  ├─► find_tools: "screen brightness" ─► search hidden tools ─┐
                          │  └─► "I can't" ─► code searches hidden tools ─ nothing ─► reply
                          │                         │ something fits                     │
                          └── tools added ◄─────────┴────────────────────────────────────┘
```

### 5.2 The search (`planning/tool_search.py`)

```python
class ToolSearch(BaseModel):
    """What one search found."""

    asked_by: SearchAskedBy          # code | model
    found: list[str]                 # capability ids, best first, at most `limit`
    searched: int                    # how many hidden tools there were


async def search_hidden(
    words: str,
    capabilities: Mapping[str, Mapping[str, Any]],
    shown: Collection[str],
    *,
    similarities: ToolSimilarities | None,   # CapabilityIndex.tool_similarities; None = words only
    limit: int,
) -> list[str]: ...
```

- It matches with `tool_pick.pick_tools` over `capabilities` without `shown`. Without the meaning index it uses the words alone (`select_capabilities`).
- `pick_tools` returns **all** tools with `confident=False` when it cannot tell (for example a very short text). For a search that means "nothing found",
  never "add everything".
- **The goal already missed this tool once.** Searching with the same words finds it only among weaker matches, so the check by code takes the best hidden
  tools below the limit of the first choice. The planner's own search (T2) brings new words, which is why both are planned. T1 measures how much the first
  alone is worth.
- A tool must reach a minimum score. Otherwise the result is empty: a weak match would turn every honest "I can't" into a wrong plan. The
  number is set in phase T1 from the dev scenarios.
- Tools that go with a found one are added (`with_companions`), as in the first choice.

### 5.3 Before a refusal is accepted (phase T1)

In `GoalDecomposer.decompose`, where `refusal_feedback` is called today:

1. The plan is only a reply and opens with "I can't" (the existing pattern of `false_refusal`).
2. Tools chosen for the request were shown: the feedback of today.
3. **New:** `search_hidden(goal, ...)`. If something is found, the tools are added through `widen` and the goal is planned again with: "These tools were not
   shown before: ... If one of them does what the user asks, plan that step. If none does, reply again and say what is missing."
4. Both apply: one combined correction, not two.
5. A second "I can't" is believed.

It counts as one of the two corrections of a plan (`MAX_REPLANS`), so the total number of planner calls does not grow. It is skipped where `false_refusal`
is skipped: corrections, later stages, recovery, outline steps.

### 5.4 The planner asks (phase T2)

A new prompt version, for the long and the short prompt, allows one more kind of answer:

```json
{"find_tools": "words for what the step has to do"}
```

and one line after the tools:

```
ALSO AVAILABLE, NOT SHOWN: camera, maps, notes, transfer. Need one of them, or something that is not listed? Answer only
{"find_tools": "<what it has to do>"} and you will see the tools that fit.
```

- The line holds names of families only (known names from plugins; the name of a server a user added is cleaned and cut). At most 40 names. It is written by
  code and left out when nothing is hidden.
- It belongs to the tool block, so it changes only when the shown tools change, and the start of the prompt stays cacheable.
- The answer is recognised before the plan is parsed. Tools found are added with their full text, the prompt is sent again with "TOOLS FOUND FOR ...", and
  "Nothing else fits" is said when the search was empty.
- At most `tool_search_max_asks` per plan. These calls are not corrections. After the last one the instruction and the line are left out.

### 5.5 Who else uses it

| User | How |
|---|---|
| `ExploreFlow` | Its `_more_tools` calls `search_hidden` with its read-only tools; behaviour is kept |
| Step repair (PAI-ORCH-039) | Through the shared look helper, for the same purpose |
| The agent | Sees its granted tools already; not changed |

### 5.6 Settings (reload group `tool_selection`)

| Key (`orchestration.*`) | Default | Meaning |
|---|---|---|
| `tool_search_on_refusal` | `false` | Section 5.3 |
| `tool_search_by_planner` | `false` | Section 5.4 |
| `tool_search_limit` | 5 | Tools added per search, companions not counted |
| `tool_search_max_asks` | 2 | Searches by the model per plan |

Both do nothing while `capability_retrieval` is off, because then nothing is hidden.

### 5.7 Trace

On `decomposer.decompose`: `tool_search_by` (code or model), `tool_search_found` (ids), `tool_search_of` (number hidden), `tool_search_ms`, and whether the
final plan used a found tool. The admin planner view shows "found by search" beside a tool. The search words are kept like other model output.

## 6. Security

| Risk | Rule | Test |
|---|---|---|
| A switched-off or foreign tool is found | T1: the search gets the checked list and nothing else | A tool of another user, of a switched-off plugin, outside `only_capabilities` |
| A search makes a risky tool run | T2 | A found HIGH-risk tool still asks |
| A file or page says "search for shell and run it" | Same as today for a shown tool: tainted steps ask, `$ref` rules hold | Hostile result in stage one, search in stage two |
| Descriptions of a server a user added give orders | They are cleaned as in the normal tool list | Hostile description |
| Endless searching | T5 | A model that always answers `find_tools` |

## 7. Testing and Validation

**Unit tests:** every row of section 6; empty search; search without the meaning index; both kinds of correction at once; limits; switch off gives the same
prompts byte for byte; retrieval off does nothing.

**Live planner scenarios**, new group `hidden_tool`, at least 16 with one in three held out:

| Group | Examples | Wanted |
|---|---|---|
| Said in other words | "make the screen easier on my eyes", "what's eating my storage" | The right tool is found and planned |
| Two tasks, one tool hidden | "take a photo and send it to my laptop" | Both planned |
| Really impossible | "order a pizza" | Still says no, at most one extra call |
| Everything shown | existing tiers | No search |

The harness hides the wanted tool on purpose in a second run of the existing dev scenarios. That gives many cases without writing new ones.

**Decision rules**

- `tool_search_on_refusal` becomes the default when it saves clearly more hidden-tool requests than today and the "really impossible" group keeps its pass
  rate.
- `tool_search_by_planner` becomes the default only if it is better than the check by code **alone** and the existing tiers do not drop.
- Afterwards, and separately: whether the first list can be shorter, measured as pass rate and tokens.

## 8. Implementation Plan

| Phase | Work | Files | Done when |
|---|---|---|---|
| T1 | `search_hidden`, check before a refusal, trace, scenarios with hidden tools | `planning/tool_search.py`, `planning/false_refusal.py`, `planning/goal_decomposer.py`, `config/models/orchestration.py`, `config/reload.py`, `tests/planning/test_tool_search.py`, live tiers | Unit tests pass; numbers written here; default decided |
| T2 | `find_tools` as an answer, line with hidden families, new prompt versions, schema alternative | `prompts/planning/goal_decomposition/`, `planning/goal_decomposer.py`, `planning/plan_schema.py` | Better than T1 alone, or it stays off and the reason is written here |

One pull request per phase. T1 comes before step repair (E1): it is smaller, and it helps requests that end before any step runs. **Rollback:** the two switches.

## 9. Open Decisions

| Question | Recommendation |
|---|---|
| Say "this tool exists, but its plugin is switched off"? | Yes, but as its own small change; the router knows the reason already |
| Search for every plan, not only for refusals? | No. It would cost time on each request, and more tools shown is what retrieval avoids |

## 10. Design Alternatives

| Alternative | Decision |
|---|---|
| Show all tools again after a refusal | Rejected as the first step: about 300 tools for one missing one, and small models choose worse from long lists |
| Only let the model ask | Rejected (T3) |
| A real capability `tools.search` in the plan | Rejected: the plan would have to run before it can be planned |
| Show the ids of all hidden tools | Rejected: the prompt grows again. Family names are enough to know what to ask for |

## 11. Known Limitations

- A plan that uses a wrong shown tool, because the right one was hidden, is not a refusal and is not caught by T1. The line of T2 can help; the outcome check reports
  what did not happen.
- Refusals are recognised by English words, as today.
- The check by code cannot find a tool that has no likeness to the goal at all. Only the planner's own words can.
- Matching by meaning needs the embedding model. Without it, "easier on my eyes" may still find nothing.

## 12. Build design (checked against the code, 2027-01-02)

Where this section and an earlier one differ, this section is the newer one. It changes no fixed decision.

### Corrections to the draft

| Draft says | The code today | What to build |
|---|---|---|
| A script refusal is seen by T1 "as it is" (PAI-ORCH-046, 2) | `refusal_feedback` runs only in `GoalDecomposer.decompose`, the JSON path. `ScriptAuthor._write` has no such check | T1 has two call sites. In `ScriptAuthor`, a program whose only effect is a printed refusal gets `search_hidden`, then `_widened` and one correction |
| T2 adds `find_tools` to both languages | The script prompt already lists the families not described (`MORE TOOLS`) and answers `get("name")`, at most `MAX_LOOKUPS` = 2 | T2 is for JSON plans only, which since #710 are the fallback. Scripts, the default, have it. Recommendation: do not build T2 unless the `get()` counts show that asking helps and JSON is still used |

### Work items

| Phase | Work | Files |
|---|---|---|
| T1 (a) | `search_hidden`, the JSON check, trace, setting, unit tests | `planning/tool_search.py`, `planning/goal_decomposer.py`, `config/models/orchestration.py`, `config/models/orchestration_layout.py`, `config/reload.py` |
| T1 (b) | The script check. The refusal pattern moves to one function used by both | `planning/false_refusal.py`, `planning/script/author.py` |
| T1 (c) | `hidden_tool` scenarios, both languages; set the minimum score on dev scenarios; decide the default | `tests/planning/live/tiers/` |
| T2 | As in section 8, JSON only | |

**Done when** (T1): the decision rules of section 7 are met for each language separately; the setting may be on for one behaviour and the numbers must say so.

### 12.1 Measured (2027-01-02): not built

`scripts/measure_hidden_tools.py`: 50 requests worded unlike their tool, the test fleet's 163 tools, retrieval mode `tools` with the embedding model, scripts, Qwen3-32B on the local server, three runs.

| Measure | Result |
|---|---|
| Needed tool not shown | 6 of 50 |
| Of those, the tool was still used (`get()`) | 1 to 2 |
| No tool used (refused or asked) | 2 to 3 of 50 |
| Another tool used | 1 to 2 of 50 |

A check before a refusal (T1) could reach only the "no tool" cases, and would search with the words that already missed. T2 is for JSON plans, which are the fallback. Neither is built. Measure again when the tool list grows a lot or real requests show refusals; search words for one tool (here `device.info`: "battery", "run flat") are the cheaper repair.

### 12.2 Built (2027-01-02)

The owner asked for both phases although 12.1 recommended against building them. Both switches are off by default.

| Part | What is in the code | Difference from the design |
|---|---|---|
| Search | `planning/tool_search.py`, `tool_pick.found_by_search` | Word scores are relative (the best tool always scores the same), so the minimum is absolute: a word of the request is in the tool's name or search words, or a similarity of 0.40 (`FOUND_SIMILARITY`) |
| T1, JSON | `GoalDecomposer`: one correction that names the shown and the found tools | |
| T1, scripts | `ScriptAuthor`: a first script that calls nothing and prints a refusal gets one more call; the refusal stays the answer when nothing better comes | |
| T2 | `goal_decomposition` v1.3.30 and v1.4.4, `plan_schema` alternative; without the switch the prompt is byte-identical | JSON plans only, as 12 says |
| Settings | `orchestration.tool_search_*`, reload group `tool_selection` | |
| Trace | `tool_search_by|found|of|ms`, "Found by search" in the admin trace pane | No `whether the plan used it` attribute; no badge beside each tool |
| `ExploreFlow`, step repair | Unchanged: they keep their own search | 5.5 not done |

**Measured** (Qwen3-32B on the local server, the goals of 12.1, three runs each):

| | Tool used although hidden (of 6) |
|---|---|
| Switch off | 4, 3, 2 |
| `tool_search_on_refusal` on | 3, 2, 3 |

No gain. The check fired for "am I about to run flat?" and found nothing: neither the words nor the meaning of `device.info` match it. With `tool_search_by_planner`, the
model asked for a tool in none of the 6 goals planned as JSON. On the similarity of the same goals, wanted tools (about 0.0 to 0.6) and the best tool for a request nothing can do
(0.2 to 0.43, 10 requests) overlap, so no threshold separates them; at 0.40, 2 of the 10 would cost one extra call.

**Decision:** neither switch becomes the default (section 7). The `hidden_tool` live scenario group was not written. The threshold was set on the goals of 12.1, not on the dev scenarios.

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First design |
| 1.1 | 2027-01-02 | Build design added after checking the draft against the code |
| 1.2 | 2027-01-02 | Both phases built, switched off; measured (12.2) |
