# labs/ask.py
"""Ask the running API's /search a telecom question and print what it found.

    uv run python -m labs.ask "What is the late payment fee?"
"""
import sys

import httpx

from labs.helpers import API

if __name__ == "__main__":
    question = " ".join(sys.argv[1:])
    body = httpx.get(f"{API}/search", params={"q": question, "top_k": 3}, timeout=60).json()
    print(f"Q: {body['query']}")
    if not body["found"]:
        print(f"   found: false. {body['message']}")
    for hit in body["results"]:
        citation = hit["citation"]
        where = citation["section"] or f"page {citation['page']}"
        if citation["source_kind"] == "terms_clause":
            where = f"clause {citation['clause_ref']} › {where}"
        elif citation["source_kind"] == "bill_line":
            where = (
                f"{citation.get('bill_external_id') or citation['bill_id']} "
                f"line {citation['bill_line_no']} › {where}"
            )
        elif citation["source_kind"] == "offer":
            where = f"offer {citation['offer_code']} › {where}"
        # The first line of real text, after the heading
        lines = [line for line in hit["text"].splitlines() if line.strip() and not line.startswith("#")]
        print(
            f"   {hit['score']:.3f}  {citation['document_name']} "
            f"({citation['document_version']}) › {where}"
        )
        print(f"          {lines[1 if len(lines) > 1 and lines[0].isupper() else 0][:72]}")
