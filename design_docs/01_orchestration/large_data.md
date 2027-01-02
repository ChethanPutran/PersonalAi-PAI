# Working With Data of Any Size

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-047 |
| Title | Large files and results: on the device, between steps, to the model; where results go |
| Module | [01 Orchestration](README.md) |
| Status | Approved |
| Implementation status | All four steps are built (section 8): big files are read as far as was promised, nothing is left out in silence, the limit for the model follows its speed, a loop that failed is written again, a file without a place goes to PAI's Documents, servers, desktops and phones search files of any size and group lines that are alike, texts up to 256 KiB go from one step into a file, and a long text is summarized in parts. PAI's own tools, connected services and device plugins say whether a list is everything, and so does the answer |
| Owner | Chethan |
| Created / Updated | 2027-01-02 / 2027-01-02 |
| Version | 1.7 |
| Related | [script_compiler.md](dag_planner/script_compiler.md) (PAI-ORCH-044), [large_value_spilling.md](execution_engine/large_value_spilling.md) (PAI-ORCH-009, built as step 3), [replan_on_failure.md](dag_planner/replan_on_failure.md) (PAI-ORCH-022), [token_budget_and_context_guard.md](../10_llm_and_voice/token_budget_and_context_guard.md) (PAI-LLM-009), [files_plugins.md](../02_plugin_system/files_plugins.md) (PAI-PLG-009) |
| Implementation references | `llm/text_budget.py`, `llm/router.py` (`text_limit`), `text/handlers.py`, `planning/script/model_text.py`, `shell_names.py` (`READ_AT_MOST`, `ResultView`), `host.py` (`is_cut`), `table.py`, `file_places.py`, `tool_checks.py` (`_check_errors_of_a_log`, `_check_folders_written_to`), `documents/uploads.py` (`DocumentOrigin`), `orchestration/script_reply.py`, `tasks/manager.py` (`_handle_failure`), `plugin_registry/plugins/files_server/1.2.0`, `planning/large_values.py`, `tasks/kept_values.py`, `documents/structure.py`, `common/extent.py`, `integrations/pages.py`, `planning/script/parts.py`, `orchestration/outcome_check.py` (`part`) |

## 2. What Went Wrong

On 2027-01-02 this request failed in production: *"On my server, find the 3 largest log files under /data/pai, summarize the errors in each, write the summary to a file called error_report.txt"*. The logs had 17, 12 and 7 MB.

| # | What happened | Cause |
|---|---|---|
| 1 | All three reads were approved and then refused: "the limit for this read is 1048576" | The model was told that `cat` gives the first 1 MB of a big file. The Files plugin gives nothing (ISS-0542) |
| 2 | No second try, although `replan_on_failure` is on | The class of the failure was kept on the task and not on its result, so the scheduler read it from the text and found "unknown" (ISS-0543) |
| 3 | With 1 MB it would have failed one step later | A value between two steps may have 64 KiB |
| 4 | With 64 KiB the report would have been about the oldest 30,000 characters of each log, and would not have said so | Cutting was reported in a field that a script does not see (ISS-0544) |

## 3. Goal

> You can ask about any amount of data on your devices and get a correct answer in reasonable time. If PAI could not look at everything, it says so.

It is reached when all of this is true:

1. The same request works for a file of 1 KB and of 1 GB.
2. Nothing is cut in silence. What was covered is counted by code and not by the model: "3 of 3 files, 36 MB, all lines".
3. Each step has a time limit and shows that it goes on.
4. A step that fails leads to a second try or to a clear reason, never to a partial report that looks complete.
5. Approvals and folder rules stay as they are. Data leaves a device only when it has to.

## 4. Three Paths, Three Limits

One limit for everything is either too small for a device or too large for a model. Each path has its own reason for a limit:

| Path | Example | What limits it | Limit |
|---|---|---|---|
| **On the device** | search, count, group, copy | Time | A time limit of 40 seconds and no limit for the size of a file (built for servers, section 8.2) |
| **Between steps** | the text of a file into another file | A value is stored with the task, traced and sent to the app | 64 KiB as a value. A text for a file or for a model may have 256 KiB: it is kept in the scratchpad (section 8.3) |
| **To the model** | `summarize` | The context window, and how long reading takes | The smaller of the two (section 5), in up to 8 parts |

The order matters: first let the device reduce the data, then pass on what is left, and give a model only what it can read.

## 5. How Much a Model Reads

Measured on the local model (Qwen3-32B-AWQ, 100 tokens of answer, two runs each):

