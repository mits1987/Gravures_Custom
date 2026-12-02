"""Glossary tools: the business vocabulary, shipped as data.

The agent must never invent a field name. When a user says "dispatched" or
"circum", this is how it maps to a real column.
"""

from __future__ import annotations

import json
import os

import frappe

from ..guard import guarded
from ..utils import as_int, fail, ok

_DATA: dict | None = None


def _data() -> dict:
	global _DATA
	if _DATA is None:
		path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "glossary.json")
		with open(path, encoding="utf-8") as handle:
			_DATA = json.load(handle)
	return _DATA


def _score(term: dict, query: str) -> int:
	query = query.lower().strip()
	candidates = [term.get("term", "")] + list(term.get("aliases") or [])
	best = 0
	for candidate in candidates:
		value = candidate.lower()
		if value == query:
			best = max(best, 100)
		elif value.startswith(query):
			best = max(best, 80)
		elif query in value:
			best = max(best, 60)
		elif value in query:
			best = max(best, 40)
	return best


@frappe.whitelist(methods=["GET"])
@guarded
def glossary_lookup(term: str, limit: int = 10) -> dict:
	"""Look up a business term and get the exact doctype/field to use."""
	if not term:
		return fail("term is required")

	terms = _data().get("terms", [])
	scored = [(_score(t, term), t) for t in terms]
	scored = [pair for pair in scored if pair[0] > 0]
	scored.sort(key=lambda pair: -pair[0])

	limit = min(max(as_int(limit, 10), 1), 50)
	matches = [t for _, t in scored[:limit]]

	payload = {"term": term, "count": len(scored), "matches": matches}
	if not matches:
		payload["hint"] = "No glossary entry. Call search_fields before guessing a column."
	return ok(**payload)


@frappe.whitelist(methods=["GET"])
@guarded
def list_glossary(category: str | None = None) -> dict:
	"""All glossary entries, optionally filtered by category."""
	terms = _data().get("terms", [])
	if category:
		terms = [t for t in terms if t.get("category") == category]

	grouped: dict[str, list[str]] = {}
	for term in terms:
		grouped.setdefault(term.get("category") or "misc", []).append(term["term"])

	return ok(
		count=len(terms),
		categories=grouped,
		terms=terms,
		version=_data().get("version"),
	)
