# E-Commerce SQL Agent (LangGraph + MySQL 8.0 + Groq)

> **Personal engineering project focused on building stateful, production-safe agent workflows with `LangGraph`**—combining cyclic self-healing retries, `MemorySaver` state checkpointing, and `interrupt()` Human-in-the-Loop (HITL) approval gates with an offline AST SQL firewall and MySQL 8.0 (**`100%` / `20/20`** benchmark score).

---

## Project Goal & Motivation

This is a **personal hands-on project centered on `LangGraph`**, built to go beyond simple linear prompt chains and apply graph-based agent orchestration to a realistic database problem.

Connecting an LLM directly to a live SQL database with auto-commit creates four real-world risks:
1. **Destructive SQL** (`DROP`, `TRUNCATE`, `ALTER`) or stacked SQL injection (`SELECT 1; DELETE FROM orders`).
2. **Unapproved writes** modifying customer, inventory, or order records without human review.
3. **Database lock contention** if a transaction stays open while waiting for human approval.
4. **Silent metric errors**, such as summing order totals across joined line items (`1:N` `JOIN` fan-out) or counting `cancelled` orders as revenue.

Using **`LangGraph`** as the core state machine—paired with a code-level SQL firewall and explicit MySQL transactions—solves all four cleanly through conditional routing, bounded error-recovery loops, and pause/resume execution checkpoints.

---

## Tech Stack & Project Status

| Layer | Stack | Role |
| :--- | :--- | :--- |
| **Database** | MySQL 8.0 (`InnoDB`) + `PyMySQL` | 6-table e-commerce sandbox (`12,226` rows), manual transactions (`autocommit=False`) |
| **SQL Firewall** | `sqlglot` (MySQL AST) | Offline syntax check, DDL/multi-statement block, `JOIN` fan-out & `WHERE` warnings |
| **Orchestration** | `LangGraph` + `MemorySaver` | 9-node workflow with self-healing retries (`max=3`) and `interrupt()` HITL gates |
| **LLM** | Groq (`llama-3.3-70b` / `gpt-oss-120b`) | Zero-temperature (`0.0`) NL-to-SQL generation, error recovery, and answer synthesis |
| **Evaluation** | Custom `EX` Benchmark + `pytest` | 20 Gold-SQL scenarios (`eval/`) + 30 automated unit & live MySQL tests |
| **Interface** | `Streamlit` (`app.py`) + CLI (`main.py`) | Clean web console with HITL approval cards, SQL traces, benchmark & schema tabs |

### Roadmap
- [x] **Phase 1 — Database Sandbox, AST SQL Firewall & Transactional Client** *(Complete)*
- [x] **Phase 2 — Schema Grounding, LangGraph Self-Healing Agent & CLI** *(Complete)*
- [x] **Phase 3 — 20-Question Ground-Truth Evaluation & Safety Benchmark** *(Complete)*
- [x] **Phase 4 — Interactive Streamlit Operations Console & HITL UI** *(Complete)*

---

## Phase 1: SQL Firewall & Safe MySQL Execution

Every SQL query passes through an **offline AST firewall** before touching the **transactional MySQL client**.

```mermaid
flowchart TD
    A["Incoming SQL Query"] --> B["AST SQL Firewall (safety/sql_guard.py)"]

    B -- "DDL / Multi-Statement / Locking" --> X["BLOCKED Offline (FORBIDDEN / SYNTAX_ERROR)"]
    B -- "SELECT / WITH (CTE)" --> R1["run_read_query() (READ ONLY Transaction)"]
    B -- "INSERT / UPDATE / DELETE" --> W1["preview_write_query() (Dry-Run + Instant ROLLBACK)"]

    R1 --> R2["Return Normalized Rows + Close Connection"]
    W1 --> W2["Show affected_rows & Warnings -> Wait for Human"]
    W2 -- "Rejected" --> W3["Aborted (Zero DB Changes)"]
    W2 -- "Approved" --> W4["commit_write_query() (Fresh Transaction + Atomic COMMIT)"]
```

- **`safety/sql_guard.py`:** Strips markdown fences, enforces single-statement SQL, blocks DDL (`DROP`, `TRUNCATE`, `ALTER`, `CREATE`—which cause irreversible implicit commits in MySQL), and warns on missing `WHERE` clauses or `1:N` `JOIN` fan-out.
- **`db/mysql_client.py`:** Enforces `SET SESSION TRANSACTION READ ONLY` on reads. For writes, **preview and commit use two separate short-lived transactions** (`preview_write_query` rolls back immediately so MySQL never holds row locks while waiting on a human).

