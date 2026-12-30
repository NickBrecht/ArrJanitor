"""Frozen copy of the 2.0.0-rc.6 engine, the reference for "2.1 settings off = rc.6" tests. Do not edit.

Engine: superseded and unregistered detection, safety rules, planner, executor.

Exposes module-level ``detect``, ``evaluate``, ``plan``, ``execute``, ``classify_message``, ``classify_trackers``,
``tracker_health`` and ``tracker_holds`` matching ``arrjanitor.contracts.engine.EngineProtocol``. Pure: no HTTP, no DB,
no wall clock; ``execute`` is the only function that calls anything with side effects (the adapters it is given), and
never when ``dry_run=True``.
"""

from __future__ import annotations

from arrjanitor.contracts.engine import FORCED_REMOVAL, MEDIA_SERVER_CHECK, UNREGISTERED_CHECK

from .detect import IMPORT_MATCH_TOLERANCE, detect
from .evaluate import evaluate
from .executor import execute
from .planner import plan, plan_forced
from .trackers import classify_message, classify_trackers, tracker_health, tracker_holds

# Capability flags read by the runner. MEDIA_SERVER_CHECK: SPEC 5.5 implemented and tested (D17-D26, P1).
# UNREGISTERED_CHECK: SPEC 5.7 (test_unregistered.py, test_unregistered_properties.py).
# FORCED_REMOVAL: SPEC 6.8 (test_forced.py).
CAPABILITIES: frozenset[str] = frozenset({MEDIA_SERVER_CHECK, UNREGISTERED_CHECK, FORCED_REMOVAL})

__all__ = [
    "CAPABILITIES",
    "IMPORT_MATCH_TOLERANCE",
    "classify_message",
    "classify_trackers",
    "detect",
    "evaluate",
    "execute",
    "plan",
    "plan_forced",
    "tracker_health",
    "tracker_holds",
]
