"""Azzurro hotel night-manager agent.

A small, deterministic program that runs the 20-room Azzurro hotel through
the candidate API: it assigns rooms, schedules cleaners and the repair
person, answers guests, and reacts to operational notices.

The package is intentionally dependency-light (only `requests`).  All
state is persisted to disk so the agent can be restarted mid-day without
double-booking, double-replying, or losing its event cursor.
"""

__version__ = "1.0.0"
