"""Small helpers shared by the Copilot tools.

Whitelisted methods receive everything as strings over HTTP, so every tool
coerces its arguments here rather than trusting the caller.
"""

from __future__ import annotations

import json

import frappe


def as_int(value, default: int = 0) -> int:
	if value is None or value == "":
		return default
	try:
		return int(float(value))
	except (TypeError, ValueError):
		return default


def as_bool(value) -> bool:
	if isinstance(value, bool):
		return value
	if value is None:
		return False
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def as_json(value, default=None):
	"""Accept a real dict/list or a JSON string (how HTTP delivers it)."""
	if value is None or value == "":
		return default
	if isinstance(value, (dict, list)):
		return value
	try:
		return json.loads(value)
	except (TypeError, ValueError):
		return default


def as_str_list(value) -> list[str]:
	data = as_json(value, None)
	if data is None:
		return []
	if isinstance(data, str):
		return [data]
	if isinstance(data, dict):
		return [str(v) for v in data.values()]
	return [str(v) for v in data]


def ok(**payload) -> dict:
	return {"ok": True, **payload}


def fail(message: str, **payload) -> dict:
	return {"ok": False, "error": message, **payload}


def require(condition: bool, message: str) -> None:
	if not condition:
		frappe.throw(message, frappe.ValidationError)
