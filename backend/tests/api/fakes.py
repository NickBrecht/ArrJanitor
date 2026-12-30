"""Scripted engine + fake integrations for API/runner tests. Not the real engine."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import (
    MEDIA_SERVER_CHECK,
    ActionPlan,
    ActionResult,
    CandidateDecision,
    DeferredAction,
    MediaServerCheck,
    PlannedAction,
    Reason,
    TorrentAssessment,
)
from arrjanitor.contracts.errors import (
    AuthenticationError,
    IntegrationError,
    ServiceUnreachableError,
    TorrentNotFoundError,
)
from arrjanitor.contracts.events import LogTargetConfig
from arrjanitor.contracts.prowlarr import ProwlarrConfig
from arrjanitor.contracts.testing import (
    FakeArrClient,
    FakeDownloadClient,
    FakeLogSink,
    FakeMediaServerClient,
    FakeProwlarrClient,
)
from arrjanitor.services.runner import Integrations

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def torrent(h: str, client_id: int = 1, name: str | None = None, size: int = 1000, **kw) -> c.TorrentInfo:  # noqa: ANN003
    base = dict(
        client_id=client_id,
        hash=h,
        name=name or f"torrent-{h}",
        save_path="/data",
        content_path=f"/data/{h}",
        size_bytes=size,
        state=c.TorrentState.SEEDING,
        progress=1.0,
        is_complete=True,
        added_at=T0,
        completed_at=T0,
        seeding_time=timedelta(days=30),
        ratio=2.0,
        uploaded_bytes=size * 2,
        trackers=("https://tracker.example.org/announce/SECRETPASSKEY",),
        category="sonarr",
    )
    base.update(kw)
    return c.TorrentInfo(**base)


class ScriptedEngine:
    """decisions[hash] = DecisionStatus -> superseded with that decision; absent -> not grabbed."""

    def __init__(self) -> None:
        self.decisions: dict[str, c.DecisionStatus] = {}
        self.action = c.RuleAction.REMOVE_WITH_DATA
        self.calls: list[str] = []
        self.snapshots: list = []  # every snapshot detect() saw, in order
        self.CAPABILITIES = frozenset({MEDIA_SERVER_CHECK})  # mirrors the engine module constant
        self.extra: dict[str, dict] = {}  # hash -> CandidateDecision field overrides (dataclasses.replace)
        self.assess_extra: dict[str, dict] = {}  # hash -> TorrentAssessment field overrides
        self.groups: dict[str, str] = {}  # hash -> PlannedAction.group (SPEC 5.6 X10)
        self.fail: dict[str, str] = {}  # hash -> error: execute() returns FAILED for it
        self.policies: list = []  # every Policy evaluate() saw

    def detect(self, snapshot, now):  # noqa: ANN001, ANN201
        self.calls.append("detect")
        self.snapshots.append(snapshot)
        out = []
        for cs in snapshot.clients:
            for t in cs.torrents:
                sup = t.hash in self.decisions
                out.append(
                    TorrentAssessment(
                        key=(t.client_id, t.hash),
                        name=t.name,
                        size_bytes=t.size_bytes,
                        superseded=sup,
                        superseded_at=T0 if sup else None,
                        instance_ids=(1,) if sup else (),
                        media=(),
                        reasons=(Reason(c.ReasonCode.SUPERSEDED if sup else c.ReasonCode.NOT_GRABBED_BY_ARR, "x"),),
                        media_server_checks=tuple(
                            MediaServerCheck(m.server_id, m.name, False) for m in snapshot.media_servers
                        )
                        if sup
                        else (),
                    )
                )
        out = [
            dataclasses.replace(a, **self.assess_extra[a.key[1]]) if a.key[1] in self.assess_extra else a for a in out
        ]
        return sorted(out, key=lambda a: a.key)

    def evaluate(self, assessments, snapshot, policy, now):  # noqa: ANN001, ANN201
        self.policies.append(policy)
        out = []
        for a in assessments:
            st = self.decisions[a.key[1]]
            delete = self.action is c.RuleAction.REMOVE_WITH_DATA and st is not c.DecisionStatus.KEEP
            out.append(
                CandidateDecision(
                    assessment=a,
                    status=st,
                    rule_id=policy.rules[-1].id,
                    rule_name=policy.rules[-1].name,
                    tracker_host="tracker.example.org",
                    action=None if st is c.DecisionStatus.KEEP else self.action,
                    delete_data=delete,
                    shares_data_with=(),
                    reclaimable_bytes=a.size_bytes if delete else 0,
                    eligible_at=None,
                    reasons=(
                        Reason(
                            c.ReasonCode.ELIGIBLE
                            if st is c.DecisionStatus.ELIGIBLE
                            else c.ReasonCode.GRACE_NOT_ELAPSED,
                            "x",
                        ),
                    ),
                )
            )
            if a.key[1] in self.extra:
                out[-1] = dataclasses.replace(out[-1], **self.extra[a.key[1]])
        return out

    def plan(self, decisions, *, mode, approved, max_actions):  # noqa: ANN001, ANN201
        self.calls.append(f"plan:{mode.value}")
        actions, deferred = [], []
        for d in sorted(decisions, key=lambda d: (d.assessment.superseded_at, d.assessment.key)):
            if d.status is not c.DecisionStatus.ELIGIBLE:
                continue
            key = d.assessment.key
            if mode is c.Mode.REPORT:
                deferred.append(DeferredAction(key, Reason(c.ReasonCode.REPORT_MODE, "report mode")))
            elif mode is c.Mode.MANUAL and key not in approved:
                deferred.append(DeferredAction(key, Reason(c.ReasonCode.NOT_APPROVED, "needs approval")))
            elif len(actions) >= max_actions:
                deferred.append(DeferredAction(key, Reason(c.ReasonCode.CAP_REACHED, "cap")))
            else:
                actions.append(
                    PlannedAction(
                        key=key,
                        name=d.assessment.name,
                        action=d.action,
                        delete_data=d.delete_data,
                        tag=None,
                        size_bytes=d.assessment.size_bytes,
                        reclaimable_bytes=d.reclaimable_bytes,
                        rule_id=d.rule_id,
                        superseded_at=d.assessment.superseded_at,
                        group=self.groups.get(key[1]),
                    )
                )
        return ActionPlan(tuple(actions), tuple(deferred))

    def execute(self, plan, adapters, *, dry_run, clock):  # noqa: ANN001, ANN201
        self.calls.append(f"execute:dry_run={dry_run}")
        out, dead, stopped = [], set(), set()
        for p in plan.actions:
            if dry_run:
                out.append(ActionResult(p, c.ActionStatus.DRY_RUN, None, 0))
                continue
            if p.key[0] in dead or p.group in stopped:
                out.append(ActionResult(p, c.ActionStatus.ABORTED, None, 0, "Not attempted"))
                continue
            if p.key[1] in self.fail:
                out.append(ActionResult(p, c.ActionStatus.FAILED, clock(), 0, self.fail[p.key[1]]))
                if p.group is not None:
                    stopped.add(p.group)
                continue
            try:
                if p.action in (c.RuleAction.REMOVE_WITH_DATA, c.RuleAction.REMOVE_KEEP_DATA):
                    adapters[p.key[0]].remove(p.key[1], delete_data=p.delete_data)
                elif p.action is c.RuleAction.PAUSE:
                    adapters[p.key[0]].pause(p.key[1])
                out.append(ActionResult(p, c.ActionStatus.OK, clock(), p.reclaimable_bytes))
            except TorrentNotFoundError:
                out.append(ActionResult(p, c.ActionStatus.GONE, clock(), 0))
            except (ServiceUnreachableError, AuthenticationError) as e:
                dead.add(p.key[0])
                out.append(ActionResult(p, c.ActionStatus.FAILED, clock(), 0, str(e)))
            except IntegrationError as e:
                out.append(ActionResult(p, c.ActionStatus.FAILED, clock(), 0, str(e)))
        return out


@dataclass
class FakeWorld:
    """Holds fake clients keyed by instance/client id; the factories hand them out to the app."""

    torrents: dict[int, list[c.TorrentInfo]] = field(default_factory=dict)
    arr_fail: dict[int, IntegrationError] = field(default_factory=dict)
    client_fail: dict[int, IntegrationError] = field(default_factory=dict)
    clients: dict[int, FakeDownloadClient] = field(default_factory=dict)
    seen_arr_configs: list[c.ArrInstanceConfig] = field(default_factory=list)
    seen_client_configs: list[c.DownloadClientConfig] = field(default_factory=list)
    blocked_targets: set[str] = field(default_factory=set)
    arr_events: dict[int, list[c.ArrHistoryEvent]] = field(default_factory=dict)
    arr_library: dict[int, dict[c.MediaRef, c.LibraryItem]] = field(default_factory=dict)
    arr_queue: dict[int, list[str]] = field(default_factory=dict)
    media_files: dict[int, list[c.MediaServerFile]] = field(default_factory=dict)
    media_fail: dict[int, IntegrationError] = field(default_factory=dict)
    seen_media_configs: list[c.MediaServerConfig] = field(default_factory=list)
    prowlarr: FakeProwlarrClient | None = None
    prowlarr_configs: list[ProwlarrConfig] = field(default_factory=list)
    sinks: list[FakeLogSink] = field(default_factory=list)
    sink_error: str | None = None
    lazy_files: bool = False  # clients behave like real adapters: files only via fetch_files

    def make_arr(self, cfg: c.ArrInstanceConfig) -> FakeArrClient:
        self.seen_arr_configs.append(cfg)
        return FakeArrClient(
            cfg,
            events=self.arr_events.get(cfg.id, []),
            library=self.arr_library.get(cfg.id, {}),
            queue=self.arr_queue.get(cfg.id, ()),
            fail_with=self.arr_fail.get(cfg.id),
        )

    def make_client(self, cfg: c.DownloadClientConfig) -> FakeDownloadClient:
        self.seen_client_configs.append(cfg)
        if cfg.id not in self.clients:
            self.clients[cfg.id] = FakeDownloadClient(
                cfg, torrents=self.torrents.get(cfg.id, []), lazy_files=self.lazy_files
            )
        fc = self.clients[cfg.id]
        fc.config = cfg
        fc.fail_with = self.client_fail.get(cfg.id)
        return fc

    def make_prowlarr(self, cfg: ProwlarrConfig) -> FakeProwlarrClient:
        self.prowlarr_configs.append(cfg)
        fake = self.prowlarr or FakeProwlarrClient(cfg)
        fake.config = cfg
        return fake

    def make_sink(self, cfg: LogTargetConfig) -> FakeLogSink:
        self.sinks.append(FakeLogSink(cfg, error=self.sink_error))
        return self.sinks[-1]

    def make_media(self, cfg: c.MediaServerConfig) -> FakeMediaServerClient:
        self.seen_media_configs.append(cfg)
        return FakeMediaServerClient(cfg, files=self.media_files.get(cfg.id, []), fail_with=self.media_fail.get(cfg.id))

    def check_target(self, url: str) -> None:
        from arrjanitor.services.urls import UrlError

        if any(b in url for b in self.blocked_targets):
            raise UrlError("host resolves to a blocked address (link-local/metadata)")

    def integrations(self) -> Integrations:
        return Integrations(
            self.make_arr,
            self.make_client,
            self.check_target,
            self.make_media,
            make_prowlarr_client=self.make_prowlarr,
            make_log_sink=self.make_sink,
        )
