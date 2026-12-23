# Memory Curation (a model decides what to remember from each turn; code decides what survives)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-011 |
| Title | Model-based curation of every turn into facts, entities and a gist |
| Module | [05 Memory and context](README.md) |
| Status | Approved |
| Implementation status | Implemented, on by default (`memory.curation.enabled`, route `llm_routes.memory_extract` = the local model). Verified against fakes (`tests/memory/test_memory_curation.py`) and run against the local Qwen3-32B-AWQ vLLM on seven sample turns (section 9) |
| Created / Updated | 2026-12-17 / 2026-12-17 |
| Version | 1.0 |
| Related | [memory_architecture.md](memory_architecture.md) (PAI-MEM-001), [memory_safety_guard.md](memory_safety_guard.md) (PAI-MEM-003), [recall_for_prompts.md](recall_for_prompts.md) (PAI-MEM-004), [memory_stores.md](memory_stores.md) (PAI-MEM-005), [rolling_conversation_summary.md](rolling_conversation_summary.md) (PAI-MEM-008) |
| Implementation references | `memory/curation.py` (`MemoryCurator`, `TurnDigest`, `check_digest`, `EntityType`, `Relation`), `memory/extraction.py` (`FactKind`), `memory/manager.py` (`remember_interaction`, `_learn_from_user`, `_store_entity`, `_recall_logged`, `recall_for_prompt`), `config/models/memory.py` (`MemoryCurationConfig`), `prompts/memory/extract/`, `common/enums/llm.py` (`MEMORY_EXTRACT`), `config/reload.py` (`memory_curation` group), `app_context.py` |

## 2. Problem Statement

An audit of the running stack on 2026-12-17 found memory barely learning anything:

- **Long-term facts: 0 rows, ever.** `FactExtractor` is a handful of regular expressions ("I live in X", "call me X", "I like X"). "my location is Mukkadappu", "I work at IISc", "My wife is Priya", "I am vegetarian", "please keep replies short", "remember that my car is a Honda City" and even "My name is Chethan and I live in Bengaluru" all produced nothing. The next reply then said "I used your current location (Kolkata area)".
- **Knowledge graph: nothing**, because it only mirrored those (empty) facts.
- **Episodic and vector stores: transcripts, not knowledge.** Every turn was stored verbatim, AIRouter 401 errors included, and the vector index embedded "User: … Assistant: …" text, so recall surfaced old conversations rather than what the user had said about themselves.
- **Facts were recalled only on keyword overlap**: a stored location never reached "find stations near me".
- **Conversation summary: 0 rows** although switched on: it needed more than 22 messages in one chat (10 live + 12 older) and was never asked for by voice turns or the chat route's early answers (ISS-0376).
- No model was involved in deciding what to store or how to understand it.

## 3. Goals and Non-Goals

### Goals
- After every turn, ask a model what is worth remembering about the user, as TYPED output: facts (closed kinds, stable keys), people/places/organisations with a closed relation to the user, a one-line gist, and whether the turn is worth recalling at all.
- Keep the anti-poisoning guarantees of PAI-MEM-003: only the user's own words become a fact; the model's proposal is checked in code; everything still passes `MemoryGuard`.
- Feed every layer: long-term (facts, newer values replace older), knowledge graph (facts and entities), episodic and vector (gist instead of transcript, skipped turns not indexed).
- Make facts reach the prompt whatever the query's wording.
- Never slow down a reply, never lose a turn: any failure falls back to the old rule extractor and the plain transcript.

### Non-Goals
- Reading the knowledge graph back into prompts (still write-only, see section 10).
- A model call on the READ path (re-ranking): retrieval stays keyword + embedding.
- Learning from tool output, web pages or assistant text.

## 5. Proposed Design

