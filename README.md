# Read Between the Lines

An AI Conversation Intelligence Assistant that helps users review conversation patterns, maintain evidence-based communication profiles, and generate context-aware reply suggestions.

## Project status

Currently in the foundation stage. Application features have not been implemented yet.

## Planned technology stack

- Frontend: React, TypeScript, and Vite
- Backend: Python, FastAPI, and Pydantic
- Database: PostgreSQL with SQLAlchemy and Alembic
- Vector search: pgvector
- Local language model: Ollama
- Machine learning: scikit-learn
- Testing: pytest and frontend checks
- Development environment: Git and Docker Compose

## Project structure

- `backend/`: API and backend logic
- `frontend/`: web interface
- `data/synthetic/`: synthetic conversation data for demonstrations
- `docs/`: documentation and design decisions
- `infra/`: infrastructure configuration

## Importing WhatsApp chats

Import a chat's `.txt` export (WhatsApp, Export chat, Without media) on the Import page. The file is read once and never stored.

To bring a conversation up to date, import the chat's latest complete export from the same phone. The app finds the conversation's last 20 stored messages in the export (compared by minute, sender and text) and adds only the messages that come after them. Stored messages are never changed or removed, and messages that look identical to stored ones are only added if you choose to.

When it cannot be sure, it asks before importing: for example when new messages look identical to stored ones, when earlier messages read differently (edited or deleted), when the dates are read differently, or when another conversation has the same name and people. A new conversation is created automatically only when no existing conversation could be the same chat.

The Import history page lists every upload and what became of it. Deleting a conversation also deletes its history, so its file can then be imported again.

## Tests

- Backend (in `backend/`): `pytest` runs on SQLite. The PostgreSQL migration and concurrency tests need the disposable test database: `docker compose -f infra/docker-compose.yml --profile test up -d db-test`, then `pytest -m postgres`.
- Frontend (in `frontend/`): `npm run lint`, `npm test` and `npm run build`.

## Privacy

Use synthetic conversation data in public demonstrations. Never commit real credentials or private conversation logs.

## Current environment

- Python: 3.13.5
- Node.js: 22.19.0
- npm: 10.9.3
- Git: 2.40.0

## Next steps

1. Verify the project foundation.
2. Build a minimal FastAPI endpoint.
3. Create a minimal React interface.
4. Add persistence, conversation analysis, retrieval, and personalised reply suggestions incrementally.
