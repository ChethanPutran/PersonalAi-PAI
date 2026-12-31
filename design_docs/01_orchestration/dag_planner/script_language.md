# Script Language and Interpreter

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-043 |
| Title | Script language and interpreter |
| Module | [01 Orchestration](../README.md) |
| Status | Draft |
| Implementation status | Not started |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2026-12-31 |
| Version | 1.0 |
| Phase | P1 of [script_plans.md](script_plans.md) (PAI-ORCH-042) |
| Related | [script_compiler.md](script_compiler.md) (PAI-ORCH-044), [ADR-0006](../../99_architecture_decisions/ADR-0006-plan-scripts-run-in-own-interpreter.md) |
| Implementation references | New: `src/pai/planning/script/{language,check,interpreter,values,library,models,errors}.py` |

## 2. What It Does

It takes the text of a script and answers three questions, without doing anything in the outside world:

1. Is every construct in it allowed? If not: every mistake at once, with line and hint.
2. With the results known so far, which arguments does call X get?
3. With the results known so far, what does the script print?

It is pure: no I/O, no model, no `async`, no import of the rest of PAI except shared enums. It knows nothing about tools; the compiler tells it which
names are tools and gives it their results.

## 3. Fixed Decisions

| # | Decision | Reason |
|---|---|---|
| L1 | Everything not on the list is refused. The interpreter has one handler per syntax node and no default | A forgotten case is an error, never a hole |
| L2 | A script only ever holds plain data: text, numbers, lists, dicts, dates, and the types of section 5 | No Python object with internals can be reached |
| L3 | Same script, same results, same start time: same answer, in every process | A replay after a restart must give the same arguments |
| L4 | A value that is not known yet stays "not known" through every operation | A guess would end up in a real action |
| L5 | Where a construct is allowed, it behaves as in Python 3.12. What would differ is refused | The model writes Python and expects Python |
| L6 | Limits are checked **before** a large value is made | `"a" * 10**9` must not reach memory |

## 4. Syntax

| Allowed | Notes |
|---|---|
| `=`, `+=` and the like, `x: int = 1`, unpacking with one `*rest` | A tool, device or built-in name cannot be assigned |
| `if` / `elif` / `else`, `x if c else y`, `and` / `or` / `not` | |
| `for` with `break`, `continue`, `else` | |
| List, set, dict comprehensions, generator expressions | A generator is worked out at once, as a list |
| `def` with defaults, `lambda`, `return`, nested functions | No `*args` / `**kwargs`, no recursion, only `@at` and `@every` as decorators |
| `try` / `except ToolError [as e]` / `else` / `finally` | `e` is the message as text |
| `with <device>.open(path, "w") as f` | Only for files on a device (PAI-ORCH-044, 5.3) |
| Arithmetic, comparison, `in`, `is None`, slices, f-strings | Not `%` on text, not `<<`, `>>`, `~`, `@` |
| `import` of something already there | Ignored |

| Refused | What the message suggests |
|---|---|
| `while` | `for _ in range(20):` with `break` |
| `except Exception`, bare `except` | `except ToolError`; test the value first for anything else |
| `class`, `global`, `nonlocal`, `del`, `raise`, `assert`, `match`, `async`, `yield`, `:=` | A plain form of the same thing |
| Any name or attribute that starts with `_` | - |
| `open` without a device, `eval`, `exec`, `getattr`, `input`, other imports | The tool that does it, or `ask("...")` |
| A tool call inside `lambda`, `sorted(key=...)`, a default value or a comprehension's condition | Call it first, keep the result in a variable |
| An empty script, or one with comments only | "Write the whole script, or say with print why it cannot be done" |

A script whose text is not Python at all but a plain sentence is taken as an answer (`print`), as in the trial.

## 5. Values and Functions

