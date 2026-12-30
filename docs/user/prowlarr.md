# Prowlarr as a second opinion

When a tracker says that a torrent is gone, that is one source, and trackers make mistakes. If you use Prowlarr,
ArrJanitor can also look on the **tracker's own site**, through the indexer you already have there. Optional; without it
everything works as described in [Unregistered torrents](unregistered.md).

## What it does and does not do

- **Found on the site:** tracker and site contradict each other. The torrent is held back, an approval you gave ends,
  and the candidate says so. You can still remove it by hand with *Remove now*.
- **Not found:** supports what the tracker says. **It does not prove it.** In a test with 24 healthy torrents one was
  missing from an answer that looked complete, and six more could not be judged. A search for a whole season is more
  reliable, so ArrJanitor asks for that first.
- **No usable answer:** nothing changes. Prowlarr that is down, slow or removed never stops a scan and never leads to a
  removal.
- It only looks for torrents that their tracker reports as deleted, plus one working torrent per search round to check
  that the search works at all. Only the title is sent, to the indexer of that tracker. It never downloads a .torrent
  file, because a tracker may count that as a download.

## Setting it up

1. **Settings > Prowlarr:** address and API key (in Prowlarr: *Settings > General > Security*), then **Test**.
2. **Which site belongs to which tracker:** the address your client talks to and the site's address often differ, so
   tell ArrJanitor once. It suggests a pair when both have the same domain; a suggestion is not used until you confirm
   it. The test looks for one of your working torrents there (not while a scan is running). If it is found by its info
   hash, the pair is proven.
3. Leave trackers without a matching indexer empty. They are handled as without Prowlarr.

![Prowlarr settings](../img/prowlarr.png)

At most 10 searches per indexer are sent in 24 hours, tests and control searches included (*Searches per day*). Your
indexers may have limits of their own.

## What the answers mean

| Shown | Meaning |
|---|---|
| Still listed | The site has exactly this torrent (same info hash). |
| Maybe listed | This indexer shows no hashes, but there is an entry with the same size or name. It may be yours or a new upload. |
| Not found | A complete answer with other releases of the same title, but not yours. |
| No answer | The indexer did not answer, the list was cut off or the indexer is set to free leech only, nothing was shown for this title, or a working torrent was not found either. The reason is shown. |

ArrJanitor searches at the end of a scan, after everything it removes, so that a slow search never delays a removal.
What it finds counts from the next scan on. If a working torrent of a tracker is not found, ArrJanitor tries others the
next day. When that fails three days in a row, the tracker is shown as one that cannot be checked; most often it is
paired with the wrong site. A torrent is looked up at the earliest one day before its [waiting
time](unregistered.md#when-a-torrent-counts-as-deleted) is over, then once a day, and about once a week when it is
settled.

## "Show only": what automatic mode would remove

**Rules > Unregistered torrents** can show which torrents a later version could remove without asking you. **This
version removes none of them by itself**; you approve them as before.

A torrent is shown as "would be removed" when

- it is ready for your approval by all rules for unregistered torrents,
- at least 5 other torrents of that tracker work,
- its files would be kept (where files would be deleted, the decision stays yours), and
- it was not found on the site twice, at least 24 hours apart, and not "maybe listed" in between.

**Would have been removed** keeps a record of each of them and of what happened next. The number to look at is **working
again**: these torrents were not gone, and removing them would have been wrong. Watch it for some weeks. Records stay
for 180 days after the last change, also when the torrent is no longer there.

![The record of what would have been removed](../img/would-be-removed.png)