1. **When.** `TaskOrchestrator` already stores each turn in a background task (`_tracker.spawn(run_memory.store_interaction)`), after the reply. `MemoryManager.remember_interaction` now calls `MemoryCurator.curate(user_text, reply_text, success=)` there, after the guard has passed both texts and only when nothing was quarantined. The call is billed to the turn's user (the `current_user` context is inherited) and limited by their usage limit.
2. **The call.** Route `llm_routes.memory_extract` (default the `local` provider, so personal facts stay on this machine), prompt `memory.extract` v1.0.0, temperature 0, at most 900 answer tokens, a JSON schema for constrained decoding (honoured by vLLM), `timeout_seconds` (45). The user message and the reply are fenced in `<<<BEGIN_USER_MESSAGE>>>` / `<<<BEGIN_ASSISTANT_REPLY>>>` with boundary markers escaped (`guarded_call.fence`); the reply is context only. Closed vocabularies are rendered into the prompt from the enums, so code and prompt cannot drift.
3. **Code-side checks** (`check_digest`; whatever fails is dropped and counted in `dropped`, never repaired):
   - kind / entity type / relation must be members of `FactKind` / `EntityType` / `Relation`;
   - confidence at least `min_confidence` (0.6); at most `max_facts` (8) / `max_entities` (8); one fact per key;
   - the evidence must occur word for word (case, spacing and curly quotes aside) in the USER message (`_quoted`), and every word of the value or entity name must be in that evidence (`_supported`). Live, the model once quoted "find railway stations near me" as evidence for `current_location = Kolkata area`, a value the REPLY had guessed; `_supported` drops it;
   - for relations that describe the user themself (`lives_in`, `is_at`, `from`, `works_at`, `studies_at`, `member_of`) the evidence must have a first-person subject ("I …"). Live, "my wife Priya works at Infosys" came back as the user `works_at` Infosys; this rule drops it;
   - keys are re-slugged to `<kind>.<slot>` (`location.current_location`, `work.employer`, `prefers.answer_length`), values cut to 80 characters, gist to 300.
4. **Writes.**
   - **Long-term**: each fact through `_store_fact` -> `MemoryGuard.inspect_preference` (key rules incl. forbidden security words, injection scan, rate limit, inferred-importance cap) -> `set_preference`, which upserts by key, so a newer value REPLACES the older one. Metadata records `extracted_by: model|rules` and the evidence. The vector index gets `key: value` (same id, upserted).
   - **Knowledge graph**: facts as before (fixed label/relation per `FactKind`, now for all eleven kinds); entities through `_store_entity`: the name through `inspect_write(layer=KNOWLEDGE_GRAPH)`, node `<user>:<type>:<slug>`, label from `_ENTITY_LABELS`, relation `Relation.value.upper()`. Labels and relation types are interpolated into Cypher, so they never come from model text.
   - **Episodic / short-term**: the content gains `gist` (guarded as ASSISTANT-authored text: the model saw the reply, so the gist is untrusted); metadata gains `curated`, `topics`; a turn with `keep: false` is kept in the log at importance 0.2 with `exclude_from_recall`.
   - **Vector (semantic)**: only successful, unquarantined turns the curator did not skip; the indexed text is `User: <query>\nGist: <gist>` instead of the whole reply.
5. **Recall.**
   - Long-term: the query's keyword matches PLUS the user's most important facts whatever the query (`get_relevant("")`), deduplicated by key; vector hits of `memory_type: long_term` become facts too ("where am I?" finds `location.current_location`).
   - The prompt section is `KNOWN ABOUT THE USER (what they told you; newer values replace older ones):`, up to `2 x limit` lines.
   - A curated episode is shown as `User: <query> | Gist: <gist>`; the user's words and the gist are re-sanitized separately (as before for user/assistant), and one episode returned by both the vector index and the episodic log is shown once (dedup by id).
6. **Fallback.** Curation off, no LLM wired, model error, timeout, usage limit or unparsable answer: `curate` returns `None` (span error recorded, `failures` counted), and the turn is stored exactly as before: rule extractor facts, transcript in episodic and vector.
7. **Settings.** `memory.curation` (`enabled` true, `min_confidence`, `max_facts`, `max_entities`, `input_max_chars` 4000, `timeout_seconds` 45) is reloadable (group `memory_curation`); the route is in `llm_routes` like every other.

