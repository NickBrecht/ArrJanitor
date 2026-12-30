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
    FAILED, continue. SPEC 5.6 X11: a FAILED/ABORTED member of a data group makes the group's remaining members
    ABORTED (not attempted).
    """
    results: list[ActionResult] = []
    if dry_run is not False:  # anything but an explicit False is treated as a dry run
        for p in plan.actions:
            results.append(ActionResult(p, ActionStatus.DRY_RUN, clock(), 0))
        return results

    aborted: dict[int, str] = {}
    failed_groups: set[str] = set()
    done: set[tuple[int, str]] = set()
    for p in plan.actions:
        if p.group is not None and p.group in failed_groups:  # SPEC 5.6 X11
            results.append(
                ActionResult(p, ActionStatus.ABORTED, None, 0, "Not attempted: a torrent with the same data failed")
            )
            continue
        res = _one(p, adapters, aborted, done, clock)
        results.append(res)
        if p.group is not None and res.status in (ActionStatus.FAILED, ActionStatus.ABORTED):
            failed_groups.add(p.group)
    return results


def _one(
    p: PlannedAction,
    adapters: Mapping[int, DownloadClientAdapter],
    aborted: dict[int, str],
    done: set[tuple[int, str]],
    clock: Callable[[], datetime],
) -> ActionResult:
    client_id = p.key[0]
    if client_id in aborted:
        return ActionResult(p, ActionStatus.ABORTED, None, 0, f"Not attempted: {aborted[client_id]}")
    if p.key in done:
        return ActionResult(p, ActionStatus.ABORTED, None, 0, "Duplicate action in plan; not repeated")
    done.add(p.key)
    adapter = adapters.get(client_id)
    if adapter is None:
        return ActionResult(p, ActionStatus.FAILED, clock(), 0, "No adapter for this download client")
    if p.action is RuleAction.TAG and not (p.tag or "").strip():
        return ActionResult(p, ActionStatus.FAILED, clock(), 0, "Tag action has no tag configured")
    try:
        _call(adapter, p)
    except TorrentNotFoundError as exc:
        return ActionResult(p, ActionStatus.GONE, clock(), 0, _err(exc))
    except (ServiceUnreachableError, AuthenticationError) as exc:
        aborted[client_id] = f"client failed earlier in this run ({type(exc).__name__})"
        return ActionResult(p, ActionStatus.FAILED, clock(), 0, _err(exc))
    except IntegrationError as exc:
        return ActionResult(p, ActionStatus.FAILED, clock(), 0, _err(exc))
    except Exception as exc:  # adapter bug: state unknown, stop touching this client
        aborted[client_id] = "unexpected adapter error earlier in this run"
        return ActionResult(p, ActionStatus.FAILED, clock(), 0, f"Unexpected error: {_err(exc)}")
    freed = p.reclaimable_bytes if (p.action is RuleAction.REMOVE_WITH_DATA and p.delete_data) else 0
    return ActionResult(p, ActionStatus.OK, clock(), freed)
