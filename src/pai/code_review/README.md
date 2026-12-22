# pai.code_review: PAI's wiring for the pai-code-review engine

Design: `design_docs/07_observability/code_review.md` (PAI-OBS-008); package split: `pai_code_review_package.md`
(PAI-OBS-013). The engine (discover, chunk, review, quote check, verify, report, resume, the `pai-code-review` command) is the
standalone package `packages/pai-code-review` (import `pai_code_review`, standard library only, imports nothing from PAI);
read its README for how the engine works and how to use it elsewhere.

What stays here, because it needs PAI:

- `service.py`: `ReviewService` (one active run at a time, run folders under `<admin.history_dir>/code_review/<id>/`, allowed
  roots = the repository PAI runs from plus `PAI_CODE_REVIEW_ROOTS`, audit hook) and `RouterLLM` (the engine's `LLM` on top
  of PAI's `LLMRouter`, route `llm_routes.admin_code_review`; usage counted as the admin who started the run through
  `pai.llm.cost.current_user`). The `admin` verifier mode hands findings to the Admin AI.
- `src/pai/api/routes/dev_code_review.py`: `/system/dev/code-review/*`. Dev tool: every route is 404 unless
  `admin.dev_tools` (or `PAI_ADMIN_DEV_TOOLS=1`) AND `app.environment == "development"`, and admin only.
- Admin panel, Develop, **Code Review** (`api/admin/static/js/views/code_review.js`, `code_review_model.js`): fill the form,
  Start; watch progress; Stop / Resume; read or download the report.

Terminal: `.venv/bin/pai-code-review run|resume|report` (installed with PAI, since PAI depends on the package).

Tests: `.venv/bin/python -m pytest packages/pai-code-review/tests tests/code_review -q`;
`node --test tests/admin/js/code_review_model.test.mjs`.