| Prompt | First word | Whole call |
|---|---|---|
| 3,822 tokens | 2.5 s | 5.4 s |
| 14,978 tokens (30,000 characters of a log) | 11.4 s | 14.8 s |
| 38,908 tokens | 41 s | 45 s |

So a text that fits the window can still take far too long. The limit is worked out per model (`llm/text_budget.py`):

```
limit = min(characters that fit the window, max(8,000, min(250,000, llm_context.text_seconds * pace)))
```

- `llm_context.text_seconds` is 15 by default (decided by the owner), and can be changed in Settings without a restart.
- `pace` is characters per second over the whole call, the middle one of the last 7 calls with at least 8,000 characters. So one call that waited behind others, or hit a cache, decides nothing.
- Until there is such a call the limit is 30,000 characters, as before.
- The window counts 2 characters per token, which is right for logs and careful for prose.
- 250,000 is the most one call gets, about as much as a step may hand on. (It was 60,000 until step 3.)
- A call that shares the model with another long one is not measured. The parts of a long text are read side by side, and each then takes longer; counting that would make the parts of the next text smaller.

**A longer text is not refused, it is cut, and that is said:**

| Where | How |
|---|---|
| The summary itself | The tool puts a line below it: "(Not everything was read: this is based on the first 30,000 characters.)". It is code that counts, and the line is part of the text, so it also is in a file the script writes |
| `extract(...)` | The value stays as it is, because a script goes on working with it. The reply is written from the results, which say `truncated` |
| The text was cut before (a file, a search) | The script passes `is_part`, and the summary says it too |

## 6. Where Files Go

Decided by the owner:

| The user says | The file goes to |
|---|---|
| a folder, or a device for the file | That place, with the usual approval |
| only a name for the file, or nothing | PAI's Documents. The answer says so and offers to send it to a device. "On my server, find the logs ... write a file called x" is this case: the server is where the logs are |
| a question | No file. The answer is in the chat |

Files that PAI needs only while it works go to the scratchpad, which is the existing `ArtifactStore`. They are deleted by themselves and are never given as a result. A document that PAI made is marked as such, with the chat it came from.

How it works (built 2027-01-02):

- **Code decides, not the model** (`planning/script/file_places.py`). `is_place_given` looks at the part of the goal that asks for the file: a device with "on" or "to", a known folder, a path, or the change of a file that is there already is a place. When it cannot be told, a place counts as given and nothing changes.
- **The script is changed, not sent back.** Before the checks, `server.open("/data/pai/report.txt", "w")` becomes `document.open("report.txt", "w")`, the same way `this_device` gets its real name. The path is replaced where the script prints it as well. Sending it back was tried first: it used up one of the two corrections, and in 4 of 4 live runs the goal ended as a JSON plan that failed. Changed by code, 2 of 2 live runs wrote the report to Documents in about 20 s, without a correction.
- **These stay on the device:** a file another step uses (sent, read again, in a folder the script makes), a file that is added to, a file of a schedule, a program or any other type Documents does not take, and a file on a device the script does nothing else with.
- **`document.open`** is the capability `document.create` with `if_exists: number`, so a second report becomes "report (2).txt" and nothing is replaced. Authorization and approval are those of `document.create`, which also counts as writing a file when the plan is checked against the goal (`planning/coverage.py`).
- **The answer names the place.** Code adds the sentence to what the script prints. If the script printed another place, or nothing, the model writes the answer with that sentence.
- **Where it came from** is kept with the document (`DocumentOrigin`), also for pictures, sound and recognized text. The app shows "Made by PAI". When the chat is deleted, the file stays, because it is the user's, and the chat is forgotten (`forget_session`).
- A path outside the folders the device allows is sent back to the model with the folders it may use (the model chose `/home/pai`).

**Not as decided:** with the Documents plugin off, the file stays on the device the script works on, as before. The decision was the scratchpad, but a user cannot open a file there, so it would be lost after an hour.

## 7. Flexible and Reliable

| Flexible | Reliable |
|---|---|
| The limit for the model follows the model, nobody has to set it after a change | Limits are kept by code. A hint to the model is never the only thing that holds one |
| A device offers what its installed plugin can do, and a script is shown only that | A test compares what the model is told with what the real plugin does |
| Time budgets are settings | The class of a failure is kept, so a second try starts |
| | The simulated devices have the sizes of real ones, also a file of 1 GB |

## 8. Steps

