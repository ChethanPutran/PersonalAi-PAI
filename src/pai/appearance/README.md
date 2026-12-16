# pai.appearance — which look clients use (PAI-FE-011)

The app and the user web pages have two looks: `quiet` (the calm modern design, default) and `hud` (the original sci-fi
heads-up display). The admin picks one in Settings (`appearance.look`, reloadable, no restart).

- `current_look(running_settings)`: the configured look, read from `PAIAppContext.running_settings` (updated by
  `POST /system/reload`), the default when unreadable.
- `stamp_look(html, look)`: adds `data-look="<look>"` to a page's `<html>` tag; `site.css` selects on it, so the
  page is styled right before any script runs.
- `GET /api/v1/appearance` (public, `api/routes/appearance.py`): `{"look": "quiet"}`. The Flutter app reads it at start
  and on resume and keeps the last answer for the next start (`lib/appearance/`).

Design: `design_docs/13_frontend/ui_redesign.md`. Tests: `.venv/bin/python -m pytest tests/server/test_appearance_api.py -q`.
