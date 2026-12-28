# Cross-seeds and cross-seed cleanup

This page explains, without assuming you know the details, how ArrJanitor treats cross-seeds: what it protects by
default, what the optional **cross-seed cleanup** does, and what the **hardlinks** setting changes. The exact rules
and every reason code are in [How the safety rules work](safety-rules.md#cross-seeds).

## What a cross-seed is

A *cross-seed* is a second torrent for the same files, usually from another tracker. Tools such as cross-seed or
autobrr find a torrent on tracker B with exactly the files you already downloaded from tracker A, add it to your
download client, and point it at the existing files, so you seed on both trackers from one copy on disk.

Sonarr and Radarr only know the torrent **they** grabbed (the *original*). The cross-seed was added by another tool,
so it has no "grabbed" entry in their history.

How the cross-seed reaches the files depends on the tool's setting:

| The cross-seed's files are | What happens to the cross-seed if the original's data is deleted |
|---|---|
| in the **same folder** as the original | it loses its files: deleting the data breaks it |
| **symlinks** in its own folder (shortcuts to the original's files) | it breaks: its links point at nothing |
| **hardlinks** in its own folder (the same file under a second name) | nothing: it keeps seeding; the disk space comes back only when it is removed too |
| **copies** in its own folder | nothing: it has its own data |

Download clients do not report which of these it is. ArrJanitor sees only names, sizes and folders, so it plans for
the worst case unless you tell it otherwise.

## By default: cross-seeds are protected, never removed

With the default settings:

- A torrent that Sonarr/Radarr did not grab is **never a candidate** (`not_grabbed_by_arr`), whatever it holds.
- When an original is superseded and a cross-seed shares its files, the original is removed **without its data**
  (setting **Rules > Global safety > Cross-seeded data**: *remove the torrent only, keep the shared data*, the
  default), or skipped entirely if you choose *skip the torrent*. The cross-seed keeps seeding.
- "Shares its files" means, in the same client: the same folder or files; or the same file names and sizes in
  another folder (a *possible linked copy*). In another client: the same content path, or the same torrent name and
  size, or a file with the same name and size.

### If a cross-seed disappears

When a torrent that shared the data leaves the client's list and ArrJanitor did not remove it, deleting that data waits
for 24 hours. The list may be short by just that one torrent, and then the cross-seed would lose its files. The
candidate says which torrent it is and until when it waits; an approval you had given is withdrawn. If you removed the
cross-seed yourself, just wait a day, or approve again after that.

## The hardlinks setting

**Rules > Global safety > "My cross-seeds use hardlinks or copies (not symlinks)"** (API setting
`cross_seeds_use_hardlinks`) only changes how a *possible linked copy* is treated: a torrent in the **same client**
with the same files in **another folder**. Files that really overlap by path, and matches in another client, are
always protected, whatever this setting says.

| | Off (default) | On |
|---|---|---|
| What ArrJanitor assumes | the copy **may be symlinks** | the copy is hardlinks or real copies |
| Original superseded, cross-seed cleanup off | the original is removed and its **data is kept** (or skipped, per the policy above) | the original is removed **with its data** as soon as its own rule allows |
| Original superseded, cross-seed cleanup on | the original **waits** for the cross-seed: both are removed together, with the data, when both are eligible (a cross-seed that is not proven: as with cleanup off) | each is removed with its own data when its own rule allows |
| Disk space | freed when the data is deleted | comes back only when the **last** copy is gone; the candidate says *May not free space* and the dashboard *up to* |
| If you are wrong | nothing breaks; you only keep data you could have deleted | if the cross-seed really used **symlinks**, it breaks and stops seeding |

Turn it on only if you know your cross-seed tool uses hardlinks or copies (for cross-seed, its `linkType`
setting). If you are not sure, leave it off.

## "Remove torrent, keep data" and leftover files

*Remove, keep data* tells the client to forget the torrent and leave its files on disk. That is what keeps a
cross-seed working, and it frees no space. The files become **orphans** (on disk, used by no torrent) when the last
torrent that still uses them goes away without deleting them, for example:

- you or another tool later remove the cross-seed without its data;
- with cross-seed cleanup on, a cross-seed in **another download client** is removed without its data (ArrJanitor
  cannot tell whether its folder is the same files under another mount point);
- a torrent was removed without its data because it matched a torrent in a client that was disabled or removed
  ("Data may be used by a torrent in a client that was not read"), and that other torrent no longer exists.

The same happens to data that was kept because a cross-seed still used it: ArrJanitor removes nothing from disk later.

ArrJanitor does not look for or delete orphaned files. If you know a folder is no longer used by any torrent, delete
it yourself. Library files that Sonarr/Radarr imported by hardlink are not orphans: they are your library.

## Cross-seed cleanup (optional)

Off by default: **Rules > Global safety > Clean up cross-seeds** (API setting `clean_cross_seeds`). Turn it on after
your first scans in report mode, look at the candidates, and only then switch modes.

With it on, a cross-seed can become a candidate, but only with **proof** that everything in it is an old version:

1. **Every media file** in it (1 MiB or larger; .nfo files, small subtitles and samples are ignored) has the same
   **file name and exact size** as a file of a torrent that Sonarr/Radarr grabbed, in any of your download clients.
   The folder name may differ. One unmatched file keeps the cross-seed.
2. **Every** one of those grabbed torrents is superseded, the same release is not current again, Plex does not list
   it, and it is not in the arr queue.
3. Every enabled download client's file lists have been read.

A proven cross-seed then follows **its own** tracker's rule (seed time, ratio, grace), exclusions, approval and the
cap. Nothing is inherited from the original: a cross-seed on a strict tracker waits for that tracker's rule.

ArrJanitor remembers which originals proved a cross-seed, so the proof survives the original being removed and app
restarts, and it is re-checked every scan: if the same release becomes current again, the cross-seed is kept. An
original that ArrJanitor never saw in a download client proves nothing.

### Torrents with the same data are removed together

The original and the cross-seeds that share its data form a **group**. Data is deleted only when **every** member is
eligible; until then the eligible ones wait (*"Waiting for N torrent(s) with the same data to meet their own
rules"*). The group runs in one scan, cross-seeds first and the original last, and stops at the first failure
(Activity shows one *Group stopped* entry). In manual approval nothing in the group runs until every member is
approved. The cap counts every member.

If a member stops being a candidate (it becomes current again, or you exclude or skip it), the group is gone and the
others fall back to the default protection above: removed without their data, or skipped.

### Limits

- Matching is by file name and exact size, not file contents. Renamed files are not matched (the cross-seed is
  kept).
- A cross-seed in another download client than its original is removed without its data; its files stay on disk.
- A disabled client is not read; its last-seen torrents (and a removed client's, for 30 days) still protect data,
  but torrents added to it after you disabled it are unknown.

More: [FAQ](faq.md#can-it-clean-up-cross-seeds-of-upgraded-media),
[safety rules: cleaning up cross-seeds](safety-rules.md#cleaning-up-cross-seeds-optional).