| Step | Content | Status |
|---|---|---|
| 1, part 1 | The failed request works; the limit for the model; nothing cut in silence | **Built 2027-01-02** |
| 1, part 2 | Results without a folder go to Documents (section 6); the model is told which folders it may write to (it chose `/home/pai`, which is not allowed) | **Built 2027-01-02** |
| 2 | New version of the Files plugins: search line by line without a limit for the size, lines that are alike grouped with their number and first and last time, counting the lines of a file (`wc`), what was covered, a time limit for big files (section 8.2) | **Built 2027-01-02** for servers |
| 3 | Values over 64 KiB through the scratchpad (PAI-ORCH-009). With it a text that cannot be grouped is summarized in up to 8 parts, and the summary says how much was covered (section 8.3) | **Built 2027-01-02** |
| 4 | Every tool that returns a list or a text says whether that is everything (section 8.1) | **Built 2027-01-02** |

**What part 1 changed:**

- `cat(path)` and `open(path).read()` ask the device for the first 250,000 bytes (`READ_AT_MOST`, the parameter `length` of `files.read`, which the installed plugins know). With `head` or `tail` they ask for that. The result counts as cut when the file is longer.
- The text for `summarize` and `extract` is cut to the most a model ever reads, where it used to stop the step. Any other value over 64 KiB still stops the step: a file is never written with half its content.
- For the errors of a log, a script that summarizes `cat` of it is sent back with the right form, `grep` (since step 2 `grep_groups`). Errors are all over a log, and `cat` has the oldest lines.
- `TaskResult.failure_class` says what the task manager found out about a failure.

### 8.1 Step 4: every tool says whether that is everything

Agreed with the owner on 2027-01-02. Files were only the first place where this was seen. Steps 1 and 3 help every tool (a text for a model, a large value between steps). A list that ends early and does not say so is not covered by them, and it is the worst case: the answer is wrong and looks right ("How many notes do I have?" "20").

Part 1, for everything PAI itself offers and for connected services, and part 2, the device plugins, were built on 2027-01-02.

**One way to say it** (`common/extent.py`). A result that is a list or a text has `truncated`, and `total` when the tool knows it. Both are in the declared output and come first in the result, so they survive when a reader shortens it.

| Tools | What they say |
|---|---|
| `notes.list`, `notes.search`, `todo.list`, `task.list`, `document.list`, `transfer.status`, `watch.status`, `situation.get` | `total` and `truncated`. Notes give up to 200 instead of 50 in one call, tasks at most 200 |
| `document.index` with `all` | `total` and `truncated`. It took the first 20 documents and said "Indexed" (ISS-0548). It still takes 20, and now says how many wait |
| `document.read`, `parse`, `extract_tables`, `query_table`, `summarize` | `truncated`, also when only a sheet, a section or the rows of a table were cut |
| `document.search`, `document.ask`, `memory.search`, `account.activity`, `web.search*`, `research.*`, `maps.geocode`, `maps.search_*` | `truncated`. They cannot count, so a full page means "there may be more" |
| Connected services (`integrations/pages.py`) | Each service says "there is more" in its own words: `nextPageToken`, `@odata.nextLink`, `has_more`, `pageInfo.hasNextPage`, `total_count`. PAI turns these into its own two fields. PAI's own servers for Microsoft and YouTube threw that away and pass it on now |
| `schedule.list`, `watch.list`, `agent.list`, `device.list`, `plugin.list`, `capability.list` | Nothing: they return all there is. The reason is written down in `builtin_extent.json` |

**PAI passes it on.**

- The outcome check (PAI-ORCH-035) has one more line for the reply: `ONLY A PART: 20 of 134`. It is built from numbers only. `chat.reply` 1.9.0 has the rule for it: the answer to "how many" is the number that exist, and a list or report says how much of it is there. Without such a line the prompt is the same as before. An answer written before the step ran is not used.
- A script sees it for every tool (`host.is_cut`), not only for those with a row in `shell_names.py`. What it printed is not the reply when it got a part without having asked for one (`script/parts.py`). `limit=5` is asking for a part. The largest `limit` a tool takes is not: who writes that wants everything.

**Without a limit means all.** `notes.list()` in a script is every note, as it is in Python, and not the first 20 a tool gives by itself. When a tool counts (`total`) and says the most it gives in one call, PAI asks for that many (`ResultView.all_at_once`). These are the lists of the user's own things: `notes.list`, `notes.search`, `document.list`, `task.list`, each up to 200. Searches outside keep their own number. "Write the titles of all my notes to a file" could not be planned (ISS-0549), then wrote 20 of 134, and now writes 134.

