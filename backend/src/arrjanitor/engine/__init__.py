"""Engine: superseded and unregistered detection, safety rules, planner, executor, and what a site search means.

Exposes module-level functions matching ``arrjanitor.contracts.engine.EngineProtocol`` (see ``__all__``). Pure: no HTTP,
no DB, no wall clock; ``execute`` is the only function that calls anything with side effects (the adapters it is given),
and never when ``dry_run=True``.
"""

from __future__ import annotations

from arrjanitor.contracts.engine import (
    FORCED_REMOVAL,
    LISTING_CHECK,
    MEDIA_SERVER_CHECK,
    RARE_CHECK,
    UNREGISTERED_CHECK,
)

from .detect import IMPORT_MATCH_TOLERANCE, detect
from .evaluate import evaluate
from .executor import execute
from .listing import judge_search, search_target
from .planner import plan, plan_forced
from .trackers import classify_message, classify_trackers, hold_progress, tracker_health, tracker_holds

# Capability flags read by the runner. MEDIA_SERVER_CHECK: SPEC 5.5 implemented and tested (D17-D26, P1).
# UNREGISTERED_CHECK: SPEC 5.7 (test_unregistered.py, test_unregistered_properties.py).
# FORCED_REMOVAL: SPEC 6.8 (test_forced.py). LISTING_CHECK: SPEC 5.9, 5.10 (test_listing.py, test_auto_removal.py).
# RARE_CHECK: SPEC 6.9 (test_rare.py).
CAPABILITIES: frozenset[str] = frozenset(
    {MEDIA_SERVER_CHECK, UNREGISTERED_CHECK, FORCED_REMOVAL, LISTING_CHECK, RARE_CHECK}
)

__all__ = [
    "CAPABILITIES",
    "IMPORT_MATCH_TOLERANCE",
    "classify_message",
    "classify_trackers",
    "detect",
    "evaluate",
    "execute",
    "hold_progress",
    "judge_search",
    "plan",
    "plan_forced",
    "search_target",
    "tracker_health",
    "tracker_holds",
]