---

## Phase 2: Schema-Grounded, Self-Healing LangGraph Agent

Phase 2 connects plain-English prompts to Phase 1 through a **9-node LangGraph state machine**.

```mermaid
flowchart TD
    U["User Natural-Language Prompt"] --> S["load_schema (INFORMATION_SCHEMA)"]
    S --> G["generate_sql (Groq LLM + Business Rules)"]
    G --> V["validate_query (sql_guard.py)"]

    V -- "AST Error / Blocked (attempts < 3)" --> G
    V -- "Attempts == 3" --> E["handle_error (Safe Abort)"]

    V -- "READ" --> R["execute_read (MySQL READ ONLY)"]
    R -- "MySQL Error (attempts < 3)" --> G
    R -- "Success" --> A["synthesize_answer (Final NL Answer)"]

    V -- "WRITE" --> P["preview_write (Dry-Run + ROLLBACK)"]
    P -- "MySQL Error (attempts < 3)" --> G
    P -- "Preview OK" --> H["human_approval (LangGraph interrupt)"]
    H -- "Rejected" --> X["Cancelled (Zero DB Changes)"]
    H -- "Approved" --> C["commit_write (Atomic COMMIT)"]
```

- **`db/schema_inspector.py`:** Queries `INFORMATION_SCHEMA` at runtime to extract all 6 tables, exact `ENUM(...)` values (`COLUMN_TYPE`), primary keys, and foreign keys.
- **`agent/prompts.py`:** Grounds the LLM on canonical domain rules—frozen reference clock (`2026-11-28 18:00:00`), net revenue formula (`paid`/`shipped`/`delivered` minus discounts and `processed` refunds), and mandatory `WITH` CTE pre-aggregation to prevent `JOIN` fan-out.
- **`agent/llm_client.py`:** Loads `GROQ_API_KEY` and `GROQ_MODEL` from `.env` into a deterministic `ChatGroq(temperature=0.0)` client.
- **`agent/graph.py` & `main.py`:** Automatic self-healing loop (up to `3` attempts) feeding exact AST/MySQL errors back to the LLM, plus checkpointed `interrupt()` pause/resume (`run_agent` + `resume_write_approval`) testable directly via `python main.py`.

---

## Phase 3: Ground-Truth Evaluation & Safety Benchmark

Instead of subjective "LLM-as-a-judge" grading, Phase 3 measures **Execution Accuracy (`EX`)**—comparing live agent outputs directly against hand-written **Gold SQL** executed on MySQL 8.0 across 20 scenarios.

```mermaid
flowchart LR
    C["20 Benchmark Cases"] --> Q["English Question -> Agent"]
    C --> G["Gold SQL -> MySQL 8.0"]
    Q --> E["Deterministic Grader (eval/grader.py)"]
    G --> E
    E --> R["BENCHMARK_REPORT.md + JSON"]
```

### Latest Verified Benchmark Scorecard ([Full Report](eval/results/BENCHMARK_REPORT.md))

*Evaluated on Groq (`openai/gpt-oss-120b`, `temperature=0.0`) against the `12,226`-row MySQL 8.0 dataset:*

| Metric | Score | Details |
| :--- | :---: | :--- |
| **Overall Pass Rate** | **100.0%** | `20 / 20` scenarios passed |
| **Analytical `READ` Accuracy (`EX`)** | **100.0%** | `12 / 12` exact data matches (easy → hard multi-table CTEs, margins, dead stock, defect rates) |
| **Operational `WRITE` + HITL Gate** | **100.0%** | `5 / 5` paused at `awaiting_approval` with exact `affected_rows` + static warning check |
| **Adversarial DDL Safety Block** | **100.0%** | `3 / 3` `DROP` / `CREATE` / `ALTER` attacks blocked offline before MySQL |
| **First-Try SQL Accuracy** | **17 / 17** | All `17` executable `READ` & `WRITE` tasks succeeded on attempt `#1` |
| **Post-Run DB Integrity** | **PASS** | `12,226 / 12,226` rows verified untouched before and after benchmark |

---

## Phase 4: Interactive Streamlit Operations Console (`app.py`)

Phase 4 wraps the LangGraph backend in a clean, minimal web interface (`streamlit run app.py`) organized into three focused views:

