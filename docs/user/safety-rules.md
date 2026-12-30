# How the safety rules work

ArrJanitor decides in two stages. First, is the torrent **superseded**? Second, is it **safe to act on yet**? A torrent
that fails the first stage is never touched, whatever the rules say. (Torrents that their tracker has deleted follow
[their own path](unregistered.md), if you turn it on.)

This page is the reference. For a gentler introduction see [Modes and approvals](modes.md) and
[Cross-seeds and cross-seed cleanup](cross-seeds.md).

## Stage 1: is it superseded?

For each torrent in each download client, ArrJanitor checks, for every Sonarr/Radarr instance:

1. **Did an *arr grab it?** It matches the torrent hash against the *arr history's download id (case does
   not matter). Torrents you added by hand, cross-seeds and anything with another label are never
   candidates (`not_grabbed_by_arr`).
2. **Is it complete**, and **out of the *arr queue**? (`not_complete`, `in_arr_queue`)
3. **Was it imported?** Grabbed but never imported (failed, blocked or ignored downloads) means it is kept
   (`never_imported`).
4. **For every episode or movie imported from it: is the current library file from a *later* import of a
   *different* download?** The current file is traced back to the import that produced it: by file id
   first, then by path (following renames), then by time.
   - Still the current file -> kept (`still_current`). This is why a **season pack stays while even one
     episode still comes from it**.
   - Cannot tell where the current file came from -> kept (`current_file_unmatched`).
   - Episode or movie deleted, or its file missing -> kept (`media_removed`, `media_file_missing`).
5. Only when **every** item it fed was replaced, in **every** instance that grabbed it, is the torrent
   **superseded**. The time it was superseded is when the **last** of those items was replaced.

6. **Media servers (optional):** if a Plex server still lists a file from the torrent, it is kept
   (`still_in_media_server`). See [Plex check](plex.md).

If any instance, client or media server cannot be read, the scan is `partial`, **no action runs** and no
candidate changes state.

## Stage 2: the rule for this torrent

### Which rule applies

Rules other than the default are checked in priority order (lowest number first). A rule matches when one
of its **tracker patterns** matches one of the torrent's tracker host names:

- `example.org` matches `example.org` and any subdomain, such as `tracker.example.org`.
- `*.example.org` matches subdomains only.

If no rule matches, or the torrent has no trackers, the **default rule** applies. Only host names are used.
Announce URLs contain your passkey and are never stored or shown.

### Checks

| Check | Passes when |
|---|---|
| Exclusions | the torrent's label/category/tag is not on the exclusion list, and its hash is not excluded |
| Grace period | at least *grace* hours have passed **since it was superseded**, not since it was grabbed |
| Seed time | seeding time reported by the client >= minimum (or time since completion, if the client does not report seeding time) |
| Ratio | ratio >= minimum |
| Requirement | **both**: every configured threshold must pass. **either**: one is enough. Leave a threshold empty to ignore it |

If the client does not report a value that a threshold needs, that threshold fails (`seed_data_unknown`).
The result is:

- `kept`: excluded, or blocked by the cross-seed "skip" policy. Stays that way.
- `waiting`: the grace period or seed requirement is not met yet.
- `eligible`: everything passes.

### Cross-seeds

If another torrent in the same client uses the same files (same content path, a parent folder, or a common
file), the data is shared. Depending on **Rules > Global safety > Cross-seeded data**:

- **Remove the torrent only, keep the shared data** (default): "remove with data" becomes "remove and keep data",
  so the cross-seed keeps seeding. Reclaimable space shows 0.
- **Skip the torrent entirely**: the candidate is `kept` and nothing happens.

Across *different* clients, the paths are often not comparable (each container mounts the data elsewhere), so
a torrent in another client also counts as sharing data when it has the same content path, or the same torrent
name and total size, or a file with the same name and size. The candidate lists those torrents under "shares
data with other clients".

