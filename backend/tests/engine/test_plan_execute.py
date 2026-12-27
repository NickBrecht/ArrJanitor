"""SPEC 6.5: planning (modes, cap, order) and execution (dry run, every action, every failure branch)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from arrjanitor.contracts.engine import (
    ActionPlan,
    CandidateDecision,
    MediaAssessment,
    PlannedAction,
    TorrentAssessment,
)
from arrjanitor.contracts.errors import (
    AuthenticationError,
    ProtocolError,
    ServiceUnreachableError,
)
from arrjanitor.contracts.models import (
    ActionStatus,
    ClientKind,
    DecisionStatus,
    DownloadClientConfig,
    MediaRef,
    MediaStatus,
    MediaType,
    Mode,
    ReasonCode,
    RuleAction,
)
from arrjanitor.contracts.testing import FakeDownloadClient
from arrjanitor.engine import detect, evaluate, execute, plan

from ._world import World, at, h, policy, rule

FIXED = datetime(2026, 7, 1, tzinfo=UTC)


def clock() -> datetime:
    return FIXED


def decision(n: int, *, client: int = 1, status=DecisionStatus.ELIGIBLE, sup_h: float | None = None,
             action=RuleAction.REMOVE_WITH_DATA, delete=True, size=100) -> CandidateDecision:  # fmt: skip
    sup = at(n if sup_h is None else sup_h)
    m = MediaAssessment(MediaRef(1, MediaType.EPISODE, n), "t", MediaStatus.REPLACED, at(0), sup, None)
    a = TorrentAssessment((client, h(n)), f"t{n}", size, True, sup, (1,), (m,), ())
    return CandidateDecision(
        a, status, 1, "r", None, action if status is not DecisionStatus.KEEP else None, delete, (),
        size if delete else 0, None, (),
    )  # fmt: skip


def keys(p: ActionPlan):
    return [a.key for a in p.actions], [(d.key, d.reason.code) for d in p.deferred]


# ------------------------------------------------------------------------------------------- plan


def test_report_mode_plans_nothing() -> None:
    ds = [decision(2), decision(1), decision(3, status=DecisionStatus.WAITING)]
    acts, deferred = keys(plan(ds, mode=Mode.REPORT, approved={(1, h(1)), (1, h(2))}, max_actions=10))
    assert acts == []
    assert deferred == [((1, h(1)), ReasonCode.REPORT_MODE), ((1, h(2)), ReasonCode.REPORT_MODE)]


def test_manual_mode_only_approved() -> None:
    ds = [decision(1), decision(2), decision(3, status=DecisionStatus.KEEP)]
    approved = {(1, h(2).upper()), (1, h(3))}  # approving a KEEP does nothing; key case-insensitive
    acts, deferred = keys(plan(ds, mode=Mode.MANUAL, approved=approved, max_actions=10))
    assert acts == [(1, h(2))]
    assert deferred == [((1, h(1)), ReasonCode.NOT_APPROVED)]


def test_auto_mode_orders_by_superseded_at_then_key_and_caps() -> None:
    ds = [decision(3, sup_h=5), decision(1, sup_h=9), decision(2, sup_h=5, client=2), decision(4, sup_h=1)]
    p = plan(ds, mode=Mode.AUTO, approved=(), max_actions=2)
    acts, deferred = keys(p)
    assert acts == [(1, h(4)), (1, h(3))]
    assert deferred == [((2, h(2)), ReasonCode.CAP_REACHED), ((1, h(1)), ReasonCode.CAP_REACHED)]
    assert p.actions[0].delete_data and p.actions[0].reclaimable_bytes == 100 and p.actions[0].rule_id == 1


@pytest.mark.parametrize("cap", [0, -5])
def test_cap_zero_or_negative_plans_nothing(cap) -> None:
    acts, deferred = keys(plan([decision(1)], mode=Mode.AUTO, approved=(), max_actions=cap))
    assert acts == [] and deferred == [((1, h(1)), ReasonCode.CAP_REACHED)]


def test_waiting_and_keep_never_planned() -> None:
    ds = [decision(1, status=DecisionStatus.WAITING), decision(2, status=DecisionStatus.KEEP)]
    assert keys(plan(ds, mode=Mode.AUTO, approved={(1, h(1)), (1, h(2))}, max_actions=10)) == ([], [])


def test_duplicate_decisions_planned_once() -> None:
    p = plan([decision(1), decision(1)], mode=Mode.AUTO, approved=(), max_actions=10)
    assert len(p.actions) == 1


def test_delete_flag_inconsistency_never_deletes() -> None:
    p = plan([decision(1, delete=False)], mode=Mode.AUTO, approved=(), max_actions=10)
    assert not p.actions[0].delete_data and p.actions[0].reclaimable_bytes == 0
    p = plan([decision(1, action=RuleAction.PAUSE, delete=True)], mode=Mode.AUTO, approved=(), max_actions=10)
    assert not p.actions[0].delete_data


# ---------------------------------------------------------------------------------------- execute


def fake(client_id: int, hashes, **kw) -> FakeDownloadClient:
    w = World()
    ts = [w.torrent(x, client=client_id) for x in hashes]
    return FakeDownloadClient(DownloadClientConfig(client_id, f"c{client_id}", ClientKind.DELUGE, "http://127.0.0.1:1"),
                              torrents=ts, **kw)  # fmt: skip


def pa(n: int, action=RuleAction.REMOVE_WITH_DATA, *, client=1, delete=None, tag=None) -> PlannedAction:
    delete = (action is RuleAction.REMOVE_WITH_DATA) if delete is None else delete
    return PlannedAction((client, h(n)), f"t{n}", action, delete, tag, 100, 100 if delete else 0, 1, at(n))


class ExplodingAdapter:
    """Any attribute access other than ``config`` fails the test: proves dry run touches nothing."""

    def __init__(self) -> None:
        object.__setattr__(self, "config", DownloadClientConfig(1, "x", ClientKind.DELUGE, "http://127.0.0.1:1"))

    def __getattribute__(self, name):
        if name in ("config", "__class__", "__dict__"):
            return object.__getattribute__(self, name)
        raise AssertionError(f"dry run touched adapter.{name}")


ALL_ACTIONS = ActionPlan(
    actions=(
        pa(1, RuleAction.REMOVE_WITH_DATA),
        pa(2, RuleAction.REMOVE_KEEP_DATA),
        pa(3, RuleAction.PAUSE),
        pa(4, RuleAction.TAG, tag="superseded"),
    ),
    deferred=(),
)


@pytest.mark.parametrize("dry", [True, 1, "yes", None])
def test_dry_run_makes_zero_adapter_calls(dry) -> None:
    client = fake(1, [h(i) for i in range(1, 5)])
    results = execute(ALL_ACTIONS, {1: client, 2: ExplodingAdapter()}, dry_run=dry, clock=clock)
    assert client.calls == []
    assert len(client.torrents) == 4
    assert [r.status for r in results] == [ActionStatus.DRY_RUN] * 4
    assert all(r.bytes_freed == 0 and r.executed_at == FIXED for r in results)


def test_dry_run_with_exploding_adapter() -> None:
    plan_ = ActionPlan(actions=tuple(pa(i) for i in range(1, 4)), deferred=())
    results = execute(plan_, {1: ExplodingAdapter()}, dry_run=True, clock=clock)
    assert [r.status for r in results] == [ActionStatus.DRY_RUN] * 3


def test_real_run_each_action_calls_adapter() -> None:
    client = fake(1, [h(i) for i in range(1, 5)])
    results = execute(ALL_ACTIONS, {1: client}, dry_run=False, clock=clock)
    assert client.calls == [
        ("remove", h(1), {"delete_data": True}),
        ("remove", h(2), {"delete_data": False}),
        ("pause", h(3), {}),
        ("add_tag", h(4), {"tag": "superseded"}),
    ]
    assert [r.status for r in results] == [ActionStatus.OK] * 4
    assert [r.bytes_freed for r in results] == [100, 0, 0, 0]
    assert all(r.executed_at == FIXED for r in results)


def test_remove_with_data_flag_false_keeps_data() -> None:
    client = fake(1, [h(1)])
    execute(ActionPlan((pa(1, delete=False),), ()), {1: client}, dry_run=False, clock=clock)
    assert client.calls == [("remove", h(1), {"delete_data": False})]


def test_gone_is_not_failure() -> None:
    client = fake(1, [h(2)])  # h(1) not present
    res = execute(ActionPlan((pa(1), pa(2)), ()), {1: client}, dry_run=False, clock=clock)
    assert [r.status for r in res] == [ActionStatus.GONE, ActionStatus.OK]
    assert res[0].bytes_freed == 0 and res[0].error


@pytest.mark.parametrize("exc", [ServiceUnreachableError("down"), AuthenticationError("bad pw"), RuntimeError("bug")])
def test_unreachable_auth_or_bug_aborts_rest_of_that_client_only(exc) -> None:
    c1 = fake(1, [h(1), h(2), h(3)], fail_on={h(1): exc})
    c2 = fake(2, [h(4)])
    plan_ = ActionPlan((pa(1), pa(4, client=2), pa(2), pa(3)), ())
    res = execute(plan_, {1: c1, 2: c2}, dry_run=False, clock=clock)
    assert [r.status for r in res] == [ActionStatus.FAILED, ActionStatus.OK, ActionStatus.ABORTED, ActionStatus.ABORTED]
    assert [c[1] for c in c1.calls] == [h(1)]  # nothing attempted after the failure
    assert res[2].executed_at is None and res[2].error
    assert res[1].bytes_freed == 100


def test_other_integration_error_continues() -> None:
    c1 = fake(1, [h(1), h(2)], fail_on={h(1): ProtocolError("weird")})
    res = execute(ActionPlan((pa(1), pa(2)), ()), {1: c1}, dry_run=False, clock=clock)
    assert [r.status for r in res] == [ActionStatus.FAILED, ActionStatus.OK]
    assert res[0].error == "weird" and res[0].bytes_freed == 0
    assert h(2) not in c1.torrents


def test_missing_adapter_and_tag_without_tag_fail_without_calls() -> None:
    c1 = fake(1, [h(1)])
    res = execute(ActionPlan((pa(1, RuleAction.TAG, tag=None), pa(2, client=9)), ()), {1: c1},
                  dry_run=False, clock=clock)  # fmt: skip
    assert [r.status for r in res] == [ActionStatus.FAILED, ActionStatus.FAILED]
    assert c1.calls == []


def test_duplicate_action_not_repeated() -> None:
    c1 = fake(1, [h(1)])
    res = execute(ActionPlan((pa(1), pa(1)), ()), {1: c1}, dry_run=False, clock=clock)
    assert [r.status for r in res] == [ActionStatus.OK, ActionStatus.ABORTED]
    assert len(c1.calls) == 1


def test_error_messages_truncated() -> None:
    c1 = fake(1, [h(1)], fail_on={h(1): ProtocolError("x" * 5000)})
    res = execute(ActionPlan((pa(1),), ()), {1: c1}, dry_run=False, clock=clock)
    assert len(res[0].error) <= 500


# ------------------------------------------------------------------------------------ full pipeline


def pipeline_world() -> tuple[World, list]:
    w = World()
    out = []
    for i in range(1, 4):
        m = w.ep(i)
        old, new = h(10 + i), h(20 + i)
        w.grab(old, m, at(i))
        w.imp(old, m, at(i + 0.1), f"/tv/{i}.old.mkv")
        w.grab(new, m, at(10 + i))
        w.imp(new, m, at(10 + i + 0.1), f"/tv/{i}.new.mkv")
        w.torrent(old)
        w.torrent(new)
        out.append(old)
    return w, out


@pytest.mark.parametrize("action", list(RuleAction))
def test_pipeline_dry_run_then_real_for_every_action(action) -> None:
    w, olds = pipeline_world()
    snap = w.snapshot()
    now = at(1000)
    pol = policy(default=rule(9999, default=True, action=action, tag="old"))
    ds = evaluate(detect(snap, now), snap, pol, now)
    assert sorted(d.assessment.key[1] for d in ds) == sorted(olds)
    p = plan(ds, mode=Mode.AUTO, approved=(), max_actions=2)
    client = FakeDownloadClient(DownloadClientConfig(1, "c", ClientKind.DELUGE, "http://127.0.0.1:1"),
                                torrents=snap.clients[0].torrents)  # fmt: skip
    dry = execute(p, {1: client}, dry_run=True, clock=clock)
    assert client.calls == [] and [r.status for r in dry] == [ActionStatus.DRY_RUN] * 2
    real = execute(p, {1: client}, dry_run=False, clock=clock)
    assert [r.status for r in real] == [ActionStatus.OK] * 2
    touched = [c[1] for c in client.calls]
    if action is RuleAction.TAG:
        assert {c[2]["tag"] for c in client.calls} == {"old"} and all(d.action_tag == "old" for d in ds)
    else:
        assert all(d.action_tag is None for d in ds)
    assert touched == olds[:2]  # oldest superseded first, cap respected, new releases never touched
    assert len(client.torrents) == (4 if action in (RuleAction.PAUSE, RuleAction.TAG) else 2) + 2
