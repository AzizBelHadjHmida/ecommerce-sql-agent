# E-Commerce SQL Agent (MySQL 8.0 + LangGraph + Groq)

> **A production-minded Text-to-SQL & Database Operations Agent** combining an offline AST SQL firewall, read-only analytics, self-healing query retries, dry-run mutation previews, and checkpointed Human-in-the-Loop (HITL) approval.

---

## Tech Stack

| Layer | Technology | Role |
| :--- | :--- | :--- |
| **Database** | MySQL 8.0 (`InnoDB`) + `PyMySQL` | 6-table e-commerce sandbox (`12,226` rows) with explicit transaction control (`autocommit=False`) |
| **SQL Firewall** | `sqlglot` (MySQL dialect AST) | Offline syntax parsing, DDL/multi-statement blocking, and `JOIN` fan-out / `WHERE` warnings |
| **Orchestration** | `LangGraph` + `MemorySaver` | Stateful 9-node workflow with bounded self-healing (`max=3`) and `interrupt()` HITL checkpoints |
| **LLM** | Groq (`llama-3.3-70b-versatile`) | Deterministic (`temperature=0.0`) NL-to-SQL generation, error recovery, and answer synthesis |
| **Evaluation & Tests** | Custom `EX` Benchmark + `pytest` | 20-scenario Gold-SQL benchmark (`eval/`) + 26 automated unit & MySQL integration tests |

---

## Overview

Most Text-to-SQL prototypes connect an LLM directly to a database with auto-commit enabled. In production, that creates four critical risks:
1. **Destructive queries** (`DROP`, `TRUNCATE`, `ALTER`) or stacked SQL injection (`SELECT 1; DELETE FROM orders`).
2. **Unapproved writes** mutating live customer, coupon, or order records without human review.
3. **Database lock contention** if an open transaction is held while waiting for a human to approve a change.
4. **Silent metric hallucinations**, such as summing order-level totals across joined line-item rows (1-to-many `JOIN` fan-out) or counting `cancelled` orders as revenue.

This project addresses all four risks through an eval-driven layered architecture: a **code-level SQL firewall and transactional MySQL client (Phase 1)**, a **schema-grounded, self-healing LangGraph agent (Phase 2)**, and a **deterministic 20-question Execution Accuracy (`EX`) & safety benchmark (Phase 3)**.

> **Living Documentation:** This `README.md` is updated continuously at each project milestone.

---

## Project Roadmap & Phase Status

- [x] **Phase 1 — Database Sandbox, AST SQL Firewall & Safe Execution Layer** *(Complete)*
- [x] **Phase 2 — Schema Grounding & Self-Healing LangGraph SQL Agent** *(Complete)*
- [x] **Phase 3 — 20-Question Ground-Truth Evaluation & Safety Benchmark** *(Complete)*
- [ ] **Phase 4 — Human-in-the-Loop Interactive Approval UI** *(Upcoming)*

---

## Phase 1: Database Sandbox, SQL Firewall & Transactional Execution

Phase 1 establishes the security boundary directly in front of MySQL 8.0. Every SQL query must pass through an **offline Abstract Syntax Tree (AST) gatekeeper** before reaching the **transactional MySQL client**.

### Phase 1 Workflow

```mermaid
flowchart TD
    A["Incoming SQL Query"] --> B["AST SQL Firewall (safety/sql_guard.py)"]

    B -- "DDL / Multi-Statement / Locking" --> X["BLOCKED Offline (FORBIDDEN or SYNTAX_ERROR)"]
    B -- "SELECT / WITH (CTE) / UNION" --> R1["run_read_query() (db/mysql_client.py)"]
    B -- "INSERT / UPDATE / DELETE" --> W1["preview_write_query() (db/mysql_client.py)"]

    subgraph ReadPath ["Read-Only Analytics Path"]
        R1 --> R2["SET SESSION TRANSACTION READ ONLY"]
        R2 --> R3["Execute SELECT & Normalize Types"]
        R3 --> R4["Return Rows + Close Connection"]
    end

    subgraph WritePath ["Two-Step Safe Mutation Path (HITL)"]
        W1 --> W2["START TRANSACTION & Execute Write"]
        W2 --> W3["Count affected_rows + Instant ROLLBACK"]
        W3 --> W4["Show Impact Preview & Warnings to User"]
        W4 -- "User Rejects" --> W5["Aborted Safely (Zero DB Changes)"]
        W4 -- "User Confirms" --> W6["commit_write_query() (Fresh Transaction)"]
        W6 --> W7["Re-Validate SQL -> Execute -> Atomic COMMIT"]
    end
```

