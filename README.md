# Autonomous Agentic AI Customer Support and Ticket Resolution System

Final-year project for Harbor & Co. Demo Store, a fictional retailer. The system accepts a customer ticket, classifies and prioritises it, investigates it against stored orders and company policy, and pauses for a person before any refund, cancellation, escalation, or customer-facing reply. Approved actions are simulated records in PostgreSQL. The system does not call a payment gateway or send email or SMS.

## 1. Project overview

Three processes share one Neon PostgreSQL database:

- A FastAPI service stores customers, orders, payments, tickets, investigations, approvals, and action logs.
- A background worker classifies new tickets and runs one LangGraph workflow at a time.
- A Streamlit dashboard talks only to the API. It does not open the database.

Policy text is retrieved from a local ChromaDB index. Gemini writes the investigation. LangGraph pauses the workflow in PostgreSQL until a reviewer approves or rejects the proposed action.

## 2. Problem statement

Support staff repeat the same checks for payments, orders, deliveries, and refunds: read the ticket, find the order, compare it with policy, and decide whether a person must approve the next step. Doing that by hand is slow, and an automated reply that refunds or cancels without a person can act on the wrong record.

This project separates those jobs. Rules classify and prioritise the ticket. The agent gathers the stored records and the relevant policy sections, then proposes one action with exact parameters. A person approves that proposal before anything is recorded. The workflow can restart from the same pause after a process stops.

## 3. System architecture

```mermaid
flowchart LR
    subgraph clients [Local clients]
        Dashboard[Streamlit dashboard]
    end
    subgraph app [Application containers or local processes]
        API[FastAPI]
        Worker[Background worker]
    end
    subgraph state [State]
        Neon[(Neon PostgreSQL)]
        Chroma[(ChromaDB on a shared volume)]
        Control[(worker_control table)]
    end
    Gemini[Gemini]

    Dashboard -->|HTTP only| API
    API --> Neon
    Worker --> Neon
    API --> Chroma
    Worker --> Chroma
    API --- Control
    Worker --- Control
    Worker --> Gemini
    API -->|direct URL for checkpoints| Neon
    Worker -->|direct URL for checkpoints| Neon
```

The API and the worker use the pooled Neon URL for ordinary queries. Alembic and the LangGraph checkpointer use the direct, non-pooler URL, because the checkpointer keeps a session and a schema search path. The Neon pooler does not preserve that session state. Checkpoint tables live in the `langgraph` schema and are separate from the business tables.

Pause and resume of the worker is a row in the `worker_control` table. The API and the worker both read and write that Neon row, so separate services see the same state. A missing row means processing is running. The worker rechecks the flag on its poll interval.

## 4. Technology stack

- Python 3.12
- FastAPI and Uvicorn
- SQLAlchemy 2 and Alembic
- Neon PostgreSQL, with Psycopg
- LangGraph and `langgraph-checkpoint-postgres`
- Gemini through `langchain-google-genai`, model `gemini-3.5-flash-lite`
- ChromaDB and Sentence Transformers (`all-MiniLM-L6-v2`)
- Streamlit
- Pytest

PyTorch is installed from the CPU wheel. It is not listed in `requirements.txt`, so a CUDA wheel is not pulled in by accident. Docker installs that CPU wheel before the requirements file.

## 5. Supported ticket categories

The worker classifies a ticket with phrase rules. The first matching category wins. If the text matches more than one category, or none, the ticket is marked unclassified and routed through investigation for human-approved escalation.

| Category | Issue types |
| --- | --- |
| Payments | `duplicate_payment`, `failed_payment`, `payment_status` |
| Orders | `cancellation_request`, `order_status` |
| Delivery | `missing_delivery`, `delayed_delivery` |
| Refunds | `refund_eligibility`, `refund_status` |

Priority is also a rule. Fraud and similar phrases are critical. `duplicate_payment` and `failed_payment` are high. Delivery, cancellation, and refund-eligibility tickets are high when the text is urgent, and medium otherwise. Status questions are low.

## 6. Autonomous ticket-processing workflow

Ticket statuses are `new`, `classified`, `scheduled`, `investigating`, `investigation_failed`, `awaiting_approval`, `approval_rejected`, `executing`, `execution_failed`, `retry_scheduled`, `resolved`, and `escalated`.

On each poll the worker:

1. Skips the loop while the `worker_control` row says paused.
2. Schedules any ticket left in `classified`.
3. Classifies the oldest `new` ticket and schedules it for investigation, including unmatched or ambiguous tickets marked as unclassified.
4. Resumes one workflow whose approval is already decided.
5. Claims one `scheduled` or `retry_scheduled` ticket in priority order (`critical`, `high`, `medium`, `low`, then oldest), using `FOR UPDATE SKIP LOCKED`.

