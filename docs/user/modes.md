# Modes and approvals

ArrJanitor has three modes (**Settings > Mode**, API setting `mode`). The mode decides what happens to a candidate
that has passed every check (`eligible`). It never changes *which* torrents are candidates.

| Mode | API value | What happens to an eligible candidate |
|---|---|---|
| **Report only** (default) | `report` | Nothing. It is listed as `eligible`, with the action that would run. |
| **Manual approval** | `manual` | It waits as `pending_approval` until you approve, skip or exclude it. Approving runs the action straight away. |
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
| Approve | `approve` | Runs the action now (manual mode only). |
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

## Changing the mode

The queue is updated at once, without a scan: switching to manual approval turns `eligible` into
`pending_approval`; switching away turns undecided `pending_approval` back into `eligible`. Candidates you already
approved, skipped or excluded keep that decision. Activity records the change.

## Scans and the scheduler

Scans run on a schedule (**Settings > Schedule**: *Scan on a schedule*, *Scan every (minutes)*, 5 minutes to 7 days,
default 60 minutes) or when you press **Scan now** on the dashboard. A scan in which any Sonarr, Radarr, download client
or Plex server could not be read is `partial`: **no action runs** in it, in any mode.

## Candidate statuses

| Status | Meaning |
|---|---|
| `waiting` | Superseded, but its rule is not met yet (grace, seed time, ratio), file lists are still being read, or it waits for torrents with the same data. |
| `eligible` | Every check passes; acted on in automatic mode. |
| `pending_approval` | Eligible, waiting for you (manual mode). |
| `approved` | You approved it; runs at once (or with its group). |
| `skipped` / `excluded` | You decided not to act on it. |
| `kept` | Protected for good (a label exclusion, or the cross-seed "skip" policy). |
| `done` / `failed` / `gone` | The action ran / failed / the torrent was already gone from the client. |
| `not_superseded` | It was a candidate, but is current again (for example re-imported). |

Every decision and action is in **Activity** (`GET /api/v1/audit`).