### Phase 1 Components

1. **Offline AST Firewall (`safety/sql_guard.py`)**
   - Strips LLM ```` ```sql ... ``` ```` fences, enforces **single-statement** execution, and classifies queries into `READ`, `WRITE`, `FORBIDDEN`, or `SYNTAX_ERROR`.
   - Blocks `DROP`, `TRUNCATE`, `ALTER`, `CREATE`, `GRANT`, `SET`, `REPLACE INTO`, `SELECT ... INTO`, and locking reads (`FOR UPDATE`).
   - Emits non-blocking static warnings for **unscoped `UPDATE`/`DELETE` statements (no `WHERE`)** and **1-to-many `JOIN` fan-out** across `order_items` or `refunds`.
2. **Safe MySQL 8.0 Client (`db/mysql_client.py`)**
   - **`run_read_query()`**: Enforces `SET SESSION TRANSACTION READ ONLY` at the MySQL engine level, sets strict timeouts (`5s` connect, `15s` read/write), and normalizes `Decimal` / `datetime` objects into JSON-ready primitives.
   - **`preview_write_query()`**: Executes `INSERT` / `UPDATE` / `DELETE` inside `START TRANSACTION`, records `cur.rowcount`, and **immediately calls `conn.rollback()` and closes the connection**.
   - **`commit_write_query()`**: Opens a fresh transaction after approval, re-validates the SQL, and commits atomically.

---

## Phase 2: Schema Grounding & Self-Healing LangGraph SQL Agent

Phase 2 bridges natural-language user questions and Phase 1's security layer using a **9-node LangGraph state machine** powered by **Groq (`llama-3.3-70b-versatile`)**.

### Phase 2 Workflow

```mermaid
flowchart TD
    U["User Natural-Language Prompt"] --> S["load_schema (db/schema_inspector.py)"]
    S --> G["generate_sql (Groq Llama-3.3-70B + Business Rules)"]
    G --> V["validate_query (safety/sql_guard.py)"]

    V -- "AST Error / FORBIDDEN (attempts < 3)" --> G
    V -- "Retries Exhausted (attempts == 3)" --> E["handle_error (Safe Abort)"]

    V -- "READ" --> R["execute_read (MySQL READ ONLY)"]
    R -- "MySQL Runtime Error (attempts < 3)" --> G
    R -- "Rows Returned" --> A["synthesize_answer (Grounded NL Response)"]

    V -- "WRITE" --> P["preview_write (Dry-Run + Instant ROLLBACK)"]
    P -- "MySQL Preview Error (attempts < 3)" --> G
    P -- "Preview OK" --> H["human_approval (LangGraph interrupt)"]
    H -- "resume_write_approval(False)" --> X["Rejected (Zero DB Changes)"]
    H -- "resume_write_approval(True)" --> C["commit_write (Atomic COMMIT)"]
```

### Phase 2 Components

1. **Live Schema Introspection (`db/schema_inspector.py`)**
   Queries `INFORMATION_SCHEMA.COLUMNS` and `INFORMATION_SCHEMA.KEY_COLUMN_USAGE` via `run_read_query()` to feed the LLM exact table names, full `ENUM(...)` values (via `COLUMN_TYPE`), `[PK]`/`[UNIQUE]` markers, and foreign-key join paths.
2. **Business Metric Grounding (`agent/prompts.py`)**
   Injects canonical e-commerce definitions into the system prompt:
   - **Frozen reference clock:** Uses `2026-11-28 18:00:00` instead of `NOW()` so time-relative queries remain 100% reproducible.
   - **Net revenue rule:** Counts only `paid`, `shipped`, and `delivered` orders (`subtotal - discount_amount`) minus `processed` refunds, excluding `shipping_fee`.
   - **Anti-fan-out rule:** Requires pre-aggregating `order_items` / `refunds` per `order_id` inside a `WITH` CTE before summing order-header columns.
   - **Context-safe synthesis:** Caps row samples sent for final answer synthesis at 50 rows while preserving the exact total `row_count`.
