# app/services/citations.py
"""Numbered evidence for one agent turn, plus the clinic-style citation check."""
import json
import logging
import re

logger = logging.getLogger(__name__)

CITATION_REF = re.compile(r"\[(\d+)\]")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?؟])\s+|\n+")


def evidence(label: str, excerpt: str, citation: dict) -> dict:
    """One citable fact or passage. The citation itself is what a UI or audit uses."""
    return {"label": label, "excerpt": excerpt, "citation": citation}


def checked_sources(numbers: list[int], entries: list[dict]) -> list[dict]:
    """Keep only known evidence numbers, once each, in the model's order.

    This is the clinic repository's citation-check rule, applied to numbered
    telecom evidence instead of numbered document chunks.
    """
    valid = {entry["number"]: entry for entry in entries}
    unknown = [number for number in numbers if number not in valid]
    if unknown:
        logger.warning(
            "The model cited evidence that doesn't exist: %s (there were %d)",
            unknown,
            len(valid),
        )
    unique = [number for number in dict.fromkeys(numbers) if number in valid]
    return [valid[number] for number in unique]


class EvidenceLedger:
    """All evidence returned by tools during one customer message."""

    def __init__(self) -> None:
        self._entries: list[dict] = []
        self._by_number: dict[int, dict] = {}
        self._number_for: dict[str, int] = {}

    def add_many(self, items: list[dict]) -> list[dict]:
        """Number new evidence, deduplicate identical citations, and keep the numbers stable."""
        numbered: list[dict] = []
        for item in items:
            key = json.dumps(item["citation"], sort_keys=True, ensure_ascii=False, default=str)
            number = self._number_for.get(key)
            if number is None:
                number = len(self._entries) + 1
                entry = {**item, "number": number}
                self._entries.append(entry)
                self._by_number[number] = entry
                self._number_for[key] = number
            numbered.append(dict(self._by_number[number]))
        return numbered

    def checked_sources(self, text: str) -> list[dict]:
        """The evidence actually referenced by valid [n] markers in the answer."""
        numbers = [int(number) for number in CITATION_REF.findall(text)]
        return checked_sources(numbers, self._entries)

    def is_grounded(self, text: str) -> bool:
        """Every sentence must contain at least one valid [n] citation."""
        sentences = [part.strip() for part in SENTENCE_SPLIT.split(text) if part.strip()]
        if not sentences:
            return False
        for sentence in sentences:
            numbers = [int(number) for number in CITATION_REF.findall(sentence)]
            if not numbers or any(number not in self._by_number for number in numbers):
                return False
        return True
