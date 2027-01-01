"""Script plans: the small Python the planning model may write, and the interpreter that works out its values.

Design: PAI-ORCH-042 (overview) and PAI-ORCH-043 (this package, phase P1). Nothing in PAI uses it yet; the compiler
(PAI-ORCH-044) will. The package is pure: no I/O, no model, no ``async``, and it never gives a script to ``exec``,
``eval`` or a subprocess.
"""