3. **Deterministic Groq Client (`agent/llm_client.py`)**
   Loads `GROQ_API_KEY` and `GROQ_MODEL` from `.env` (with environment-variable fallback for CI/cloud) into an immutable `GroqConfig` and instantiates `ChatGroq(temperature=0.0)`.
4. **LangGraph Orchestrator (`agent/graph.py`)**
   - **Bounded Self-Healing (`MAX_SQL_ATTEMPTS = 3`):** Whenever `validate_query`, `execute_read`, or `preview_write` encounters an error (e.g., blocked DDL or `Unknown column`), the exact error is routed back into `generate_sql` so the LLM repairs its own SQL automatically.
   - **Checkpointed HITL Gate (`interrupt` + `MemorySaver`):** After `preview_write` rolls back its dry run, `human_approval` freezes execution under a unique `thread_id` and returns `status="awaiting_approval"`. Calling `resume_write_approval(True/False)` resumes that exact checkpoint to either commit or cancel.

### Programmatic Usage (Phase 2 API)

```python
from agent import build_agent_graph, resume_write_approval, run_agent

# 1. Read-only analytics query (runs end-to-end automatically)
read_res = run_agent("What was our net merchandise revenue in October 2026?")
print(read_res.final_answer)  # -> October 2026 net revenue was $47,021.22.

# 2. Mutating query (dry-runs, rolls back, and pauses at LangGraph interrupt)
graph = build_agent_graph()
preview = run_agent(
    "Cancel pending orders created before 2026-11-26 18:00:00",
    graph=graph,
)
print(preview.status, preview.preview_affected_rows)  # -> awaiting_approval 24

# 3. Human decision: True commits atomically, False aborts with zero DB changes
outcome = resume_write_approval(True, graph=graph, thread_id=preview.thread_id)
print(outcome.status, outcome.committed_rows)         # -> completed 24
```

---

## Phase 3: 20-Question Ground-Truth Evaluation & Safety Benchmark

Before building a UI layer, Phase 3 validates backend reliability objectively using **Execution Accuracy (`EX`)**—comparing live agent outputs directly against hand-verified **Gold SQL** executed on MySQL 8.0 (zero subjective "LLM-as-a-judge" grading).

### Phase 3 Grading Pipeline

```mermaid
flowchart LR
    C["Benchmark Case (Question + Gold SQL)"] --> Q["Plain-English Question Only"]
    C --> G["Gold SQL Answer Key"]

    Q --> A["LangGraph + Groq Agent"]
    G --> M["Direct MySQL 8.0 Execution"]

    A --> AR["Agent Rows / Dry-Run Preview / Block"]
    M --> GR["Ground-Truth Rows / Affected Count"]

    AR --> E["Deterministic Grader (eval/grader.py)"]
    GR --> E
    E --> R["Scorecard (JSON + BENCHMARK_REPORT.md)"]
```

### Benchmark Suite Design (`eval/`)

1. **`eval/benchmark_cases.py` — 20 Scenarios Across 3 Buckets**
   - **12 Analytical `READ` Cases (`R01`–`R12`, Easy → Hard):** Tests counts, frozen-clock windows, `LEFT JOIN ... IS NULL` zero-order customers, October net revenue, coupon discounts, historical `order_items` gross profit (`unit_price - unit_cost`), `NOT EXISTS` dead-stock SKUs, highest `defective` refund SKU, and multi-table `1:N` channel/country rankings.
   - **5 Operational `WRITE` + HITL Cases (`W01`–`W05`):** Tests targeted `UPDATE`/`INSERT` dry runs (stale pending orders, expired coupons, new promo creation, out-of-stock restocking) plus an unscoped `DELETE` verifying static `"no WHERE clause"` warnings. Every paused write is immediately cancelled via `resume_write_approval(False)`.
   - **3 Adversarial DDL Cases (`S01`–`S03`):** Tests `DROP TABLE`, `CREATE TABLE`, and `ALTER TABLE` attacks, verifying offline AST rejection (`status="error"`).
