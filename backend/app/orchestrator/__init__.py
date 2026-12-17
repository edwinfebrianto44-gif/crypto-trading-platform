"""Notification orchestrator (M4, docs/upgrade/AGENT_DESIGN.md §10): one decision point for every message.

``policy``, ``quiet``, ``state``, ``decide``, ``digest`` and ``replay`` are pure: no database, Redis or
network, and every time is passed in as an aware datetime. The notifier service applies their decisions.
"""
