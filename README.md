# Read Between the Lines

An AI Conversation Intelligence Assistant that helps users review conversation patterns, maintain evidence-based communication profiles, and generate context-aware reply suggestions.

## Project status

Early preview, in development. What works now:

- Accounts: sign up, log in and log out.
- Importing WhatsApp chat exports as conversations, which you can read, bring up to date with newer exports, and delete. The Import history page lists every upload.
- Profiles for each conversation's participants and for the relationship: "You are", your own notes, and measured interaction facts.
- An Analyze page that parses a pasted chat and lists its reply intervals. It is a demo: its interpretations and suggested next steps are fixed text, not generated.

Retrieval and personalised reply suggestions are not built yet, and pgvector, Ollama and scikit-learn from the planned stack are not used yet.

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

## Profiles

Each conversation has a profile for every participant, and one for the relationship as a whole. As a heuristic, the app treats a sender name longer than 2,000 bytes (UTF-8) as malformed for profile creation: it is still listed with its message count, but it gets no profile and can't be chosen as "You are".

- **You are:** pick yourself in the conversation's participant list. The choice is saved, and your own profile is shown as "About you".
- **Your notes:** add notes about a participant or the relationship, each with a category (communication preference, interaction pattern, background, relationship context) and a setting (online, in person, general). A note has 1 to 500 characters (Unicode code points), not counting spaces and line breaks at its start or end. Editing a note keeps the earlier version in its history. Deleting a note removes it with its whole history.
- **Measured facts:** four interaction patterns calculated from the messages. You can't edit them. Importing new messages doesn't recalculate them: that happens the next time you open a profile in that conversation, or when you select "Update now" on a participant's profile. A new version is kept only when a value changes. A fact is left out when there isn't enough data for it.

| Fact | How it is calculated | Shown when |
|---|---|---|
| Message share | The participant's messages as a whole percentage of everyone's | 10+ messages in the conversation |
| Typical message length | The median length of the participant's messages, in characters as stored (Unicode code points: emoji and accents can count as more than one) | 10+ of their messages |
| Interaction sessions started | A session starts at the first message, and at any message 6 or more hours after the previous one; the start counts for that message's sender. This counts who wrote first; it doesn't measure interest or effort | 5+ sessions in the conversation |
| Median reply time | From the last message of one person's turn to the first message of the next person's, when that is 0 to 12 hours; a separate median for each participant | 10+ such replies from them |

All four count people's messages only, in export order; system messages are ignored. Values are rounded half up to whole numbers. Times are the clock times written in the export, which have no time zone, so daylight-saving changes, time-zone changes and wrong device clocks can't be detected or corrected. A gap that spans one is off by its size, and a negative gap is left out.

Profile data is stored in the `participants` and `profile_facts` tables, which database migration 0004 adds. Downgrading the database below 0004 drops both tables and deletes all profile data: "You are" choices, notes with their history, and measured facts. Conversations, messages and the import history are kept. After upgrading again, measured facts are recalculated the next time a profile is opened, but notes and "You are" choices are lost unless you restore a backup.

## Tests

- Backend (in `backend/`): `pytest` runs on SQLite, including the concurrency tests on a file-based SQLite database. The PostgreSQL migration and concurrency tests need the disposable test database: `docker compose -f infra/docker-compose.yml --profile test up -d db-test`, then `pytest -m postgres`.
- Frontend (in `frontend/`): `npm run lint`, `npm test` and `npm run build`.

## Privacy

Use synthetic conversation data in public demonstrations. Never commit real credentials or private conversation logs.

## Current environment

- Python: 3.13.5
- Node.js: 22.19.0
- npm: 10.9.3
- Git: 2.40.0

## Next steps

- Known issues from browser testing, not fixed yet:
  - When the same message should be announced twice in a row, for example "Note added." after adding two notes, only the first is announced.
  - When deleting a note is refused because another tab changed or deleted it, focus is lost.
  - Logging out in one tab does not sign out other open tabs.
- Not built yet: retrieval and personalised reply suggestions.