| Type | Operations |
|---|---|
| `str` | `split rsplit splitlines strip lstrip rstrip lower upper title capitalize casefold startswith endswith removeprefix removesuffix replace find rfind index count join partition rpartition isdigit isalpha isalnum isspace islower isupper zfill ljust rjust center` |
| `list`, `tuple` | `append extend insert pop remove index count sort reverse copy clear`; slices, `+`, `*` |
| `dict` | `get keys values items pop setdefault update copy clear`; `keys`, `values`, `items` give lists |
| `set` | `add discard remove update union intersection difference`; keeps the order things were added (L3: Python's order changes between processes) |
| Record (a tool result) | Fields with a dot or `["name"]`, plus the methods of `dict` when no field has that name |
| `datetime`, `date`, `timedelta` | Fields, `strftime`, `isoformat`, `date`, `replace`, `weekday`, `total_seconds`, arithmetic, comparison |

| Function | Limits |
|---|---|
| `len max min sum sorted round abs int float str bool any all range enumerate zip reversed list tuple dict set map filter divmod isinstance next` | `next` only on a generator written in the call |
| `print` | Collected; `sep` and `end` allowed |
| `ask("...")` | Ends the script; PAI asks the user |
| `datetime.now`, `datetime(...)`, `strptime`, `fromisoformat`, `combine` | `now()` is the start time of the plan. A date without a zone gets the user's |
| `json.loads`, `json.dumps` | `indent` 0 to 8 |
| `math`: `floor ceil sqrt log log10 log2 exp fabs isclose hypot pi e` | No `factorial`, `comb`, `perm` |
| `re`: `search match fullmatch findall finditer split sub`, flags `I M S` | Replacement is text, not a function |

Results become plain data on the way in. A record keeps the names the tool list shows; fields declared as `datetime` are real datetimes.

## 6. Values That Are Missing

A call without a usable result gives a **missing value**. It has a reason, `PENDING` (has not run yet) or `FAILED` (failed, declined, skipped), and the call it came from.

| Situation | Result |
|---|---|
| Calculating, comparing, formatting with a missing value | Missing, same reason |
| It is put into a list or dict | The list is known, that entry is missing. `len()` works, `str()` or `sorted()` of it is missing |
| Condition of `if` is missing | The block is not entered. Every variable it could set or change becomes missing, also through another name for the same list |
| Same, but the block holds the wanted call, a `print` that is wanted, or something that ends the flow (`return`, `break`, `continue`, `ask`) | Stop: "cannot be decided" |
| `for` over a missing list | As for `if` |
| Used inside `try`, reason `FAILED` | Raises `ToolError`, the `except` part runs |
| Used inside `try`, reason `PENDING` | What the `try` or `except` could set becomes missing |
| Used outside `try`, reason `FAILED` | Stays missing. Only what needs it is lost (D5: a declined step does not stop the others) |

This is the one place where a script differs from Python on purpose: Python would stop the whole program at the first error.

## 7. Interfaces

```python
class CallKey(BaseModel, frozen=True):
    """One run-time call: where it stands in the script and which round of the loops around it."""

    site: str                 # "c2", from the compiler; a call in a function has one site per place it is used from
    round: tuple[int, ...]    # () outside loops, (3,) in the 4th round, (3, 0) in a loop inside it


class ToolHost(Protocol):
    """What the interpreter needs from the compiler. It never runs a tool."""

    def is_tool(self, name: str) -> bool: ...                       # "server.docker.ps"
    def constant(self, name: str) -> Value | None: ...              # "laptop.downloads"
    def result(self, key: CallKey, call: ToolCall) -> Value | Missing: ...


class Replay(BaseModel, frozen=True):
    """What a replay found out for one site."""

    runs: list[PreparedCall]      # one per call that is made: round and arguments by name
    # an empty list is an answer: the call is not needed


def parse_script(text: str, limits: ScriptLimits) -> Program | list[ScriptIssue]: ...
def arguments_of(program: Program, site: str, host: ToolHost, clock: ScriptClock) -> Replay | ScriptFailure: ...
def printed(program: Program, host: ToolHost, clock: ScriptClock) -> Printed | ScriptFailure: ...
```

- `arguments_of` stops after the last top-level statement that can reach the site. A mistake in a later line cannot fail an earlier call.
- The round is counted by position in the loops, never "the n-th time this line ran". So a round keeps its number when an earlier `if` becomes known.
- `ScriptFailure` has a code, the line and a short text. The text names the kind of error (`KeyError`, "text is not a number") and never the value, because the value may be
  somebody else's text and the message can reach a model.

| Code (`ScriptErrorCode`) | Meaning | Reaches |
|---|---|---|
| `not_allowed`, `syntax`, `too_long`, `empty` | Found before anything runs | The model, as a correction |
| `value_missing`, `undecided` | Arguments or a condition need a result that is not there | The step fails |
| `script_error` | A Python error while working out a value | The step fails |
| `limit` | One of section 8 | The step fails |

## 8. Limits

`ScriptLimits` (frozen model). Only what an operator might change becomes a setting (`security.script.*`): the ones marked *.

| Limit | Value | Checked |
|---|---|---|
| Script text * | 12,000 characters | Before parsing |
| Syntax nodes / nesting | 4,000 / 60 | After parsing, without recursion |
| Operations per replay * | 200,000 | Every node costs 1; making or walking a value costs 1 per 256 bytes or 8 entries |
| Time per replay * | 1 second | Every 256 operations |
| One value | 256 KiB of text, 10,000 entries, nesting 30 | Before `*`, `+`, `join`, `replace`, `sub`, padding, `range`, `**` |
| Whole numbers | 2,048 bits | Before `**` and `*` |
| Function calls inside each other | 20 | On call |
| Regular expression | 500 characters, 200 ms | `regex` package with `timeout` |
| f-string and date formats | Width and precision at most 200; dates only `%` plus one letter | Before formatting |

The operation cost also bounds memory: at most about 50 MB can be created in one replay.

## 9. Security

| Attack | Stopped by | Test |
|---|---|---|
| `().__class__.__mro__`, `f.__globals__`, `"{0.__class__}".format(x)` | L1, no `_` names, no `str.format` | A list of known escapes, each refused |
| Attribute with a harmless name on an inner object | Method list per exact type; subclasses get nothing | For every type in 5: `dir()` minus the list is refused |
| `"a" * 10**10`, `10 ** 10 ** 10`, `f"{x:>999999999}"`, `strftime("%999999999Y")`, `round(5, -10**9)` | Check before making | One test per operation that can grow |
| Doubling in a loop (`s += s`) | Size and operation limits | Yes |
| Slow regular expression | Time limit of `regex` | `(a+)+$` on long text |
| Very deep nesting that crashes the parser | Length, then `RecursionError` / `MemoryError` / `ValueError` of `ast.parse` are caught | 11,000 brackets, null bytes |
| A list that contains itself | Depth limit in every walk | `a.append(a)`, then `str`, `==`, `json.dumps` |
| Order of a set used to change behaviour | L3 | Two processes with different hash seeds give the same output |
| Result text that looks like code | Results are data; nothing evaluates text | A file containing a script |

`security-review` is run on the pull request of P1 before it is merged.

## 10. Implementation Plan (P1)

| # | Work item | File |
|---|---|---|
| 1 | Models and codes: `ScriptIssue`, `ScriptFailure`, `ScriptLimits`, `CallKey`, `PreparedCall`, `Replay` | `script/models.py`, `script/errors.py` |
| 2 | Allowed syntax, names, methods per type; hints for refused constructs | `script/language.py` |
| 3 | `parse_script`: length, parse, node checks, all issues at once | `script/check.py` |
| 4 | `Missing`, `Record`, ordered set, size and cost of a value, clearing all names of a changed list | `script/values.py` |
| 5 | Functions and methods, each with its size check | `script/library.py` |
| 6 | Statements, expressions, scopes, rounds, missing conditions | `script/interpreter.py` |
| 7 | `regex` as a declared dependency; settings `security.script.*` | `pyproject.toml`, `config/models/` |

**Build order:** 1, 2, 3; then 4 and 5 with their tests; then 6.

**Tests** (`tests/planning/script/`):

- Every allowed construct runs in the interpreter and in real Python on the same input; the results are equal. About 150 short scripts in one table.
- Every refused construct gives its hint. Every row of section 9.
- Every row of section 6, each with `PENDING` and `FAILED`.
- Generated scripts (`hypothesis` is not a dependency, so a small seeded generator): never an exception other than `ScriptFailure`, never over a limit.
- The passing scripts of the trial (`handoff-bash-plans/p0/local_dev_script.json`, copied into `tests/planning/script/data/`) all parse.

**Done when** all of that passes, ruff and mypy find nothing new, and the security review has no open point. Nothing in PAI uses the package yet, so there is no switch.

## 11. Known Limitations

- `except ToolError` is the only way to handle an error. A text that is not a number makes the values that need it fail.
- No `while`. A script that has to wait for something uses `watch` or a schedule.
- A generator is worked out at once, so an endless one is refused by the limits.

## 12. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First detailed design, split from PAI-ORCH-042 |