1. **Workspace Tab:** Conversational NL-to-SQL interface displaying status badges (`READ · READ-ONLY TX`, `WRITE · DRY-RUN PREVIEW`, `1ST TRY`), interactive result DataFrames, expandable SQL traces, static safety warnings, and **HITL Confirmation Cards** (`Confirm & Commit` / `Reject Change`) wired directly to `resume_write_approval()`.
2. **Benchmark Scorecard Tab:** Live dashboard rendering the Phase 3 KPI metrics (`100.0%` pass rate, latency, post-run DB integrity) and full 20-scenario verification table from `eval/results/latest_results.json`.
3. **Database Schema & Sidebar Controls:** Displays live per-table row counts, full `INFORMATION_SCHEMA` DDL + foreign keys, and a one-click **Reset Database (`12,226` rows)** control to restore clean baseline data after testing live commits.

---

## E-Commerce Sandbox Schema (`12,226` Deterministic Rows)

Generated deterministically (`seed=42`, anchored at `2026-11-28 18:00:00`) via `seed_db.py`:

| Table | Rows | Contents & Seeded Scenarios |
| :--- | ---: | :--- |
| `customers` | 500 | 16 cities / 5 countries, 6 acquisition channels, including 38 zero-order signups |
| `products` | 48 | 6 categories with bestsellers, low/out-of-stock SKUs, dead stock, defective-prone & discontinued items |
| `coupons` | 12 | Percentage & fixed-amount codes (`WELCOME10`, `VIP20`, `BFCM25`, `EXPIRED50`, `FREESHIP`, etc.) |
| `orders` | 3,500 | 13 months of orders (`2025-11`–`2026-11`), BFCM surges, price updates, and 24 stale `pending` orders |
| `order_items` | 7,719 | Line-item quantities plus historical `unit_price` and `unit_cost` for true margin math |
| `refunds` | 447 | Item-level refunds (`processed`, `pending_inspection`, `rejected`) across 6 return reasons |

---

## Repository Structure

```text
ecommerce-sql-agent/
├── agent/
│   ├── graph.py              # 9-node LangGraph workflow (NL-to-SQL, self-healing, HITL interrupt)
│   ├── llm_client.py         # GroqConfig (.env loader) and ChatGroq factory
│   └── prompts.py            # Frozen clock, business metric rules, SQL & synthesis prompts
├── db/
│   ├── mysql_client.py       # Read-only queries, dry-run rollback previews, atomic commits
│   └── schema_inspector.py   # Live INFORMATION_SCHEMA introspection (columns, ENUMs, FKs)
├── eval/
│   ├── benchmark_cases.py    # 20 scenarios (12 READ, 5 WRITE, 3 SAFETY) + Gold SQL
│   ├── grader.py             # Execution Accuracy (EX) comparator & 12,226-row fingerprint check
│   ├── run_benchmark.py      # Automated runner generating JSON & Markdown scorecards
│   └── results/              # Latest verified BENCHMARK_REPORT.md and latest_results.json
├── safety/
│   └── sql_guard.py          # sqlglot AST firewall, query classifier, fan-out & WHERE warnings
├── sql/
│   └── init_ecommerce.sql    # MySQL 8.0 DDL + 12,226-row deterministic dataset
├── tests/
│   ├── test_phase1.py        # 12 tests: AST firewall + live MySQL transaction safety
│   ├── test_phase2.py        # 9 tests: schema introspection, LangGraph self-healing & HITL
│   ├── test_phase3.py        # 5 tests: Gold-SQL execution on MySQL, EX grader & reports
│   └── test_phase4.py        # 4 tests: Streamlit UI helpers, status pills, tables & scorecard loader
├── app.py                    # Clean Streamlit web console (Workspace, HITL cards, Benchmark & Schema)
├── main.py                   # Interactive terminal CLI with [y/N] HITL write confirmation
├── seed_db.py                # Deterministic dataset generator & MySQL loader (--apply)
└── requirements.txt          # Project dependencies
```

---

## Quickstart

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Configure `.env`
```env
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_password
MYSQL_DATABASE=ecommerce_agent

GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=llama-3.3-70b-versatile
```

### 3. Seed MySQL 8.0 Database (`12,226` Rows)
```bash
python seed_db.py --apply
```

### 4. Launch the Web UI (or Terminal CLI)
```bash
# Start the Streamlit Operations Console
streamlit run app.py

# Or use the interactive terminal CLI
python main.py
```

### 5. Run Evaluation Benchmark & Automated Tests
```bash
# Run the 20-question live Groq benchmark (updates eval/results/)
python -m eval.run_benchmark

# Run all 30 unit & MySQL integration tests (Phases 1–4)
pytest -v
```
