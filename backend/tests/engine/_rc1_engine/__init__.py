"""Frozen copy of the 2.0.0-rc.1 engine (6a5b552), the reference for "setting off = rc.1" tests. Do not edit.

Engine: superseded detection, safety rules, planner, executor.

Exposes module-level ``detect``, ``evaluate``, ``plan``, ``execute`` matching
``arrjanitor.contracts.engine.EngineProtocol``. Pure: no HTTP, no DB, no wall clock; ``execute`` is the only
function that calls anything with side effects (the adapters it is given), and never when ``dry_run=True``.
"""

from __future__ import annotations

from arrjanitor.contracts.engine import MEDIA_SERVER_CHECK

from .detect import IMPORT_MATCH_TOLERANCE, detect
from .evaluate import evaluate
from .executor import execute
from .planner import plan

# Capability flags read by the runner. MEDIA_SERVER_CHECK: SPEC 5.5 implemented and tested (D17-D26, P1).
CAPABILITIES: frozenset[str] = frozenset({MEDIA_SERVER_CHECK})

__all__ = ["CAPABILITIES", "IMPORT_MATCH_TOLERANCE", "detect", "evaluate", "execute", "plan"]
