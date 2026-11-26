## What and why

<!-- One or two sentences on what this changes and why. Link the Trello card. -->

## Definition of Done

- [ ] Acceptance criteria met (SRS section: )
- [ ] Unit/API tests added or updated, and passing
- [ ] Code review approved
- [ ] Docs/README updated

The card's last item, **Merged to main**, is ticked on the board after the merge.

## How to check

```bash
uv run ruff check . && uv run ruff format --check .
uv run alembic upgrade head && uv run alembic check
uv run pytest
```

<!-- Plus any manual steps: which page, which seed account, what you should see. -->