**A test keeps it so.** A tool that returns a list or text and does not declare `truncated` fails `test_builtin_extent.py` or, for device plugins, `test_registry_extent.py`. Each has a file with two lists: what always returns everything, with the reason (not allowed for a tool with a `limit`), and known gaps, which may only get shorter.

**Measured** with the local model and 134 notes: "How many notes do I have?" gives "You have 134 notes" (before: 20), "Show me my 5 newest notes" gives five, and "Find my notes about bread" says "20 of your 134 notes".

**Part 2, device plugins.** Each needed a new version, and a device says it only once the new version is installed there. `known_gaps` for device plugins is empty.

| Plugin | Version | What it says |
|---|---|---|
| `browser_linux` | 1.0.11 | `truncated` when a page has more than 20,000 characters (`browser.navigate`, `fill_form`, `book`) |
| `files_server` | 1.2.1 | `truncated` when `files.read_many` left a file out because it is too big |
| `desktop` | 1.2.6 | `total` and `truncated` for `app.list`; `truncated` for `clipboard.read` (10 MB) |
| `computer_control_linux`, `computer_control_android` | 1.0.7 | `total` and `truncated` for `computer.apps.list` (200) |
| `phone` | 1.0.5 | `total` and `truncated` for `app.list` |
| `contacts` | 1.0.4 | `truncated` for `contacts.search`: it looks for one more than it returns |

### 8.2 Step 2: search on the device

Built 2027-01-02 in `files_server` 1.2.0, and on the desktop and the phone in `files` 1.2.9. The plugin reads a file in blocks of 4 MB, so the memory it needs does not depend on the size of the file.

| Tool of a script | Capability | What it gives |
|---|---|---|
| `grep` | `files.grep` | The matching lines, as before, now from files of any size. `total_matches` counts every matching line, also those not returned |
| `grep_groups` | `files.grep_groups` (new) | Each kind of matching line once, the most frequent first: "40 times, 2027-01-02 00:51:26 to 2027-01-02 23:10:01, first in line 9021: ERROR disk quota exceeded for user 7" |
| `grep_count` | `files.grep` | `total_matches`, and for an older plugin the number of lines it returned |
| `wc` | `files.count` (new) | Number of lines and size of a file |

- **Lines are of one kind** when they differ only in times, numbers and ids. This is done by rules and not by a model. At most 1,000 kinds per file are told apart; the rest are counted as "lines of more kinds".
- **Time.** A search ends after 40 seconds and says how far it came: "Not everything was searched: 658 MB of 1.0 GB". That line (`note`) is part of the text a script gets from `grep_groups`, so it is in the report as well.
- **A regular expression** runs in a process of its own and is stopped after 2.5 seconds for a block of 1 MB. Plain words, and words with `|` between them, do not need one.
- **Why grouping is a capability and not a parameter of `files.grep`:** the desktop plugin offers `files.grep` too, and one capability id has one contract. A device is offered `grep_groups` only when its own plugin has it. On the others the hint for the errors of a log still says `grep`.

Measured with 1 GB (13 million lines) on the development server:

| Search | Time |
|---|---|
| One word | 2.4 s |
| One word, upper and lower case | 2.9 s |
| Four words, grouped | 4.6 s |
| Regular expression | 9.3 s |
| Count the lines | 1.0 s |
| Every line matches, grouped | 40 s (limit), 658 MB searched, and it said so |

**A report written in a loop.** Two of the first three live runs wrote `open("error_report.txt", "w")` once per log. Python starts the file again each time, so a report about three logs would have held one (in Documents: three files). Such a script is now sent back with the right form: collect the texts in a list and write once (ISS-0546). In the next 4 of 4 live runs the report had all three logs with the right number, 40 errors each, in about 18 s.

**Left out:** a limit for the returned text that follows the model. The 28 KB stay, because a grouped result is rarely that long, and the model's own limit (section 5) cuts the rest and says so.

### 8.3 Step 3: large texts between steps, and summaries in parts

**Large texts between steps** (`tasks/kept_values.py`). A task is stored, traced and sent to the app each time it changes, so a text of 200 KB would travel all of these ways many times.

- A text over 64 KiB that is written to a file, note or document, or that a model reads (`large_values.may_be_kept`), is put into the `ArtifactStore` just before the task is made. The task carries the first 2,000 characters and "(200,003 characters in all)", and that is what the app, the question to the user and the trace show.
- It is put back for the one call that needs it. When it is gone by then (after an hour), the step fails with `value_expired`. The beginning of a text is never written as if it were all of it.
- It is deleted when the step has worked, after an hour, or with its chat. It is counted apart from the user's own files (64 instead of 20). When the store takes no more, the text stays with its task, as a short one does.
- The most is 256 KiB. As JSON in one message to a device that is still below the 1 MiB a message may have.
- It holds for scripts and for JSON plans (`references.resolve_parameters`). Every other value is still bounded at 64 KiB.
- **No half files.** `cat` gives the first 250 KB of a bigger file. A script that writes those into a new file is stopped (`value_is_a_part`) and told to use `cp` or `grep`. Before, the limit of 64 KiB prevented this by accident.