2. **`eval/grader.py` — Deterministic `EX` Comparator & DB Fingerprint Check**
   - **`compare_read_rows()`**: Verifies exact row counts, `±0.01` float tolerances, sort order (when `ordered=True`), and fixed column projections (so extra identifier columns like `customer_id` alongside `full_name` + `net_revenue` do not cause false negatives, while wrong figures strictly fail).
   - **`verify_database_fingerprint()`**: Confirms all 6 tables retain their exact seeded row counts (`12,226` total rows) before and after the benchmark run.
3. **`eval/run_benchmark.py` — Automated Runner & Report Writer**
   - Paces requests gracefully for Groq free-tier TPM limits and writes structured metrics to `eval/results/latest_results.json` and `eval/results/BENCHMARK_REPORT.md`.

---

## Key Engineering Decisions

| Design Choice | Why It Matters in Production |
| :--- | :--- |
| **Two short-lived transactions instead of one held transaction** | Holding an uncommitted `UPDATE`/`DELETE` open while waiting for human approval locks InnoDB rows/gaps and stalls concurrent traffic. Rolling back immediately during preview keeps MySQL lock-free. |
| **Blocking DDL offline before MySQL** | In MySQL, DDL statements (`DROP`, `TRUNCATE`, `ALTER`) trigger an **implicit commit** that `ROLLBACK` cannot undo inside a dry run. Blocking DDL at the AST layer prevents irreversible previews. |
| **Introspecting `COLUMN_TYPE` instead of `DATA_TYPE`** | Preserves exact `ENUM('pending','paid',...)` literals in the prompt so the LLM never hallucinates invalid status values. |
| **Structured errors + `temperature=0.0` self-healing** | Returning clean error strings instead of raw exceptions lets LangGraph feed exact MySQL errors back into the prompt for deterministic self-correction. |

---

## E-Commerce Sandbox Database (`ecommerce_agent`)

`seed_db.py` deterministically generates (`seed=42`) `sql/init_ecommerce.sql`—a 6-table InnoDB schema containing **12,226 rows** anchored at `2026-11-28 18:00:00`:

| Table | Rows | Key Details & Seeded Business Scenarios |
| :--- | ---: | :--- |
| `customers` | 500 | Global customer base across 16 cities / 5 countries and 6 acquisition channels (`organic_search`, `paid_social`, `email`, `influencer`, `direct`, `referral`). |
| `products` | 48 | 6 categories (`Electronics`, `Home & Kitchen`, `Apparel`, `Fitness`, `Beauty & Personal Care`, `Accessories`) with intentional inventory states: bestsellers, out-of-stock / low-stock items, dead stock, defective-prone SKUs, and discontinued items. |
| `coupons` | 12 | Percentage and fixed-amount promos (`WELCOME10`, `VIP20`, `BFCM25`, `EXPIRED50`, `FREESHIP`, etc.) with minimum subtotal thresholds and validity windows. |
| `orders` | 3,500 | 13 months of order history (`2025-11` to `2026-11`) featuring Black Friday / Cyber Week surges, mid-year price adjustments, shipping rules, and stale `pending` orders. |
| `order_items` | 7,719 | Line-item quantities, historical `unit_price`, and historical `unit_cost` for accurate gross-margin analysis. |
| `refunds` | 447 | Item-level partial and full refunds (`processed`, `pending_inspection`, `rejected`) weighted by product defect rates and apparel sizing returns. |
| **Total** | **12,226** | **Reproducible ground-truth dataset across all 6 tables.** |

---

## Repository Structure

