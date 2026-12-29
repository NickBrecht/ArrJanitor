"""Frozen copy of the 2.0.0-rc.5 engine, the reference for "rc.6 unused = rc.5" tests. Do not edit.

Engine: superseded and unregistered detection, safety rules, planner, executor.

Exposes module-level ``detect``, ``evaluate``, ``plan``, ``execute``, ``classify_message``, ``classify_trackers``,
``tracker_health`` and ``tracker_holds`` matching ``arrjanitor.contracts.engine.EngineProtocol``. Pure: no HTTP, no DB,
no wall clock; ``execute`` is the only function that calls anything with side effects (the adapters it is given), and
never when ``dry_run=True``.
"""

from __future__ import annotations

from arrjanitor.contracts.engine import MEDIA_SERVER_CHECK, UNREGISTERED_CHECK

from .detect import IMPORT_MATCH_TOLERANCE, detect
from .evaluate import evaluate
from .executor import execute
from .planner import plan
from .trackers import classify_message, classify_trackers, tracker_health, tracker_holds

# Capability flags read by the runner. MEDIA_SERVER_CHECK: SPEC 5.5 implemented and tested (D17-D26, P1).
# UNREGISTERED_CHECK: SPEC 5.7 (test_unregistered.py, test_unregistered_properties.py).
CAPABILITIES: frozenset[str] = frozenset({MEDIA_SERVER_CHECK, UNREGISTERED_CHECK})

__all__ = [
    "CAPABILITIES",
    "IMPORT_MATCH_TOLERANCE",
    "classify_message",
    "classify_trackers",
    "detect",
    "evaluate",
    "execute",
    "plan",
    "tracker_health",
    "tracker_holds",
]