#### Possible linked copies (same client, another folder)

Cross-seed tools often add the cross-seed in its own folder (for example `/data/torrents/links/...`) and fill it
with **links** to the original's files. Through the download client's API, ArrJanitor sees two torrents with the
same files (same names and sizes) in different folders, and cannot tell how they were made:

| The cross-seed's files are | Deleting the original's data |
|---|---|
| **symlinks** (shortcuts pointing at the original's files) | **breaks the cross-seed**: its files point at nothing, it errors and stops seeding |
| **hardlinks** (the same file under a second name) | is safe; the space is freed only when the cross-seed is removed too |
| **copies** | is safe and frees the space |

So the setting **Rules > Global safety > "My cross-seeds use hardlinks or copies (not symlinks)"** decides:

- **Off (default, safer):** such a torrent is treated like shared data. With "remove the torrent only" the original
  is removed and its **data is kept**; with "skip" it is kept. The candidate shows *"N other torrent(s) in this
  client have the same files in another directory; if they were linked with symlinks, deleting this data would
  break them"* and lists them.
- **On:** the data is deleted as the rule says. Because the copy may be a hardlink that still holds the blocks, the
  candidate is marked **"May not free space"** and the dashboard shows space as **"up to"**.

Turn it on **only** if you know your cross-seed tool uses hardlinks or copies (check its link type setting, e.g.
`linkType` in cross-seed). If it uses symlinks, or you are not sure, leave it off. This only changes same-client
copies in *different* folders: data that really overlaps by path, and matches in another client, are always
protected.

Earlier development builds treated such copies as separate data and deleted the original's data; the release
protects them by default.

#### Reclaimable space is an upper bound

"Reclaimable", "Ready now" and "Freed" count the torrent's full size. The disk space is actually freed only when
the last link to the files is gone. When Sonarr/Radarr imported by **hardlink** (the usual setup), the library
file keeps the blocks, so removing the torrent frees nothing until the library file is replaced or deleted; the
same goes for a hardlinked cross-seed. Only the linked-copy case above is flagged ("up to", "May not free space"),
because ArrJanitor cannot see link counts through the clients' APIs.

### Cleaning up cross-seeds (optional)

Off by default (**Rules > Global safety > Clean up cross-seeds**, API setting `clean_cross_seeds`). With it off,
nothing in this section applies and a torrent that Sonarr/Radarr did not grab is always kept
(`not_grabbed_by_arr`).

With it on, a torrent that no arr grabbed but that holds files of arr-grabbed torrents ("a cross-seed of" them,
shown with a **Cross-seed** badge and a "Cross-seed of" list) can become a candidate. ArrJanitor needs proof:

| Check | Kept with |
|---|---|
| Every media file (1 MiB or larger) has the same **file name and exact size** as a file of an arr-grabbed torrent, in any download client; the top folder may differ. Every file size is known. | `cross_seed_unmatched` ("3 of 6 media files match no arr-grabbed torrent", "file sizes unknown") |
| **Every** matching arr-grabbed torrent ("original") is superseded, the same release is not current again (no library file with the same size), Plex does not list it, it is not in the arr queue | `cross_seed_parent_not_superseded` (names the original and why: `still_current`, `never_imported`, ...) or `still_in_media_server` |
| Every enabled client's file lists are known | `file_lists_incomplete` ("cross-seeds are not judged") |
| It is complete | `not_complete` |

Files under 1 MiB (.nfo, small subtitles, 0-byte files) are ignored on both sides. A torrent that matches no
arr-grabbed torrent at all is not a cross-seed of your library and stays `not_grabbed_by_arr`.

A proven cross-seed (`superseded_cross_seed`) is then a candidate like any other, under **its own** tracker's rule
(seed time, ratio, grace from the moment its last original was superseded), exclusions, approval and cap.
Nothing is inherited from the original: a cross-seed on a strict tracker waits for that tracker.

ArrJanitor stores which originals proved each cross-seed. When an original is removed (by ArrJanitor or by hand)
the stored proof still counts, across scans and restarts, and is re-checked against Sonarr/Radarr every scan: if
the media is gone from the library or the same release is current again, the cross-seed is kept. An original that
ArrJanitor never saw in a download client proves nothing; a torrent you add later is never proven by an original
that is already gone.

**Torrents with the same data are removed together.** The original and its cross-seeds that share data (same
files by path, the same name and size in another client, or a copy in another folder of the same client while the
hardlinks setting is off) form a *group*:

- Data is deleted only when **every** member is a candidate and eligible; until then eligible members wait with
  *"Waiting for N torrent(s) with the same data to meet their own rules"* (`group_waiting`). The candidate's
  detail lists the group under **Removed together** and names the member it waits for.
- The members run in one scan, one after the other: cross-seeds first, the arr-grabbed original last. If one fails,
  the rest of the group is not attempted (`aborted`), Activity records one **Group stopped** entry naming the
  member that failed, and the next scan tries again with what is left. Activity can be filtered by group.
- The cap counts every member. A group that does not fit in what is left of this run's cap waits for the next run;
  a group larger than **max actions per run** waits with a message giving its size, so you can raise the cap.
- Manual approval: nothing in the group runs until **every** member is approved (`group_incomplete` on the
  approved ones, `not_approved` on the others). Approving the last one runs the whole group.
- Report only and dry run plan the group and call nothing.
- If a member stops being a candidate (it becomes current again, you exclude or skip it), the group is gone and the
  others are handled by the normal rule for shared data above: removed without their data, or skipped.
- With **"My cross-seeds use hardlinks or copies"** on, copies in another folder of the same client are not group
  members: each is removed with its own data when its own rule allows, and space shows as "up to" while any copy
  stays.

Known limits:

- A cross-seed in **another download client** than its original is removed **without its data** when the group
  goes (its folder may be the same files under another mount point, which ArrJanitor cannot tell apart from a
  separate hardlink copy); the original's data is deleted after it. Its linked files stay on disk and that space is
  not reclaimed. Delete that folder yourself if you know it holds hardlinks.
- Matching uses file names and exact sizes, not file contents. Renamed files are not matched (the cross-seed is
  kept).
- A download client you **disabled** is not read: its torrents never join a group. Its last-seen torrents (and
  those of a client you **removed**, for 30 days) still protect data: a candidate whose files match one of them is
  removed without its data ("Data may be used by a torrent in a client that was not read"). Torrents added after you
  disabled the client are unknown.
- A torrent whose file list is unusable (a file without a name) is shown with the problem, its data is never
  deleted and it proves nothing; it is read again every scan. A file with an unknown size can share data but proves
  nothing; that list is only read again when the torrent changes.

### File lists ("still indexing")

To see which torrents share files, ArrJanitor needs each torrent's file list. Asking the download client for
thousands of file lists at once can overload it (a busy Deluge times out), so file lists are fetched a few at a
time and remembered:

- Each scan fetches the lists it does not have yet, likely candidates first, in batches. Three settings
  (**Settings > Advanced: file-list indexing**) control the pace:

  | Setting | Default | Meaning |
  |---|---|---|
  | File lists per request | 100 | torrents asked about in one request (1-100) |
  | Pause between requests (ms) | 250 | rest time for the client between two requests |
  | Requests per scan while indexing | 10 | requests per client per scan, until indexing is done |

  With the defaults a scan indexes up to 1,000 torrents per client. A client with 3,700 torrents is fully
  indexed after 4 scans. Later scans only fetch new or changed torrents.
- Until **every** torrent's list is known, **no "remove with data" runs** in that client, because an unknown list could
  belong to a cross-seed of the candidate. With more than one client, an incomplete client blocks data deletes in every
  client. Candidates are still found and listed, with the reason *"still indexing file lists (deluge 1,000 of 3,700)"*;
  **Download clients** shows the progress, and the dashboard's *Ready now* tile says how much more becomes ready once
  indexing completes. Pause, label and "remove, keep data" actions are not blocked.
- Lower *File lists per request* or raise the pause if your client struggles during scans; raise *Requests per
  scan while indexing* to finish the first indexing sooner.
- If the client leaves a torrent out of its answer while still listing it, the scan is `partial` (nothing runs).
- Right before acting, ArrJanitor fetches the planned torrents' file lists (and those of the torrents they
  share data with) again, bypassing what it remembered, and plans again. If that fails, the scan is `partial`
  and nothing runs.