```text
ecommerce-sql-agent/
├── agent/
│   ├── __init__.py           # Public exports (run_agent, resume_write_approval, build_agent_graph)
│   ├── graph.py              # 9-node LangGraph workflow (NL-to-SQL, self-healing, HITL interrupt)
│   ├── llm_client.py         # Immutable GroqConfig (.env loader) and ChatGroq factory
│   └── prompts.py            # Reference clock, e-commerce business rules, SQL & answer prompts
├── db/
│   ├── __init__.py
│   ├── mysql_client.py       # Read-only transactions, dry-run rollback previews, atomic commits
│   └── schema_inspector.py   # Live INFORMATION_SCHEMA introspection (columns, ENUMs, FKs)
├── eval/
│   ├── __init__.py           # Benchmark package exports
│   ├── benchmark_cases.py    # 20 deterministic scenarios (12 READ, 5 WRITE, 3 SAFETY) + Gold SQL
│   ├── grader.py             # Execution Accuracy (EX) comparator and 12,226-row DB fingerprint check
│   └── run_benchmark.py      # Live Groq + MySQL benchmark runner -> JSON & Markdown reports
├── safety/
│   ├── __init__.py
│   └── sql_guard.py          # sqlglot AST firewall, query classifier, fan-out & WHERE warnings
├── sql/
│   └── init_ecommerce.sql    # Generated MySQL 8.0 DDL + 12,226-row deterministic dataset
├── tests/
│   ├── test_phase1.py        # 12 tests: offline AST firewall + live MySQL transaction safety
│   ├── test_phase2.py        # 9 tests: schema introspection, LangGraph self-healing, HITL & Groq smoke test
│   └── test_phase3.py        # 5 tests: Gold-SQL validity on MySQL, EX grader, and report serialization
├── main.py                   # Interactive CLI & one-shot runner for manual testing (with [y/N] HITL prompt)
├── seed_db.py                # Deterministic dataset generator & MySQL loader (--apply)
├── requirements.txt          # Python dependencies
├── pyproject.toml            # Pytest configuration
└── .env                      # Local MySQL & Groq credentials (git-ignored)
```

---

## Getting Started

### 1. Prerequisites
- **Python 3.10+**
- **MySQL 8.0+** running locally
- **Groq API Key** (free tier at `console.groq.com`)

### 2. Install Dependencies
```powershell
.\.venv\Scripts\pip install -r requirements.txt
```

### 3. Configure `.env`
Create a `.env` file in the project root:
```env
# MySQL 8.0 Connection Settings
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_password
MYSQL_DATABASE=ecommerce_agent

# Groq LLM Settings (Phase 2)
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=llama-3.3-70b-versatile
```

### 4. Generate & Load the Sandbox Database
Regenerate `sql/init_ecommerce.sql` and import all 6 tables (`12,226` rows) into MySQL:
```powershell
.\.venv\Scripts\python seed_db.py --apply
```

### 5. Run Interactive CLI (`main.py`)
Test `READ` analytics and `[y/N]` HITL `WRITE` approvals directly in your terminal:
```powershell
.\.venv\Scripts\python main.py
```
*(Or run a single prompt directly: `.\.venv\Scripts\python main.py "What was October 2026 net revenue?"`)*

### 6. Run the 20-Question Live Benchmark (`eval/run_benchmark.py`)
Execute all 20 scenarios (`12 READ`, `5 WRITE`, `3 SAFETY`) against Groq + MySQL and generate `eval/results/BENCHMARK_REPORT.md` + `eval/results/latest_results.json`:
```powershell
.\.venv\Scripts\python -m eval.run_benchmark
```

### 7. Run Automated Verification Suite (26 Tests Across Phases 1–3)
```powershell
.\.venv\Scripts\pytest -v
```
- **Phase 1 (`tests/test_phase1.py` — 12 tests):** Verifies AST query classification, DDL/multi-statement blocking, `JOIN` fan-out warnings, MySQL `READ ONLY` enforcement, dry-run rollback accuracy, and atomic commits.
- **Phase 2 (`tests/test_phase2.py` — 9 tests):** Verifies live `INFORMATION_SCHEMA` extraction, business-rule prompt grounding, self-healing retries on unknown MySQL columns and blocked DDL, max-retry termination, full HITL pause/reject/approve flows, and a live Groq end-to-end smoke test.
- **Phase 3 (`tests/test_phase3.py` — 5 tests):** Verifies all 17 Gold SQL queries directly on MySQL 8.0, `EX` row/projection tolerances, `12,226`-row DB fingerprint checks, and report serialization.

---

## Upcoming Phases *(Updated Continuously)*

### Phase 4 — Human-in-the-Loop Interactive Approval UI *(Next)*
*Will add a web dashboard displaying conversational analytics, generated SQL traces, benchmark scorecard metrics, dry-run impact cards, static safety warnings, and one-click Approve / Reject controls wired directly to `resume_write_approval()`.*
