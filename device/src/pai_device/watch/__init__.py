"""Watching long-running jobs on this device (see ``pai.watch`` on the backend for the whole picture).

The backend hands this device a list of watches (``watch.set``). Each one is a cheap local check of a process
and/or the end of a log file, evaluated every few seconds-to-minutes; the device reports what it saw
(``watch.report`` events). No LLM, no polling from the server, and the log's content never leaves the machine
except for the single matched line of a finish/failure, the small "progress" values the user asked for, and (only when
the user switched it on for that watch) the redacted last lines of the log when the job fails (``context.py``).
"""

from .checks import WatchState, evaluate, validate_spec
from .runner import WatchRunner

__all__ = ["WatchRunner", "WatchState", "evaluate", "validate_spec"]
