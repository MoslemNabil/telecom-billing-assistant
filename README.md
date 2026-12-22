# Telecom Billing Assistant

An AI assistant that explains telecom bills, charges, and offers with grounded citations, and safely books or cancels callbacks with live human agents. Billing data is strictly read-only; the only assistant-initiated writes are callback reservation and cancellation.

## The stack

| Layer | What we use | What it does here |
| --- | --- | --- |
| Language and tooling | Python 3.13 · [uv](https://docs.astral.sh/uv/) | Installs and runs the project |
| Language model | Any OpenAI-compatible server through the `openai` SDK | Explains bills and chooses tools |
| Settings | pydantic-settings | Typed, checked configuration at startup |
| API | FastAPI · Pydantic v2 | Endpoint contracts, validation, one error shape |
| Database | PostgreSQL 17 + pgvector · SQLAlchemy 2 async | Customers, bills, offers, agents, callbacks, tickets, documents, chunks and chats |
| Search | Multilingual E5 embeddings + PostgreSQL full-text search, fused with RRF, reranked by a cross-encoder | Finds T&Cs, offers and bill lines by meaning and exact words |
| Grounded answers | Versioned prompts · structured outputs · citation checks | Every factual answer points at real evidence, or says “I don't know” |
| Agent | Tool loop with an iteration/token guard | Five read tools; two callback tools that wait for an explicit yes |
| Streaming and UI | Server-Sent Events · Streamlit | Status, verified tokens, sources, confirmation cards and final result |
| Containers | Docker Compose | PostgreSQL + pgvector locally |

## How one message travels

```mermaid
flowchart LR
    C([Customer]) --> UI[Streamlit chat<br/>ui/app.py]
    UI -- "POST /chat/stream (SSE)" --> API[FastAPI<br/>app/api]
    API --> AG{{Agent loop<br/>max 5 model calls}}
    AG <--> LLM[(OpenAI-compatible LLM)]
    AG --> READ[get_bill_details<br/>search_policy_docs<br/>check_offer_eligibility<br/>get_usage_summary<br/>check_agent_availability]
    AG --> WRITE[book_agent_callback<br/>cancel_agent_callback]
    READ --> DB[(PostgreSQL + pgvector)]
    WRITE -- "only after explicit yes" --> DB
    READ --> SEARCH[hybrid search<br/>RRF + reranker]
    SEARCH --> DB
    AG -- "status · token · sources · confirm · done" --> UI
```

Billing and policy reads never modify data. A callback tool first produces a database-backed preview. Only a later explicit yes to that preview runs the stored reservation or cancellation with its idempotency key.

## Run it

You need Python 3.13, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cp .env.example .env
# Set POSTGRES_PASSWORD and the matching DATABASE_URL, plus LLM_BASE_URL, LLM_API_KEY and LLM_MODEL.

docker compose up -d postgres
uv sync
uv run python -m app.db.setup
uv run python -m labs.upload_docs
```

Then, in two terminals:

```bash
uv run fastapi dev                         # API: http://localhost:8000/docs
uv run python -m streamlit run ui/app.py   # Chat: http://localhost:8501
```

On PowerShell, use `Copy-Item .env.example .env` for the first command. Never commit `.env`: it holds your API key and database password.

## Labs / verification

With the API running and the sample data loaded:

```bash
uv run python -m labs.billing_flow     # grounded answers, citations and the I-don't-know fallback
uv run python -m labs.callback_flow    # availability, confirmation, reservation, conflict and identity checks
uv run python -m labs.trace            # replay the newest chat from the database
```

## Acknowledgements

This project is an architectural adaptation of the original [clinic-assistant](https://github.com/OmarAmir2001/clinic-assistant) repository by Omar Amir. The original domain, data model, tools, prompts, API and UI were redesigned for telecom billing.
