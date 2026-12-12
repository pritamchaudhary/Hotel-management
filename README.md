# Autonomous Hotel Management System

A Python-based hotel operations agent that manages rooms, guests, housekeeping, repairs, messages, and unexpected operational notices through a REST API.

## Features

- Event-driven processing of bookings, arrivals, checkouts, messages, cleaning, repairs, and notices.
- Constraint-based room assignment using room type, cleanliness, availability, accessibility, and guest comments.
- Preservation of first-floor rooms for guests requiring step-free access.
- Housekeeping scheduling with two cleaners and 30-minute cleaning jobs.
- Repair scheduling with one maintenance worker and 45-minute repair jobs.
- Rule-based multilingual guest-message classification.
- Safety and refund escalation without promising financial compensation.
- Plain-English operational notice parsing, room blocking, guest relocation, and deadline handling.
- API rate limiting, retries with exponential backoff, logging, and state reconciliation.

## Project structure

| File | Responsibility |
| --- | --- |
| `main.py` | Application entry point |
| `config.py` | Configuration and environment loading |
| `api_client.py` | REST API client, authentication, retries, and parsers |
| `models.py` | Hotel state and domain models |
| `orchestrator.py` | Main hotel operations loop |
| `events.py` | Incremental event processing |
| `room_assignment.py` | Room constraints, comments, and scoring |
| `cleaning.py` | Cleaner scheduling and room status updates |
| `repairs.py` | Repair queue and maintenance scheduling |
| `messages.py` | Message classification, replies, and escalation |
| `notice_handler.py` | Notice interpretation and enforcement |
| `test_logic.py` | Unit and mocked integration tests |

## Requirements

- Python 3.11 or newer
- `requests`
- Access to the hotel API and a valid API key

Install dependencies:

```powershell
pip install -r requirements.txt
```

## Configuration

Create a local `.env` file:

```text
HOTEL_API_BASE_URL=https://ai-interview.azzurrohotels.com/api/hotel/v1
HOTEL_API_KEY=your-api-key
```

`.env` is excluded by `.gitignore`. Never commit or publish the API key.

## Run

```powershell
python main.py
```

The program waits for the hotel day to start, initializes rooms and bookings, replays historical events, and then continuously polls for new events until the hotel day ends.

## Test

```powershell
python -m pytest -q
```

The test suite covers room allocation, accessibility, guest comments, cleaning safety, repair prioritization, message escalation, notice handling, event pagination, cancellation safety, and an end-to-end mocked simulation.

## Design decisions

### Event-driven state

The booking report is refreshed periodically and can be stale. The application therefore maintains an event cursor and processes `/events?after=...` incrementally to keep local state current.

### Deterministic decisions

Critical hotel operations use deterministic rules rather than requiring an LLM at runtime. This provides predictable behavior, low latency, and explicit safety and refund guardrails.

### Room allocation

Room selection first applies hard constraints, then scores eligible rooms based on exact room type, guest comments, accessibility, floor preservation, proximity preferences, and room reservations.

### Operational resilience

The API client applies request rate limiting and retries transient network, rate-limit, and server errors. Local state is periodically reconciled with the API's room and booking data.

## Runtime artifacts

- `hotel_run.log`: operational logs
- `run_summary.txt`: final run statistics
- `NOTICE_ALERT.txt`: latest notice and required actions

These runtime artifacts are ignored by Git where appropriate.

## Known limitations

- State is held in memory and reconstructed from API data and events after a restart.
- Rule-based language parsing may require updates for unfamiliar wording.
- A network failure after a mutating request could create ambiguity about whether the server accepted the operation.
- Runtime statistics may not include every action performed during a restart or manual intervention.
