"""Role: Interactive CLI entry point for testing NL-to-SQL queries and HITL write approvals."""

from __future__ import annotations

import argparse
import sys

from langgraph.graph.state import CompiledStateGraph

from agent import AgentRunResult, GroqConfig, build_agent_graph, resume_write_approval, run_agent


def _print_result(result: AgentRunResult) -> None:
    """Display generated SQL, static warnings, and final agent output in the terminal."""
    kind_label = result.query_kind or "UNKNOWN"
    print(f"\n[{kind_label} | {result.attempts} attempt(s)]")
    if result.sql:
        print(f"SQL:\n  {result.sql}")
    if result.warnings:
        for warning in result.warnings:
            print(f"Warning: {warning}")
    print(f"\n{result.final_answer}\n")


def _handle_prompt(question: str, graph: CompiledStateGraph) -> None:
    """Execute one natural-language prompt and prompt `[y/N]` if a WRITE awaits approval."""
    result = run_agent(question, graph=graph)
    _print_result(result)

    # Pause for explicit terminal confirmation whenever a WRITE dry run succeeds.
    if result.status == "awaiting_approval":
        try:
            choice = input("Approve and COMMIT this change to MySQL? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            choice = "n"
            print()

        approved = choice in {"y", "yes"}
        outcome = resume_write_approval(approved, graph=graph, thread_id=result.thread_id)
        print(f"\nResult: {outcome.final_answer}\n")


def run_repl(graph: CompiledStateGraph) -> None:
    """Run an interactive terminal chat loop until the user types `exit` or `quit`."""
    print("=== E-Commerce SQL Agent CLI (MySQL 8.0 + LangGraph + Groq) ===")
    print("Type a question or write command in plain English (or 'exit' to quit).\n")

    while True:
        try:
            question = input("Ask > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if not question:
            continue
        if question.lower() in {"exit", "quit", "q"}:
            print("Exiting.")
            break

        _handle_prompt(question, graph)


def main() -> int:
    """Validate `.env` Groq credentials and run either one-shot or interactive CLI mode."""
    parser = argparse.ArgumentParser(
        description="Run the E-Commerce SQL Agent interactively or with a single prompt."
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        help="Optional single natural-language question/command to execute.",
    )
    args = parser.parse_args()

    # Fail fast with a clear message if GROQ_API_KEY is still empty in `.env`.
    try:
        GroqConfig.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    graph = build_agent_graph()
    if args.prompt:
        _handle_prompt(args.prompt, graph)
        return 0

    run_repl(graph)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