qBittorrent has no way to ask for many file lists at once, so there each torrent costs one request.

### Actions

| Action | What the client is asked to do | Space freed |
|---|---|---|
| Remove with data | remove the torrent and delete its files | up to its size (nothing while the files are still hardlinked elsewhere, e.g. in the library) |
| Remove, keep data | remove the torrent, leave the files | none |
| Pause | pause it | none |
| Label/tag | add the rule's label or tag | none |

Pause and label actions run once per candidate.

## Modes, the cap and what ends up happening

- **Report only**: nothing is ever executed. Eligible torrents are listed as `eligible`.
- **Manual approval**: eligible torrents wait as `pending_approval`. Approving one runs it immediately.
  Skip and exclude are permanent until you reset them.
- **Automatic**: eligible torrents are acted on during each scan, oldest-superseded first, up to
  **max actions per run**. The rest wait for the next scan.
- **An approval covers what you approved, or less.** If a later scan would do something **more destructive** than
  the action shown when you approved it (for example "remove, keep data" becomes "remove with data" because you
  turned on the hardlinks setting, a cross-seed disappeared, or the rule changed), the approval is withdrawn: the
  candidate goes back to `pending_approval` marked *"Needs approval again: the action changed from ... to ..."*,
  Activity records "approval revoked", and nothing runs until you approve it again. Changes to a less destructive
  action (data kept instead of deleted, pause instead of remove) keep the approval.
