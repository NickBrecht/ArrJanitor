# Unregistered torrents

Trackers delete torrents: a better release replaced them, they broke a rule, or a full season replaced the single
episodes. Your client keeps the torrent and reports an error from the tracker, often "Unregistered torrent". Nobody new
can find you through that tracker any more.

ArrJanitor can list these torrents and remove them **after you approve**. This is off by default. Turn it on under
**Rules > Find torrents that their tracker has deleted** (API setting `clean_unregistered`).

## What it does and does not do

- **Every removal needs your approval**, in automatic mode too. You can approve one, or select several. Report mode only
  lists.
- **Your seeding rules do not apply** (seed time, ratio, grace). They protect your standing on a tracker, and this
  tracker no longer has the torrent. If your tracker still counts seeding for deleted torrents, do not approve them.
- **Exclusions, the limit per scan and every general safety check do apply.** If any Sonarr, Radarr, download client or
  Plex server cannot be read, nothing is removed.
- **Cross-seeds are judged by their own trackers.** A cross-seed that is still registered elsewhere is not touched, and
  its data stays.

## When a torrent counts as deleted

1. The tracker's message is known to mean that. ArrJanitor knows wordings such as "Unregistered torrent", "torrent not
   registered with this tracker", "This torrent does not exist", "Trumped: ..." and "Complete Season Uploaded: ...".
2. It said so in at least 3 scans in a row **and** for at least 48 hours (both can be changed). One good or empty answer
   starts the count again; so does a restart of the client.
3. All trackers of the torrent say so. Deluge shows the answer of only one tracker; a torrent with several trackers
   waits there, because ArrJanitor cannot see the others.

"Unreachable", timeouts, maintenance, rate limits, a wrong passkey and the like never count.

### Messages it does not know

Many trackers write their own text, for example "Other: repacked with more subtitles". Such messages change nothing.
They are listed under **Candidates** in the view for tracker messages, where you can mark one as **Means removed** or
**Ignore**, for one tracker or all. If the torrents have shown the message for a while already, that time counts.
Messages that describe a tracker problem cannot be marked as removed.

ArrJanitor cuts web addresses, passkeys, other long codes and IP addresses out of a message before it stores or shows
it (`<url>`, `<id>`, `<ip>`).

## Many at once: the hold

A tracker with a broken database can answer "unregistered" for everything. ArrJanitor holds back a tracker's torrents
when

- at least 3 of them, and at least half of all you have there, are reported as deleted; or
- at least 10 (and 5 % of what you have there), or 25 in any case, **start** being reported within 24 hours. This hold
  ends after 7 days.

Torrents that were already reported when you turned the feature on do not count as "starting". If you know that the
tracker really deleted them, **Release hold** puts them back in the normal checks; each still needs your approval. With
only 2 torrents on a tracker there is no hold.

## What happens to the files

| Candidate says | When | You can |
|---|---|---|
| Files kept, no choice | something still uses them, or may: your library, Plex, the Sonarr/Radarr queue, another torrent in any client; or the client gave no usable file list | approve; the torrent goes, the files stay |
| Files kept | nothing uses them, but nothing proves that they are unwanted: never grabbed or never imported by Sonarr/Radarr, the item has no file or left your library, some video files were never imported, or the download is incomplete | choose, for this one torrent, to delete them |
| Files deleted too | Sonarr/Radarr imported everything in it and replaced all of it with newer files | choose to keep them |

When you approve a selection, each torrent is handled as its row says, and the confirmation shows how many keep their
files and how many do not. The choice to delete files that would be kept is only available one torrent at a time.

Without Plex configured, ArrJanitor cannot check Plex. Files that are kept are not cleaned up later: once no torrent
uses them they stay on disk until you delete them.

## If a torrent is both replaced and unregistered

It is one candidate. If your rule for replaced torrents is met and removes it, that happens as usual. If the rule
still waits (for example for seed time), or only pauses or labels, the unregistered path offers the removal for your
approval.
