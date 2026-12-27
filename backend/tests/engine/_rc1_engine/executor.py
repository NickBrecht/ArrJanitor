"""Execution (SPEC 6.5): the only engine step with side effects. Never raises for adapter errors."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime

from arrjanitor.contracts.download_client import DownloadClientAdapter
from arrjanitor.contracts.engine import ActionPlan, ActionResult, PlannedAction
from arrjanitor.contracts.errors import (
    AuthenticationError,
    IntegrationError,
    ServiceUnreachableError,
    TorrentNotFoundError,
)
from arrjanitor.contracts.models import ActionStatus, RuleAction

_MAX_ERROR = 500


def _err(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return text[:_MAX_ERROR]


def _call(adapter: DownloadClientAdapter, p: PlannedAction) -> None:
    h = p.key[1]
    if p.action is RuleAction.REMOVE_WITH_DATA:
        # Data is deleted only if both the action and the flag say so.
        adapter.remove(h, delete_data=bool(p.delete_data))
    elif p.action is RuleAction.REMOVE_KEEP_DATA:
        adapter.remove(h, delete_data=False)
    elif p.action is RuleAction.PAUSE:
        adapter.pause(h)
    elif p.action is RuleAction.TAG:
        adapter.add_tag(h, p.tag or "")
    else:  # pragma: no cover - enum is closed
        raise ValueError(f"unknown action {p.action!r}")


def execute(
    plan: ActionPlan,
    adapters: Mapping[int, DownloadClientAdapter],
    *,
    dry_run: bool,
    clock: Callable[[], datetime],
) -> list[ActionResult]:
    """Run the plan in order; one result per planned action, same order.

    dry_run=True calls nothing on any adapter. TorrentNotFoundError -> GONE. Unreachable/auth errors (and any
    unexpected exception) -> FAILED and every later action for that client ABORTED. Other IntegrationError ->
    FAILED, continue.
    """
    results: list[ActionResult] = []
    if dry_run is not False:  # anything but an explicit False is treated as a dry run
        for p in plan.actions:
            results.append(ActionResult(p, ActionStatus.DRY_RUN, clock(), 0))
        return results

    aborted: dict[int, str] = {}
    done: set[tuple[int, str]] = set()
    for p in plan.actions:
        client_id = p.key[0]
        if client_id in aborted:
            results.append(ActionResult(p, ActionStatus.ABORTED, None, 0, f"Not attempted: {aborted[client_id]}"))
            continue
        if p.key in done:
            results.append(ActionResult(p, ActionStatus.ABORTED, None, 0, "Duplicate action in plan; not repeated"))
            continue
        done.add(p.key)
        adapter = adapters.get(client_id)
        if adapter is None:
            results.append(ActionResult(p, ActionStatus.FAILED, clock(), 0, "No adapter for this download client"))
            continue
        if p.action is RuleAction.TAG and not (p.tag or "").strip():
            results.append(ActionResult(p, ActionStatus.FAILED, clock(), 0, "Tag action has no tag configured"))
            continue
        try:
            _call(adapter, p)
        except TorrentNotFoundError as exc:
            results.append(ActionResult(p, ActionStatus.GONE, clock(), 0, _err(exc)))
        except (ServiceUnreachableError, AuthenticationError) as exc:
            results.append(ActionResult(p, ActionStatus.FAILED, clock(), 0, _err(exc)))
            aborted[client_id] = f"client failed earlier in this run ({type(exc).__name__})"
        except IntegrationError as exc:
            results.append(ActionResult(p, ActionStatus.FAILED, clock(), 0, _err(exc)))
        except Exception as exc:  # adapter bug: state unknown, stop touching this client
            results.append(ActionResult(p, ActionStatus.FAILED, clock(), 0, f"Unexpected error: {_err(exc)}"))
            aborted[client_id] = "unexpected adapter error earlier in this run"
        else:
            freed = p.reclaimable_bytes if (p.action is RuleAction.REMOVE_WITH_DATA and p.delete_data) else 0
            results.append(ActionResult(p, ActionStatus.OK, clock(), freed))
    return results