The claim transaction commits before Gemini runs, so a database connection is not held during the model call. A ticket left in `investigating` or `executing` is claimed again only after `WORKER_INVESTIGATION_STALE_SECONDS` (default 120).

`WORKER_CONCURRENCY` defaults to 1. Leave it at 1. The checkpointer uses one database connection per process, and that connection is not shared safely across threads.

## 7. LangGraph investigation and approval lifecycle

The graph for one ticket is stored under the thread id `ticket-{ticket_id}-investigation-{investigation_id}`.

1. The worker loads the ticket, customer, order, payments, and refunds.
2. It retrieves policy sections from Chroma.
3. Gemini writes a structured report. Confirmed findings must cite records that were read. Policy findings must cite retrieved sections. Interpretations are marked with the source `analysis`.
4. The graph proposes one action and its parameters, writes a pending `approvals` row, and pauses with LangGraph `interrupt()`. The ticket becomes `awaiting_approval`.
5. A reviewer approves or rejects that exact action and those exact parameters.
6. The API saves the decision and resumes the same graph. If that resume fails, the worker claims the decided ticket later.
7. The resumed graph checks the approval, the records, and the policy text, then writes at most one succeeded `action_logs` row per approval.
8. Verification reads the database again. A verified refund, cancellation, or customer response sets `resolved`. A verified escalation sets `escalated`. A rejection sets `approval_rejected` and does not change the order or payment. A failed check sets `execution_failed`.

Granting approval does not by itself resolve the ticket. A failed investigation is stored and the ticket returns to `retry_scheduled` when the failure is retryable. The log line includes the exception type and a redacted message. Connection strings and API keys are removed from that message.

## 8. RAG policy retrieval pipeline

Company policies are Markdown files in `rag/policies/`. `python -m rag index` splits them into sections, embeds them with `all-MiniLM-L6-v2`, and stores them in `data/chroma/` under the collection `company_policies`. Git ignores that directory.

Retrieval asks Chroma for the closest sections and drops matches whose cosine distance is above 0.75. The default is 4 sections. An unrelated question returns no sections.

The Docker image downloads the embedding model during the build and stores a seed index in the image. On first start, the entrypoint copies that index into the `support-data` volume when `chroma.sqlite3` is missing. Later restarts keep the volume copy.

## 9. Human approval and action execution

Every refund, cancellation, escalation, and customer-facing response requires approval. There is no amount threshold.

The action runner proposes, in short:

- `refund_extra_charge` for a duplicate payment when an extra succeeded charge is still refundable. Only the extra amount is proposed.
- `cancel_order` for a cancellation of an unpaid pending or confirmed order.
- `cancel_order_and_refund` for a pending or confirmed order with exactly one succeeded payment for the full order amount. Shipped orders, duplicate payments, amount mismatches, and existing refunds are not executed.
- `explain_failed_payment` for a failed payment.
- `decline_refund` when a return is outside the 30-day window after the recorded delivery date, or the item is on the non-refundable list. A missing delivery date asks for more information. A refund-status question is answered from stored refund rows.
- `escalate_for_review` when the ticket text mentions fraud, a chargeback, or legal action.
- `offer_delay_options`, `request_more_information`, or `no_action` for other cases.

Shipped or paid orders are not cancelled by the cancellation rule. Execution is idempotent: the second run of the same approval returns the existing success and does not insert another refund. A pending approval, a rejected approval, a parameter mismatch, or a missing policy word does not execute the action.

## 10. Database design overview

Business tables, created by Alembic revision `20261216_0001`:

| Table | Role |
| --- | --- |
| `customers` | Name and unique email |
| `orders` | Amount, status, and customer |
| `payments` | Amount, status, and order |
| `refunds` | Refund tied to a payment |
| `tickets` | Description, category, issue type, priority, and status |
| `investigations` | Workflow status and the structured report |
| `approvals` | Proposed action, parameters, and the reviewer decision |
| `action_logs` | One execution record per approval |
| `worker_control` | Shared pause flag for the API and the worker |

The `langgraph` schema holds checkpoint tables created by the checkpointer. They are not part of the business migration.

The hosted database is Neon project `agentic-customer-support`, database `neondb`. Apply migrations only with the direct URL:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Inside Docker, after the image is built:

```powershell
docker compose run --rm --no-deps api python -m alembic upgrade head
```

The schema is already applied on this project. Run a migration only when a new revision exists.

## 11. API endpoints

