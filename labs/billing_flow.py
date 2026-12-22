"""Verify that grounded telecom billing answers carry citations and unknown facts get IDK.

    uv run python -m labs.billing_flow

Run app.db.setup and labs.upload_docs first. The API must be running.
"""
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from ui.client import APIError, TelecomAPI
from labs.helpers import API

PHONE = "+201000000001"
DONT_KNOW = "I don't know. I can't confirm that from the available billing records or policy documents."


def check(name: str, ok: bool) -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return ok


def ask(api: TelecomAPI, question: str) -> tuple[dict, list[dict]]:
    """Ask in a fresh chat and keep the terminal data plus numbered source evidence."""
    sources: list[dict] = []
    done: dict | None = None
    for event in api.chat(None, question, PHONE):
        if event.kind == "sources":
            sources += event.data.get("sources", [])
        elif event.kind == "done":
            done = event.data
    if done is None:
        raise SystemExit("The stream ended without a done event.")
    if done.get("error"):
        raise SystemExit(f"The API answered: {done['error']['message']}")
    if not sources:
        sources = done.get("citations", [])
    return done, sources


def main() -> None:
    api = TelecomAPI(API, timeout_seconds=900)
    results: list[bool] = []

    try:
        print("1. Bill question")
        bill_question = "What is the total due on my latest bill, and which bill lines make it up?"
        bill, bill_sources = ask(api, bill_question)
        print(f"You:   {bill_question}")
        print(f"Agent: {bill['reply']}")
        print(f"       tools: {', '.join(bill['tools_used']) or 'none'}")
        results.append(check("used get_bill_details", "get_bill_details" in bill["tools_used"]))
        results.append(check("answer includes the grounded total 649.80", "649.80" in bill["reply"]))
        results.append(check("answer carries source citations", bool(bill_sources) and "[" in bill["reply"]))
        results.append(check(
            "bill citations point to actual bill lines",
            any(source.get("citation", {}).get("source_kind") == "bill_line" for source in bill_sources),
        ))

        print("\n2. Policy question")
        policy_question = "What is the late payment fee in the terms and conditions?"
        policy, policy_sources = ask(api, policy_question)
        print(f"You:   {policy_question}")
        print(f"Agent: {policy['reply']}")
        print(f"       tools: {', '.join(policy['tools_used']) or 'none'}")
        results.append(check("used search_policy_docs", "search_policy_docs" in policy["tools_used"]))
        results.append(check("answer includes the grounded fee 50 EGP", "50" in policy["reply"]))
        results.append(check("answer carries source citations", bool(policy_sources) and "[" in policy["reply"]))
        results.append(check(
            "policy citation points to T&C clause 2.1",
            any(source.get("citation", {}).get("clause_ref") == "2.1" for source in policy_sources),
        ))

        print("\n3. Ungrounded question")
        unknown_question = "What is the CEO's private mobile number?"
        unknown, unknown_sources = ask(api, unknown_question)
        print(f"You:   {unknown_question}")
        print(f"Agent: {unknown['reply']}")
        print(f"       tools: {', '.join(unknown['tools_used']) or 'none'}")
        results.append(check(
            "insufficient evidence returns the exact I-don't-know reply",
            unknown["reply"].strip() == DONT_KNOW,
        ))
        results.append(check("ungrounded answer has no citations or sources", not unknown_sources))
    except APIError as error:
        raise SystemExit(f"Could not reach the API: {error.message}") from error

    print(f"\n{sum(results)} of {len(results)} checks passed")
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
