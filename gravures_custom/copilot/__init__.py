"""Gravures Copilot — admin-only AI tooling for Kreativ Gravures ERPNext.

Drop this package into ``apps/gravures_custom/gravures_custom/copilot/``.
Nothing here is imported at app load time: tools are resolved lazily by Frappe
when an agent calls them, so a Copilot bug cannot break normal ERPNext use.
"""

__version__ = "0.1.0"