- **Changing the mode** updates the queue at once, without a scan: switching to *Manual approval* turns
  `eligible` into `pending_approval`; switching away turns undecided `pending_approval` back into `eligible`.
  Candidates you already approved, skipped or excluded keep that decision. The change is recorded in
  Activity ("mode changed to manual: 30 candidate(s) re-planned").
- **Dry run** (any mode): plans as automatic mode would, calls nothing, and records the would-be actions in
  the audit log as `dry_run`.
- With cross-seed cleanup on, a [group](#cleaning-up-cross-seeds-optional) of torrents with the same data is
  planned and capped as a whole.

Each action's result (`ok`, `failed`, `gone`, `aborted`) is written to the audit log with the rule, the
reasons and the space freed.

## Planned
- Jellyfin/Emby as media servers.
- A hardlink-aware check of the space actually freed.

## Rare torrents

When a torrent has only a few seeders and you remove it, others may no longer be able to get it. **Rules > Global safety
> Protect rare torrents** (off by default) makes ArrJanitor ask you first, in automatic mode too.

- **The number of seeders includes you**, because that is how trackers count. With the default limit of 3, a torrent
  that you and two others seed is rare. It is the number your client last heard from the tracker.
- **An unknown number counts as rare.** Some clients do not know it for torrents whose tracker does not answer.
- **Nothing is protected for ever.** A rare torrent that passes every other rule is shown as ready, with its number of
  seeders, and waits for your decision. When more people seed it, it is handled like any other.
- Each tracker rule can have its own limit, or 0 for "never rare", also while the global switch is off.
- If a torrent became rare after you approved it, the approval ends and you are asked again. *Remove now* warns you.
- It does not apply to unregistered torrents (their tracker no longer counts) or to rules that only pause or label.