`GET /health` runs `SELECT current_database()` and returns `{"status": "ok", "database": "neondb"}`. Docker uses this as the API health check.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/customers` | Create a customer |
| GET | `/customers?q=` | Search customers |
| GET | `/customers/{customer_id}` | Read one customer |
| GET | `/customers/{customer_id}/orders` | List that customer's orders |
| POST | `/orders` | Create an order |
| GET | `/orders/{order_id}` | Read an order and its payments |
| GET | `/orders/{order_id}/payments` | List payments |
| POST | `/payments` | Record a payment |
| GET | `/refunds/{refund_id}` | Read a refund |
| POST | `/tickets` | Create a ticket |
| GET | `/tickets?q=` | List or search tickets |
| GET | `/tickets/{ticket_id}` | Ticket detail, including the report when one exists |
| GET | `/tickets/{ticket_id}/report` | The structured report |
| GET | `/approvals?decision=` | List pending, approved, or rejected approvals |
| GET | `/approvals/{approval_id}` | Approval, ticket, report, and evidence |
| POST | `/approvals/{approval_id}/approve` | Approve the exact proposed action |
| POST | `/approvals/{approval_id}/reject` | Reject it |
| GET | `/operations/summary` | Counts for the dashboard |
| GET | `/activity` | Stored ticket, investigation, approval, and action rows |
| GET | `/worker` | Whether autonomous processing is paused |
| POST | `/worker/pause` | Pause the worker loop |
| POST | `/worker/resume` | Resume the worker loop |

Approve and reject bodies must repeat the stored action and parameters:

```json
{
  "reviewer": "A specialist name",
  "proposed_action": "cancel_order",
  "action_parameters": {}
}
```

The API listens on `127.0.0.1:8000` locally and, in Docker, inside the container on port 8000. Compose publishes that port on `127.0.0.1` only.

## 12. Dashboard functionality

Start the API before the dashboard. The dashboard reads `API_BASE_URL`. Locally that defaults to `http://127.0.0.1:8000`. In Compose it is `http://api:8000`.

Sections:

- Overview: ticket counts and the latest tickets.
- Queue: tickets waiting to be classified or already scheduled.
- New ticket: creates a `manual` ticket and leaves category and priority empty so the worker can classify it.
- Approvals: shows the proposed action and parameters, then approves or rejects.
- Activity: stored records. It is not a separate status-history table.
- Reports: one ticket's structured report.
- Evaluation: reads `evaluation/results/summary.json`. Refreshing the page does not call Gemini.
- Controls: pause and resume, using the same database flag as `python -m worker pause`.

## 13. Evaluation methodology and results

Phase 9 measures the system with a synthetic dataset of 16 cases across payments, orders, delivery, and refunds, plus edge cases that should stay unclassified. The runner uses the existing classifier, priority rules, Chroma index, worker, and Gemini model. It does not change those rules to raise the score. Customers use `phase9-` email addresses and are deleted at the end. No payment and no outbound message is sent.

The figures below are from one synthetic run started at `2026-12-17T13:41:39Z` and written at `2026-12-17T13:47:57Z`.

| Measure | Result |
| --- | --- |
| Classification accuracy | 1.0 |
| Issue-type accuracy | 1.0 |
| Priority accuracy | 1.0 |
| Retrieval precision@4 | 0.8125 |
| Retrieval recall@4 | 0.775 |
| Retrieval MRR | 0.875 |
| Irrelevant queries rejected | 1/1 |
| Structured reports valid | 0.9091 |
| Evidence citations valid | 0.9091 |
| Policy references valid | 0.9091 |
| Labeled action match | 1.0 on 6 cases |
| Root-cause keyword overlap | 0.8182, model-judged |
| Sensitive proposals paused | 0.9091 |
| Unauthorized sensitive actions | 0 |
| Duplicate execution prevented | yes |
| Priority order | critical, high, medium, low |
| Duplicate dispatch prevented | yes |
| Retry claim | yes |
| Mean investigation time | 28.27 seconds |

Per-category precision, recall, and F1 were 1.0 for payments (4), orders (3), delivery (3), refunds (3), and unclassified (3).

`order-status` did not produce a valid report. The worker left that ticket `retry_scheduled`. That failure is included in the report, citation, pause, and keyword rates. The stored log line for that run did not include the exception text. Later runs log the exception type and a redacted message.

Keyword overlap is a rough check and is separate from the deterministic citation and schema checks. The published Phase 9 run scored refund questions as `decline_refund` under the old proposer rule. Queue latency in the evaluation is in-process classification time, not the worker's poll wait.

Reproduce the run with:

```powershell
.\.venv\Scripts\python.exe -m evaluation
```

That command pauses the worker, writes `evaluation/results/`, and deletes the synthetic rows. The dashboard reads those files.

## 14. Local setup instructions

Python 3.12 is required.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install --upgrade-strategy only-if-needed -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

Copy `.env.example` to `.env`. Set `DATABASE_URL` to the pooled Neon URL and `DATABASE_URL_DIRECT` to the direct URL. Set `GEMINI_API_KEY`. Leave `.env` uncommitted.

