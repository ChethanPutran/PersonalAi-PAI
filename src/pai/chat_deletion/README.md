# Chat deletion

Deletes a chat session and everything that exists because of it. Design: `design_docs/09_api_and_server/chat_deletion.md` (PAI-API-009).

- `service.py`: `ChatDeletionService`: stop the work, delete the rows (`pai.storage.session_purge`), run the steps, and run them again until all succeed.
- `steps.py`: one repeatable step per place outside the main database. **A new store that keeps anything per chat, request or task gets a step here.**

Tests: `.venv/bin/python -m pytest tests/server/test_chat_deletion.py -q`.