### Conversation summary fixes (PAI-MEM-008, same change)
- `context.summary.trigger_messages` default 12 -> 6.
- The chat route asks for a fold after EVERY stored turn (`_run_chat` wraps `_run_chat_turn`), so slash commands, the usage-limit answer and failed turns count; voice turns ask too (`OrchestratorTurnRunner._fold_summary` after the reply, a timeout or an error).

## 8. Implementation Status

Implemented 2026-12-17, on by default. Short-term memory is unchanged apart from carrying the gist: it duplicates the session's chat history, which every prompt already reads, and is surfaced only on a retry. Removing it is a separate decision.

## 9. Testing and Validation

- `.venv/bin/python -m pytest tests/memory/test_memory_curation.py tests/prompts/test_memory_extract_prompt.py -q`: unquoted facts, values not in their quote, low confidence, unknown kinds, long values and duplicate keys are dropped; entities need the user's words and, for self relations, a first-person quote; a stated location is stored, mirrored to the graph and reaches an unrelated later prompt; a newer value replaces the older; the gist replaces the transcript and a skipped turn is not indexed; one episode is shown once; a fact only the assistant stated is never stored; an injection inside a quoted value is still stopped by the guard; a model error, an unparsable answer and a timeout fall back to the rules; curation off makes no model call; every `FactKind` and `EntityType` has a fixed graph label.
- `tests/chat/test_summary_trigger_and_prompts.py::test_the_route_asks_for_a_fold_after_an_early_failed_answer_too`, `tests/voice/test_voice_route.py::test_runner_asks_for_the_summary_fold_after_every_reply_failures_included`.
- **Live**, local Qwen3-32B-AWQ, seven turns (1.5 to 8 s each, in the background): "my location is Mukkadappu" -> `location.current_location`; "I am a PhD student at IISc and my wife Priya works at Infosys" -> `work.employer = IISc`, `work.job_title = PhD student`, Priya `spouse` (the Infosys `works_at` the model proposed is dropped by the first-person rule); "please keep replies short, and I don't eat meat" -> `prefers.answer_length = short`, `dislikes.food = meat`; "find railway stations near me" -> no fact (the model's `Kolkata area` dropped by `_supported`); "hey how are you doing" -> `keep: false`; "remember that my car is a Honda City and I usually leave for work at 8am" -> `possession.car_model`, `routine.work_departure_time`; "My name is Chethan and I live in Bengaluru" -> `profile.name`, `location.current_location`.

## 10. Known Limitations and Future Work

- The knowledge graph is still never read back into prompts. It is on by default since 1.1 (`pai-neo4j`); a deployment without Neo4j just skips the graph writes.
- `_supported` refuses paraphrases ("I don't eat meat" cannot become "vegetarian"); the prompt asks for the user's words, and a rejected paraphrase costs only that fact.
- The first-person rule can drop a true fact stated without "I" ("Bengaluru is where we live").
- `location.current_location` and a stated home city share one slot only if the model picks the same key; the prompt names the expected keys, nothing enforces them.
- The gist is model text that saw the reply: it can repeat the reply's wrong claim (it is labelled `Gist:` and stored untrusted, never as a fact).
- Turns that were already stored (before this change) are not re-curated.
- No user-facing "what do you remember about me / forget X" yet; the dev-only Memory tab (PAI-MEM-010) shows the stores.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-17 | Added; on by default on the local model. Summary trigger lowered and asked for on every chat / voice turn |
| 1.1 | 2026-12-17 | Knowledge graph on: `pai-neo4j` compose service, `NEO4J__URL` set by compose, reconnect after a failed start |

## 12. References

- [memory_safety_guard.md](memory_safety_guard.md), [rolling_conversation_summary.md](rolling_conversation_summary.md), [recall_for_prompts.md](recall_for_prompts.md)
