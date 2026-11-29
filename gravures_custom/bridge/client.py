"""HTTP client used by the source site to push payloads to the bridge target.

Mirrors the existing site-to-site pattern used by ``kreativ_notification``
(``Authorization: token <api_key>:<api_secret>``).
"""

import json
import time

import requests
import frappe

from gravures_custom.bridge import config, logbook

DEFAULT_TIMEOUT = 30
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 3


class BridgeError(Exception):
	"""Raised when the target could not be reached or returned an error."""


def _api_secret(settings):
	return config.get_secret(settings, "api_secret")


def _target_url(settings):
	return (settings.get("target_url") or "").strip().rstrip("/")


def _error_text(response):
	"""Extract a readable message from a Frappe error response."""
	try:
		body = response.json()
	except Exception:
		return (response.text or "")[:500]
	parts = []
	for key in ("exc_type", "exception", "message", "_server_messages"):
		value = body.get(key)
		if value:
			parts.append(f"{key}: {value}")
	return " | ".join(parts)[:800] or f"HTTP {response.status_code}"


def push(method, body, entity=None, source_doctype=None, source_docname=None, target_doctype=None):
	"""POST a payload to the bridge target and return the target's reply.

	Failures are logged (and re-raised as :class:`BridgeError`) so that the
	caller can record them in the sync log.
	"""
	settings = config.get_settings()
	if not settings:
		raise BridgeError("KG Bridge Settings not found")

	base_url = _target_url(settings)
	if not base_url:
		raise BridgeError("KG Bridge target_url is not configured")

	api_key = (settings.get("api_key") or "").strip()
	api_secret = _api_secret(settings)
	if not api_key or not api_secret:
		raise BridgeError("KG Bridge api_key / api_secret are not configured")

	payload = dict(body or {})
	payload["_source_site"] = frappe.local.site
	target_token = config.get_secret(settings, "target_inbound_token")
	if target_token:
		payload["_bridge_token"] = target_token

	url = f"{base_url}/api/method/gravures_custom.bridge.receive.{method}"
	headers = {
		"Authorization": f"token {api_key}:{api_secret}",
		"Accept": "application/json",
	}
	data = {"payload": json.dumps(payload, default=str)}

	timeout = cint_or(settings.get("request_timeout"), DEFAULT_TIMEOUT)
	retries = cint_or(settings.get("retry_count"), DEFAULT_RETRIES)
	backoff = cint_or(settings.get("retry_backoff_seconds"), DEFAULT_BACKOFF)

	last_error = None
	for attempt in range(1, max(1, retries) + 1):
		try:
			response = requests.post(url, data=data, headers=headers, timeout=timeout)
			if response.status_code < 400:
				try:
					parsed = response.json()
				except Exception:
					raise BridgeError(f"Invalid JSON reply from target: {response.text[:300]}")
				message = parsed.get("message")
				if isinstance(message, dict):
					return message
				raise BridgeError(f"Unexpected reply from target: {json.dumps(message)[:300]}")
			last_error = f"HTTP {response.status_code} - {_error_text(response)}"
		except BridgeError:
			raise
		except Exception as exc:
			last_error = f"{type(exc).__name__}: {exc}"

		if attempt < retries:
			time.sleep(backoff * attempt)

	raise BridgeError(last_error or "Unknown bridge failure")


def push_and_log(method, body, entity, source_doctype, source_docname, target_doctype=None):
	"""Push a payload and record the outcome in the local sync log."""
	try:
		result = push(
			method,
			body,
			entity=entity,
			source_doctype=source_doctype,
			source_docname=source_docname,
			target_doctype=target_doctype,
		)
	except Exception as exc:
		logbook.log_sync(
			entity=entity,
			source_doctype=source_doctype,
			source_docname=source_docname,
			target_doctype=target_doctype or source_doctype,
			status="Failed",
			error=str(exc),
		)
		raise

	status = result.get("status") or "Success"
	# The target answers with a lower case status.  It has to be mapped onto
	# the statuses of the sync log, otherwise a refusal ("mismatch") would
	# be recorded as a success and nobody would ever look at it.
	status = {
		"created": "Success",
		"updated": "Success",
		"success": "Success",
		"skipped": "Skipped",
		"mismatch": "Mismatch",
		"failed": "Failed",
	}.get(str(status).lower(), "Success")
	logbook.log_sync(
		entity=entity,
		source_doctype=source_doctype,
		source_docname=source_docname,
		target_doctype=target_doctype or source_doctype,
		target_docname=result.get("name"),
		status=status,
		error=result.get("message"),
		details=result,
	)
	return result


def cint_or(value, default):
	try:
		value = int(value)
	except (TypeError, ValueError):
		return default
	return value