**Summaries in parts** (`text.summarize`, `document.summarize`). A text longer than one call reads is split between lines or sections into at most 8 parts, two are read at a time, and one more call makes one answer of them. What does not fit in 8 parts is said below the summary, as before. `document.summarize` had parts of its own size (24,000 characters); it now follows the model too.

Measured on the local model with 238,000 characters and eight facts spread over them: 8 parts, 80 s, all eight facts in the answer. Before, 30,000 characters were read, which held two of them.

## 9. Tests

`.venv/bin/python -m pytest tests/planning/script/test_script_large_files.py tests/llm/test_text_budget.py tests/planning/script/test_script_tool_checks.py tests/tasks/test_nonretryable_failures.py -q -n 8`

`.venv/bin/python -m pytest tests/planning/script/test_script_file_places.py tests/documents/test_document_origin.py tests/server/test_chat_deletion.py -q -n 6`; `flutter test test/documents test/ui/quiet_documents_test.dart`

`.venv/bin/python -m pytest tests/tasks/test_kept_values.py tests/documents/test_long_text_summary.py -q`

`.venv/bin/python -m pytest plugin_registry/tests/plugins/files_server -q -n 4` (search in blocks, compared with a plain search of the whole text)

`.venv/bin/python -m pytest tests/planning/script/test_script_natural.py tests/planning/script/test_script_parts.py -q`

`test_script_large_files.py` runs scripts with the real Files plugin over files of the sizes of section 2, and of 1 GB. The first test is the script that failed.

## 10. Known Limitations

- Grouping and `wc` on a desktop or a phone need `files` 1.2.9 on that device. There a regular expression that repeats a repeat is refused (`pattern_too_slow`), and only the first 2,000 characters of a line are looked at.
- `files.grep` returns at most 28 KB of text. `total_matches` is the whole number.
- Two errors that differ in a word (a user name without digits) are two kinds.
- A summary of `grep` is still counted by the model. Only `grep_groups` and `grep_count` give exact numbers.
- A log that is packed (`.gz`) is left out as binary.
- A list over 64 KiB, and a text over 256 KiB, still stop the step that needs them.
- A summary in parts takes up to 80 s on the local model and shows no progress of its own.
- A question the user answers after more than an hour is too late for a large text. The step then says so.
- A script that combines several texts before it summarizes them is told that something is missing, not which one.
- A script that decides something from the length of a cut list (`if len(...) > 30`) decides from the part. Only the answer says so.
- A service that says nothing about further pages is taken at its word.
- Plans written as JSON still choose the place of a file themselves.
- The words that ask for a file and for a place are English. In another language a place counts as given.
- `transfer.send` cannot send a document of PAI to a device. For a text, a new request reads the document and writes it there.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.7 | 2027-01-02 | Step 4, part 2 built: new versions of six device plugins (8.1). All steps are complete |
| 1.9 | 2027-01-02 | Search, grouping and counting on the desktop and the phone (`files` 1.2.9), the same results as on a server |
| 1.8 | 2027-01-02 | From real use (ISS-0557): the reply and a script that goes on are told how much of a file was read ("the first 250 KB of 12.4 MB"); a part in a round of a loop is told too; a goal that asks for the kinds of errors is answered by `grep_groups` and a script that takes them apart itself is refused |
| 1.6 | 2027-01-02 | A list without a limit in a script is all of it (8.1) |
| 1.5 | 2027-01-02 | Step 4, part 1 built: PAI's own tools and connected services say whether a list is everything, and the answer passes it on |
| 1.4 | 2027-01-02 | Step 3 built: texts up to 256 KiB between steps, no half files, summaries in up to 8 parts |
| 1.3 | 2027-01-02 | Step 2 built for servers: files of any size are searched, lines that are alike are grouped and counted on the device, `wc`; a report is not started again in every round |
| 1.2 | 2027-01-02 | Step 4 added: every tool says whether a result is everything |
| 1.1 | 2027-01-02 | Step 1, part 2 built: files without a place go to Documents |
| 1.0 | 2027-01-02 | First version, with step 1, part 1 built |