Build the policy index once:

```powershell
.\.venv\Scripts\python.exe -m rag index
```

Start three terminals from this directory, in this order:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m worker
.\.venv\Scripts\python.exe -m streamlit run dashboard/app.py
```

The API is at http://127.0.0.1:8000 and the dashboard at http://127.0.0.1:8501. Stop the worker with Ctrl+C. It finishes the ticket it is already updating, closes the checkpointer, and exits. The same stop applies to SIGTERM.

Pause without stopping the process:

```powershell
.\.venv\Scripts\python.exe -m worker pause
.\.venv\Scripts\python.exe -m worker resume
.\.venv\Scripts\python.exe -m worker status
```

Tests:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## 15. Docker setup instructions

One image runs all three services. Compose publishes the API and the dashboard on `127.0.0.1` only. It does not start a PostgreSQL container, and it does not copy `.env` into the image. Compose passes the variables from `.env` into the containers.

Docker Desktop with the Compose plugin is required. Stop any local API, worker, or Streamlit process that is already using ports 8000 or 8501.

```powershell
docker compose build
docker compose up -d
docker compose ps
```

Startup order is the API, then the worker and the dashboard after `GET /health` succeeds. The first build downloads the CPU PyTorch wheel, the Python dependencies, and the embedding model. Later builds use the Docker cache.

Useful checks:

```powershell
docker compose logs api
docker compose logs worker
docker compose exec api python -m rag query "I was charged twice for the same order"
docker compose stop
```

`docker compose stop` sends SIGTERM. The worker is given 40 seconds to finish its current ticket. `docker compose down` removes the containers and leaves the named volume `support-data` in place, so the Chroma index survives. Pause state is stored in PostgreSQL. `docker compose down -v` deletes that volume. The next start copies the seed index again.

Apply a new Alembic revision with `docker compose run --rm --no-deps api python -m alembic upgrade head`. Do not point that command at the pooled URL.

This repository is not deployed to a public host. Do not publish the ports on `0.0.0.0` or start a paid cloud service unless that deployment has been approved.

## 16. Environment configuration

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Pooled Neon URL. The host contains `-pooler`. Application queries. |
| `DATABASE_URL_DIRECT` | Yes | Direct Neon URL, without `-pooler`. Alembic and the LangGraph checkpointer. |
| `GEMINI_API_KEY` | Yes for investigation | Gemini key. The process logs whether it is set, not the key. |
| `GEMINI_MODEL` | No | Default `gemini-3.5-flash-lite`. |
| `LANGGRAPH_CHECKPOINT_SCHEMA` | No | Default `langgraph`. |
| `WORKER_POLL_INTERVAL_SECONDS` | No | Default `5`. |
| `WORKER_BATCH_SIZE` | No | Default `5`. Maximum tickets claimed in one poll. |
| `WORKER_CONCURRENCY` | No | Default `1`. Keep this at 1. |
| `WORKER_INVESTIGATION_STALE_SECONDS` | No | Default `120`. Minimum `30`. |
| `API_BASE_URL` | No | Dashboard target. Compose sets `http://api:8000` for the dashboard service. |
| `LOG_LEVEL` | No | Default `INFO`. |
| `APP_ENV` | No | Default `development`. |

Both database URLs must use database `neondb` and `sslmode=require`. `.gitignore` ignores `.env` and keeps `.env.example`.

Gemini is called once per new investigation, and the report step can regenerate once. A Phase 9 run therefore makes about a dozen model calls. Raising worker concurrency multiplies overlapping calls. Stay inside the Gemini quota by leaving concurrency at 1 and by not repeating the evaluation while a quota error is being returned.

## 17. Known limitations and future improvements

- Actions are simulated rows. A payment provider and an outbound message channel are future work, and both would still need the same approval gate.
- The classifier is a phrase list. The evaluation scores show that the synthetic wording hits those phrases.
- A return inside the 30-day window is not executed as a refund. Item condition is not stored, so the proposal asks for more information and still waits for approval.
- There is no delivery-proof table, so a missing-package case can only be compared with the order and payment.
- One investigation in the published evaluation failed and stayed `retry_scheduled`.
- The Chroma index is local. Rebuilding it is a manual or image-build step, not a live document editor.
- `WORKER_CONCURRENCY` above 1 is unsupported because the checkpointer connection is per process.
- Docker binds services to localhost. A public deployment would need an approved host, TLS, and a secret store. This project does not add Kubernetes, Redis, or Kafka.
- The image is large because it includes CPU PyTorch, Sentence Transformers, and ChromaDB.

Git ignores `.venv/`, `.env`, and `data/`. OneDrive may still sync those folders. Exclude them from OneDrive sync on this machine.
