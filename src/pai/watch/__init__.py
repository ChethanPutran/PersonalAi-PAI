"""Watchers: tell the user when a long-running job on one of their devices finishes, fails or gets stuck.

A watch is a small, cheap, local check (is this process alive? what is the end of this log file saying?) that
the DEVICE evaluates on its own and reports back, so nothing polls the server and no LLM runs until a human
needs to hear about it. The server keeps the watch, the latest sample (so "how is my training going?" can be
answered at any time) and sends the push notifications. See ``models.py`` for what a watch can look at.
"""
