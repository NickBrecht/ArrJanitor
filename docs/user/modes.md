# Modes and approvals

ArrJanitor has three modes (**Settings > Mode**, API setting `mode`). The mode decides what happens to a candidate
that has passed every check (`eligible`). It never changes *which* torrents are candidates.

| Mode | API value | What happens to an eligible candidate |
|---|---|---|
| **Report only** (default) | `report` | Nothing. It is listed as `eligible`, with the action that would run. |
| **Manual approval** | `manual` | It waits as `pending_approval` until you approve, skip or exclude it. Approving runs the action straight away. You can also [approve in advance](#approving-in-advance) what is not ready yet. |
| **Automatic** | `auto` | It is acted on during the next scan, oldest-superseded first, up to **max actions per run** (default 10). The rest wait for the next scan. |

**Start in report mode.** Let a few scans run, read **Candidates** and the reasons, add a rule per private tracker,
and use **Dry run** to see the exact actions. Then move to manual approval for a while, and to automatic only when
the candidates look right to you.

## Dry run

**Dashboard > Dry run** (`POST /api/v1/runs {"dry_run": true}`) works in every mode: it plans exactly as automatic mode
would, calls nothing, and records the would-be actions in Activity as `dry_run`.

## Approving

In manual approval, **Candidates** shows `pending_approval` candidates with their planned action (remove with data,
remove and keep data, pause, label). For each one, or for a selection (up to 500 at a time):

| Button | API verb | Effect |
|---|---|---|
| Approve | `approve` | Runs the action now. Manual mode only, except for candidates that need approval in every mode (below). |
| Approve for later | `approve` with `in_advance` | For a `waiting` candidate: the daily check removes it once it is ready. |
| Cancel approval | `cancel` | Takes an approval back that was not carried out yet. |
| Remove now | (own call) | Removes named torrents now, although their waiting rules are not met. See [below](#forcing-a-removal-now). |
| Skip | `skip` | Never acted on until you reset it. |
| Exclude | `exclude` | Adds a hash exclusion: never acted on, also after the torrent changes, until you reset it. |
| Reset | `reset` | Back to the normal queue (removes the hash exclusion that Exclude made). |

**An approval covers what you approved, or less.** If a later scan would do something **more destructive** than the
action shown when you approved it (for example "remove, keep data" becomes "remove with data" because a cross-seed
disappeared or a rule changed), the approval is withdrawn: the candidate goes back to `pending_approval`, marked *"Needs
approval again: the action changed from ... to ..."*, and Activity records "approval revoked". A change to a less
destructive action keeps the approval.

With [cross-seed cleanup](cross-seeds.md#cross-seed-cleanup-optional) on, torrents that share data run as a group:
nothing in the group runs until **every** member is approved; approving the last one runs the whole group.

## Approving in advance

A candidate that still waits, for example for its seed time, can be approved already. It stays `waiting`, is marked as
approved in advance, and shows the date on which it is expected to be removed. This works for replaced torrents and for
unregistered ones, one at a time or for a selection.

**The daily check** removes it. Once a day ArrJanitor does a complete fresh scan and removes what you approved in
advance and what is ready by then. Set the time under Settings (API: `daily_check_enabled`, `daily_check_time`); the
default is 04:00 in the time zone of the container (`TZ`). The dashboard shows the next check and the last result.

- **Without approvals in advance the check does nothing**: it starts no scan and removes nothing.
- An ordinary scan never removes something that you approved in advance, even if it is ready. If you do not want to wait
  for the night, approve it again when it is ready: then it runs at once.
- If ArrJanitor was off at that time, the check runs once after the next start. If a source cannot be read, it tries
  again after 30 minutes, three times at most, and then the next day.
- **The limit per scan applies** (Rules > Global safety, default 10). If more are due, the rest follow on the next days,
  oldest-replaced first; the dashboard says how many are due, how many go tonight and when the last one goes. Raise the
  limit if you want them gone sooner.
- If you move the time to later on the same day, the check runs again that day, with its own limit.
- When the clocks change, the check still runs once per day. A time that does not exist on that day moves by the hour
  that is skipped.

**Your approval covers what you saw, or less.** Every rule and every safety check must pass at the time of the removal.
The approval ends by itself, and the candidate and Activity say why, when

- the removal would now delete more than you approved;
- the reason changed: a replaced torrent turned out to be unregistered, or the other way round;
- it is no longer a candidate, because your library uses it again or its tracker lists it again;
- an exclusion or the cross-seed setting keeps it now;
- it holds more never-imported video files than you were shown;
- its tracker has problems (unregistered torrents only);
- the torrent left the client and came back.

**A later date does not end it.** If you change a rule, or the seeding clock starts again, the candidate shows the new
date and is removed then. Cancel the approval if you do not want that.

Torrents that share data are removed together. If only some of them are approved, the candidate names the others that
still need your approval.

*Report only* never removes anything, so you cannot approve in advance there, and switching to it ends all approvals in
advance. *Automatic* removes most candidates by itself when they are ready; approving in advance is only for those that
[need your approval in every mode](#candidates-that-always-need-your-approval). It is not possible while the daily check
is off.

## Forcing a removal now

You can remove a torrent before its rules are met. This is only possible for torrents that you pick yourself, at most 50
at a time. There is no setting and no schedule for it, and no way to do it for "everything that matches".

1. ArrJanitor shows what would happen: which rules are overridden, with the real numbers ("seeded 5.7 of 7 days, ratio
   0.95 of 1"), the tracker, whether the files are deleted, and how much. **If the seed time or ratio of your rule is
   not met, the tracker may count this as a hit and run.** ArrJanitor does not know the tracker's own rules.
2. You confirm exactly that, within 10 minutes.
3. ArrJanitor does a fresh scan. If the situation is worse than what you confirmed, for example because another torrent
   needs the data or it would delete more, **nothing is removed** and you get a new preview.

Only waiting is overridden: seed time, ratio, the grace period and, for unregistered torrents, the number of scans and
hours and the hold for many at once. The limit per scan does not apply, because you chose every torrent yourself.
Everything else stays as it is. These are never removed by force:

- excluded and skipped torrents (reset them first);
- a torrent that Sonarr, Radarr or Plex still uses, or that is in a download queue;
- a torrent without any tracker (remove it by hand in the client);
- an unregistered torrent while its tracker has problems, or while its trackers do not all say so;
- anything while a source cannot be read;
- a torrent whose rule only pauses or labels it.

Files that other torrents use are kept, as always. If a torrent belongs to a group that shares data, you can remove only
this one and keep the data, or the whole group with every member listed. Forcing one never removes the others silently.

It works in manual and automatic mode, not in *Report only*. Activity records who forced it and what was overridden.

## Candidates that always need your approval

Three kinds of candidates wait for you in automatic mode, too (`requires_approval` in the API):

- **unregistered torrents**: see [Unregistered torrents](unregistered.md);
- **torrents holding video files that no import accounts for**, for example a season pack of which Sonarr imported only
  some episodes. The candidate says how many files; they may be your only copy, so look before you approve. **Videos
  inside `.rar` archives or `.iso` images are not seen by this check.** In automatic mode a partly imported pack of
  archives can still be removed with its data, without asking you. Use manual approval if you have such packs;
- **rare torrents**, if you [switch that on](safety-rules.md#rare-torrents).

If the reason for a removal changes (a replaced torrent turns out to be unregistered, or the other way round), an
earlier approval no longer counts.

## A removal is final

ArrJanitor cannot bring back a removed torrent, and files that were deleted with it are gone from the disk. Use report
mode, dry runs and manual approval to look first; Activity shows afterwards what was removed and why.

## Changing the mode

The queue is updated at once, without a scan: switching to manual approval turns `eligible` into
`pending_approval`; switching away turns undecided `pending_approval` back into `eligible`. Candidates you already
approved, skipped or excluded keep that decision (for approvals in advance see [above](#approving-in-advance)). Activity
records the change.

## Scans and the scheduler

There are two kinds of scans (**Settings > Schedule**). The dashboard shows when each of them runs next.

| | Full scan | Recheck |
|---|---|---|
| Reads | Sonarr, Radarr, Plex and the download clients | the download clients only, and Prowlarr if you use it |
| Looks at | everything | torrents that ArrJanitor already knows |
| Finds newly replaced torrents | yes | no |
| Removes | yes, by your mode and approvals | **never** |
| Runs | once a day at the time of the [daily check](#approving-in-advance), 04:00 by default, or at an interval of your choice; and when you press **Scan now** | every 3 hours |

A recheck keeps seeding times, ratios, seeders and tracker messages up to date, notices when a tracker has problems or a
torrent works again, and starts the waiting time of unregistered torrents earlier. Whether an unregistered torrent can
be removed is decided by a full scan only.

With one full scan a day, that run also removes what you approved in advance. **The longer the time between full scans,
the later a replaced torrent is found.** For most libraries once a day is enough. Approving something that is ready
still acts at once.

New installations use both. If you upgraded from version 2.0, your scan interval stays as it was, rechecks are off, and
you can switch in Settings. A scan in which any Sonarr, Radarr, download client or Plex server could not be read is
`partial`: **no action runs** in it, in any mode.

## When a torrent list is not trusted

A torrent that is missing from the client's list no longer protects the data it shares. ArrJanitor therefore does not
accept every list:

| What it sees | Why |
|---|---|
| an empty list although torrents were known | the client is probably still starting, or lost its state |
| at least 10 known torrents **and** at least 10 % of them missing, or none of 3 or more known ones listed | the same |
| the Deluge Web UI is connected to another daemon | the list belongs to something else |
| the list keeps changing right before a removal | the client is still starting |

Until the list is complete again, nothing is removed from any client and no candidate changes; the dashboard and the
download client show the numbers. **If you really removed that many torrents**, press the accept button there (it names
the number of torrents). Accepting removes nothing; it applies to the next scan and lasts 24 hours. Small changes, such
as removing 2 of 5 torrents, never need it.

## Candidate statuses

| Status | Meaning |
|---|---|
| `waiting` | Superseded, but its rule is not met yet (grace, seed time, ratio), file lists are still being read, or it waits for torrents with the same data. It may be approved in advance. |
| `eligible` | Every check passes; acted on in automatic mode. |
| `pending_approval` | Eligible, waiting for you (manual mode, and automatic mode for the candidates above). |
| `approved` | You approved it; runs at once (or with its group). If you approved it in advance: it is ready, and the next daily check removes it. |
| `skipped` / `excluded` | You decided not to act on it. |
| `kept` | Protected for good (a label exclusion, or the cross-seed "skip" policy). |
| `done` / `failed` / `gone` | The action ran and the client confirmed it / it failed, or the client still lists the torrent / the torrent was already gone. A removed or gone torrent that comes back is evaluated afresh. |
| `not_superseded` | It was a candidate, but is current again (for example re-imported), or its tracker lists it again. |

Every decision and action is in **Activity** (`GET /api/v1/audit`).
