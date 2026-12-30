"""E2E: rare torrents (SPEC 6.9). A torrent with few seeders, ourselves included, or with an unknown number needs the
owner's approval, in automatic mode, too. The number is what the client last heard from the tracker."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from .harness import Stack
from .safety import (
    CLIENTS,
    DAY,
    LONE,
    announce,
    approve,
    base,
    cand,
    codes,
    confirm,
    in_advance,
    lone,
    make_ready,
    movie,
    preview,
    removes,
    set_torrent,
    settle,
    start,
    turn_on,
    unseeded,
    world,
)
from .second_opinion import missing, switch
from .test_daily_check import adv, clocked, to_next, wait_check  # noqa: F401 - adv is a fixture
from .test_force import after_listing, group_world


def swarm(w: Any, h: str, n: int | None, client: str = "deluge") -> None:
    """The tracker counts ``n`` seeders, ourselves included; None: the client does not know."""
    t = w.torrent(client, h)
    if "seeders" not in type(t).model_fields:
        missing("seeders in the mock clients")
    t.seeders = -1 if n is None else n  # what Deluge and Transmission report then


def now(s: Stack, h: str, n: int | None, client: str = "deluge") -> None:
    with world(s) as w:
        swarm(w, h, n, client)


@pytest.fixture
def rare(stack) -> Callable[..., tuple[Stack, dict[str, str]]]:
    """``rare(world, **settings)``: protected at 3 or fewer, manual mode unless said otherwise, no scan yet."""

    def make(w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
        s, r = start(stack, w, mode="report")
        switch(s, **{"protect_rare": True, "mode": "manual", **settings})
        return s, r

    return make


# ------------------------------------------------------------------------------------------- R1, R2: what is rare


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize(
    ("seeders", "code"),
    [
        (1, "rare_torrent"),
        (3, "rare_torrent"),
        (4, None),
        (12, None),
        (None, "seeders_unknown"),
        (0, "seeders_unknown"),
    ],
)
def test_automatic_mode_asks_for_a_rare_one(rare, mocks_mod, client, seeders, code):
    if not seeders and client == "qbittorrent":
        pytest.skip("qBittorrent cannot say that it does not know")
    w = base(mocks_mod, client, protector=False)
    h = w.roles["original"]
    swarm(w, h, seeders, client)
    s, _ = rare(w, mode="auto")
    for _ in range(3):
        run = s.scan()
    if code is None:
        assert removes(s) == [(h, True)] and cand(s, h)["rare"] is False
        return
    c = cand(s, h)
    assert removes(s) == [] and run["status"] == "succeeded", run
    assert (c["status"], c["requires_approval"], c["rare"]) == ("pending_approval", True, True) and code in codes(c), c
    assert (c["planned_action"], c["delete_data"]) == ("remove_with_data", True), "only the approval is added"
    assert c["seeders"] == (seeders or None), "0 cannot be true while we seed"
    assert s.api.get("/dashboard")["rare_pending"] == 1
    text = next(x["message"] for x in c["reasons"] if x["code"] == code)
    assert "you" in text.lower() or not seeders, f"the owner must know that he is counted: {text}"
    approve(s, h)
    assert removes(s) == [(h, True)] and s.api.get("/settings")["mode"] == "auto"


@pytest.mark.parametrize(
    ("switched", "limit", "own", "seeders", "asks"),
    [
        (False, 3, None, 1, False),  # everything off, as after the upgrade
        (False, 3, None, None, False),
        (True, 3, 0, 1, False),  # the rule says never
        (True, 3, 0, None, False),
        (False, 3, 5, 5, True),  # the rule's own limit works alone
        (False, 3, 5, None, True),
        (True, 3, 5, 5, True),
        (True, 10, 2, 5, False),  # the rule's limit wins in both directions
        (True, 10, None, 10, True),
    ],
)
def test_global_limit_and_the_limit_of_a_rule(rare, mocks_mod, switched, limit, own, seeders, asks):
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, seeders)
    s, _ = rare(w, mode="report", protect_rare=switched, rare_max_seeders=limit)
    if own is not None:
        s.api.patch(f"/rules/{s.default_rule()['id']}", {"rare_max_seeders": own})
    s.settings(mode="auto")
    s.scan()
    assert removes(s) == ([] if asks else [(h, True)])
    assert cand(s, h)["rare"] is asks


def test_manual_mode_says_why_it_matters(rare, mocks_mod):
    w = base(mocks_mod, protector=False)
    h, (other, _) = w.roles["original"], movie(w, "Birch Harbor")
    swarm(w, h, 2)
    swarm(w, other, 40)
    s, _ = rare(w)
    s.scan()
    assert {x: cand(s, x)["status"] for x in (h, other)} == dict.fromkeys((h, other), "pending_approval")
    assert (cand(s, h)["rare"], cand(s, other)["rare"]) == (True, False)
    assert "rare_torrent" in codes(cand(s, h)) and "rare_torrent" not in codes(cand(s, other))
    approve(s, h)
    assert removes(s) == [(h, True)]


def test_more_seeders_end_it(rare, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, 3)
    s, _ = rare(w, mode="auto")
    s.scan()
    assert removes(s) == []
    now(s, h, 4)
    s.scan()
    assert removes(s) == [(h, True)]


def test_the_limit_per_run_and_others_are_not_affected(rare, mocks_mod):
    """Three ready ones, one of them rare, limit 2: the rare one takes no place."""
    w = base(mocks_mod, protector=False)
    h, (b, _), (c, _) = w.roles["original"], movie(w, "Birch Harbor"), movie(w, "Cedar Point")
    swarm(w, h, 1)
    s, _ = rare(w, mode="auto", max_actions_per_run=2)
    s.scan()
    assert sorted(removes(s)) == sorted([(b, True), (c, True)])


@pytest.mark.parametrize("action", ["remove_keep_data", "pause"])
def test_other_actions(rare, mocks_mod, action):
    """The swarm loses a seeder whether the data stays or not. Pausing is not asked about (R3)."""
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, 1)
    s, _ = rare(w, mode="report")
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"action": action})
    s.settings(mode="auto")
    s.scan()
    assert removes(s) == [] and cand(s, h)["rare"] is (action != "pause")
    assert bool(s.writes()) is (action == "pause"), s.writes()


@pytest.mark.parametrize("seeders", [1, None])
def test_not_for_unregistered_torrents(rare, mocks_mod, seeders):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead")
    swarm(w, h, seeders)
    s, r = rare(w)
    turn_on(s, r)
    settle(s)
    c = cand(s, h)
    assert c["status"] == "pending_approval" and c["rare"] is False, c
    assert not {"rare_torrent", "seeders_unknown"} & set(codes(c)), c


# --------------------------------------------------------------------------------- R4: became rare after the approval


@pytest.mark.parametrize("seeders", [2, None])
def test_became_rare_before_an_approved_removal(rare, mocks_mod, seeders):
    """Approved while 12 were seeding. The run the approval starts reads the number again."""
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, 12)
    s, _ = rare(w)
    s.scan()
    now(s, h, seeders)
    approve(s, h)
    c = cand(s, h)
    assert removes(s) == [] and c["status"] == "pending_approval", c
    assert c["approval_revoked"]["cause"] == "became_rare" and c["rare"] is True, c
    approve(s, h)  # now the owner has seen it
    assert removes(s) == [(h, True)]


def test_became_rare_while_the_run_was_going_on(rare, mocks_mod):
    """The list at the start still said 12; the one right before acting says 2."""
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, 12)
    s, _ = rare(w)
    s.scan()
    with after_listing(s, lambda: now(s, h, 2)):
        approve(s, h)
    assert removes(s) == [], cand(s, h)
    s.scan()
    assert removes(s) == [] and cand(s, h)["status"] == "pending_approval", cand(s, h)


def test_became_rare_while_automatic_mode_was_about_to_remove_it(rare, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, 12)
    s, _ = rare(w, mode="auto")
    with after_listing(s, lambda: now(s, h, 1)):
        s.scan()
    assert removes(s) == [], cand(s, h)
    s.scan()
    assert removes(s) == [] and cand(s, h)["requires_approval"] is True


@clocked
def test_approved_in_advance_and_rare_on_the_day(adv, mocks_mod, clock):  # noqa: F811
    """``a`` became rare and is withdrawn; ``b`` was shown as rare when it was approved, so it goes; so does ``c``,
    whose number was unknown and is small now: it was shown as rare as well."""
    w = base(mocks_mod, protector=False)
    a, b, c = (unseeded(w, x, new=(20 + n) * DAY) for n, x in enumerate(("Birch Harbor", "Cedar Point", "Dune Road")))
    swarm(w, a, 9)
    swarm(w, b, 2)
    swarm(w, c, None)
    s, _ = adv(w)
    switch(s, protect_rare=True)
    s.scan()
    in_advance(s, a, b, c)
    assert [cand(s, h)["advance_approval"]["rare"] for h in (a, b, c)] == [False, True, True]
    make_ready(s, a, b, c)
    now(s, a, 3)
    now(s, b, 1)
    now(s, c, 2)
    to_next(s, clock)
    wait_check(s, 1)
    assert sorted(removes(s)) == sorted([(b, True), (c, True)])
    assert cand(s, a)["approval_revoked"]["cause"] == "became_rare", cand(s, a)
    (entry,) = s.audit(event="approval_withdrawn", hash=a)
    assert entry["details"]["cause"] == "became_rare"


def test_the_switch_turned_on_after_an_approval(rare, mocks_mod):
    """Approved in advance without the protection; it is switched on before the removal: ask again."""
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    swarm(w, h, 2)
    s, _ = rare(w, protect_rare=False)
    s.scan()
    in_advance(s, h)
    s.settings(protect_rare=True)
    make_ready(s, h)
    s.scan()
    c = cand(s, h)
    assert c["advance_approval"] is None and c["approval_revoked"]["cause"] == "became_rare", c
    assert removes(s) == []


# --------------------------------------------------------------------------------------------- R5: forced removal


@pytest.mark.parametrize("seeders", [1, None])
def test_forcing_a_rare_one_warns(rare, mocks_mod, seeders):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    swarm(w, h, seeders)
    s, _ = rare(w)
    s.scan()
    p = preview(s, h)
    (item,) = p["items"]
    assert item["rare"] is True and item["seeders"] == seeders and item["blockers"] == [] and p["token"], p
    assert any("seed" in x.lower() for x in p["warnings"]), p["warnings"]
    assert confirm(s, p["token"])["status"] == "done" and removes(s) == [(h, True)]


@pytest.mark.parametrize("seeders", [3, None])
def test_rare_since_the_preview_refuses(rare, mocks_mod, seeders):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    swarm(w, h, 12)
    s, _ = rare(w)
    s.scan()
    p = preview(s, h)
    assert p["items"][0]["rare"] is False
    now(s, h, seeders)
    out = confirm(s, p["token"])
    assert out["status"] == "refused" and removes(s) == [], out
    assert out["preview"]["items"][0]["rare"] is True and out["preview"]["token"], out
    assert confirm(s, out["preview"]["token"])["status"] == "done" and removes(s) == [(h, True)]


def test_not_rare_any_more_is_fine(rare, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    swarm(w, h, 2)
    s, _ = rare(w)
    s.scan()
    p = preview(s, h)
    now(s, h, 30)
    assert confirm(s, p["token"])["status"] == "done" and removes(s) == [(h, True)]


# ------------------------------------------------------------------------------------------------- R6: groups


@pytest.mark.parametrize("mode", ["auto", "manual"])
@pytest.mark.parametrize("member", ["original", "cross_seed"])
def test_a_group_waits_for_its_rare_member(rare, mocks_mod, member, mode):
    w = group_world(mocks_mod, seeded=timedelta(days=60))
    swarm(w, w.roles[member], 1)
    s, r = rare(w, mode=mode, clean_cross_seeds=True)
    a, x = r["original"], r["cross_seed"]
    other = x if member == "original" else a
    s.scan()
    s.scan()
    assert removes(s) == [] and cand(s, r[member])["rare"] is True, s.candidates()
    if mode == "manual":
        approve(s, other)
        assert removes(s) == [], "the rare one is not approved"
    approve(s, r[member])
    if mode == "auto" and not removes(s):
        s.scan()
    assert [h for h, _ in removes(s)] == [x, a] and removes(s)[-1] == (a, True), removes(s)


def test_a_group_member_becomes_rare_before_the_removal(rare, mocks_mod):
    w = group_world(mocks_mod, seeded=timedelta(days=60))
    s, r = rare(w, mode="report", clean_cross_seeds=True)
    s.scan()
    s.settings(mode="auto")
    with after_listing(s, lambda: now(s, r["cross_seed"], 1)):
        s.scan()
    assert removes(s) == [], "all or none"


def test_rare_is_read_from_every_client_of_the_same_files(rare, mocks_mod):
    """Two torrents of different trackers are two swarms: only the rare one is held."""
    w = base(mocks_mod, protector=False)
    h, (b, _) = w.roles["original"], movie(w, "Birch Harbor")
    w.torrent("deluge", b).trackers = announce(LONE)
    swarm(w, h, 1)
    swarm(w, b, 50)
    s, _ = rare(w, mode="auto")
    s.scan()
    assert removes(s) == [(b, True)]


def test_a_failed_scan_does_not_forget_it(rare, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = w.roles["original"]
    swarm(w, h, 1)
    s, _ = rare(w, mode="auto")
    s.scan()
    s.mocks.set_fault("deluge", "http500")
    s.scan(expect_status="partial")
    s.mocks.set_fault("deluge", None)
    set_torrent(s, h, tracker_status="Error: Connection timed out")  # the number stays what was last heard
    s.scan()
    assert removes(s) == [] and cand(s, h)["rare"] is True
