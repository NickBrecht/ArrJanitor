# Unregistered torrents

Trackers delete torrents: a better release replaced them, they broke a rule, or a full season replaced the single
episodes. Your client keeps the torrent and reports an error from the tracker, often "Unregistered torrent". Nobody new
can find you through that tracker any more.

ArrJanitor can list these torrents and remove them **after you approve**. This is off by default. Turn it on under
**Rules > Find torrents that their tracker has deleted** (API setting `clean_unregistered`).

## What it does and does not do

- **Every removal needs your approval**, in automatic mode too. You can approve one, or select several. Report mode only
  lists.
- **A removal is final.** ArrJanitor cannot bring back a torrent or its files.
- **Your seeding rules do not apply** (seed time, ratio, grace). They protect your standing on a tracker, and this
  tracker no longer has the torrent. If your tracker still counts seeding for deleted torrents, do not approve them.
- **You can approve in advance**, before the 3 scans and 48 hours are over, or force the removal of single torrents. See
  [Approving in advance](modes.md#approving-in-advance).
- **With Prowlarr, ArrJanitor also looks on the tracker's own site** and holds back what is still listed there:
  [Prowlarr as a second opinion](prowlarr.md).
- **Exclusions, the limit per scan and every general safety check do apply.** If any Sonarr, Radarr, download client or
  Plex server cannot be read, nothing is removed.
- **Cross-seeds are judged by their own trackers.** A cross-seed that is still registered elsewhere is not touched, and
  its data stays.

![Unregistered torrents, with the message of the tracker](../img/unregistered.png)

## When a torrent counts as deleted

1. The tracker's message is known to mean that. ArrJanitor knows wordings such as "Unregistered torrent", "torrent not
   registered with this tracker", "This torrent does not exist", "Trumped: ..." and "Complete Season Uploaded: ...".
2. It said so in at least 3 scans in a row (rechecks count) **and** for at least 48 hours (both can be changed). One
   good or empty answer starts the count again; so does a restart of the client.
3. All trackers of the torrent say so. Deluge shows the answer of only one tracker; a torrent with several trackers
   waits there, because ArrJanitor cannot see the others.

"Unreachable", timeouts, maintenance, rate limits, a wrong passkey and the like never count.

### Messages it does not know

Many trackers write their own text, for example "Other: repacked with more subtitles". Such messages change nothing.
They are listed under **Candidates > Trackers**, where you can mark one as **Means removed** or
**Ignore**, for one tracker or all. If the torrents have shown the message for a while already, that time counts.
Messages that describe a tracker problem cannot be marked as removed.

ArrJanitor cuts web addresses, passkeys, other long codes and IP addresses out of a message before it stores or shows
it (`<url>`, `<id>`, `<ip>`).

## A suspected outage: the hold

A tracker with a broken database can answer "unregistered" for everything. ArrJanitor therefore holds back a tracker's
torrents when many of them are reported as deleted, or when you have too few there to compare:

- the ones first reported within the last 8 days, together with those that report other errors, are at least 10 % of
  what you have there. **So on a tracker where 9 or fewer other torrents work, every deleted one is held**: with so few,
  a deletion and an outage look the same;
- at least 3, and at least half of all you have there, are reported as deleted (or all, if you have 2 or more); or
- at least 10 (and 5 % of what you have there) were first reported within 3 days, or 25 within one day.

Deletions that come in one by one over weeks or months are not counted together. While a tracker is held, though, others
that it reports are held as well.

**How a hold ends:**

- **The tracker works again.** ArrJanitor sees that when the torrents that had trouble work again and those that still do
  not are fewer than one in ten. The ones that are left wait another 48 hours and are then offered. If one in ten or more
  is left, they stay held until you release them. A torrent that you remove, or new ones that you add, are no sign that the
  tracker works, so they do not end the hold for the others.
- **You release it.** If you know that the tracker really deleted them, press **Release hold** under **Candidates >
  Trackers** or on the torrent. They go back to the normal checks, and each still needs your approval.
- **By time, only if you want that:** the setting **Let go of torrents after a suspected outage** lets each torrent go a
  number of days after it was first reported (**Rules**, API: `outage_hold_expires`, `outage_hold_days`). **It is off by
  default**, with 14 days filled in. While it is off, time alone never ends a hold, so a torrent on a small tracker can
  stay held until you release it.

After any of these the usual checks still apply: 48 hours, a tracker that works, Prowlarr if you use it, and your
approval.

### First run

Turn the setting **on for the first run, with 2 days**. Torrents that were deleted long ago are then offered after two
days instead of being held. Look at the trackers' own pages first: with 2 days there is no protection against an outage,
so do this only while your trackers work. When you have gone through the list, choose **14 days or switch it off**. What
was offered by then stays offered.

Without this, only small trackers and trackers with many dead torrents are affected: on a large tracker with a few dead
ones they are offered after 48 hours anyway.

### Off or 14 days?

| | Off | On, 14 days |
|---|---|---|
| An outage of 10 days | held | held |
| An outage of 16 days that says "not found" to a third of your torrents | held | the torrents are offered on day 14 |
| A torrent really deleted on a small tracker | held until you release it | offered on day 14 |

Nothing is removed without your approval either way.

### Fixed limits

These numbers cannot be changed: 8 days as "recently reported"; 10 %; 3 torrents and half; 10 torrents and 5 % in 3
days; 25 in a day; and for a tracker with problems (next section) 3 errors and 10 %, or fewer than 80 % working of at
least 5. The only waiting times are the 48 hours and 3 scans, which you can change, and the setting above.

## When a tracker has problems

During an outage a tracker often answers some torrents with "not found" and lets others time out. A single message
proves nothing then. ArrJanitor therefore looks at all your torrents on a tracker together, and treats it as having
problems when

- several of them report an error other than "deleted", and together with the newly deleted ones they are at least 10 %
  of what you have there;
- fewer than four in five work, among at least 5; or
- none of them works and at least one reports another error.

Torrents that were already known to be deleted while the tracker was fine do not count against it.

As long as that lasts:

- none of its torrents is offered for removal, whatever its message says;
- **an approval you already gave is withdrawn**, also if the tracker breaks between your click and the removal:
  ArrJanitor asks the client again right before it removes anything. The candidate says so. Approve again later if you
  still want to;
- the waiting time stands still. When the tracker works again, it **starts from the beginning** (3 scans and 48 hours)
  for the torrents that are still reported as deleted.

This hold cannot be released by hand; it ends when the tracker works again. **Candidates > Trackers** shows for each one
how many torrents work, report errors or are reported as deleted, and since when it is held. Activity records when a
hold starts and ends. Other trackers are not affected.

![How each tracker answers](../img/trackers.png)

Messages ArrJanitor does not know count as errors here; if a tracker is held because of them, mark them.

### Deluge: "skipping tracker announce (unreachable)"

**Symptom.** Deluge shows "skipping tracker announce (unreachable)" for some torrents. It comes and goes, on trackers
that work fine otherwise, and ArrJanitor then counts errors for a tracker that has no problem: its torrents are held
back and the waiting time starts again.

**Cause.** By default Deluge listens on every network address it finds, in a container also on the loopback address
(127.0.0.1). It announces from each of them separately. From an address that cannot reach the tracker the announce is
skipped, and Deluge shows only one of the results, sometimes that one.

**Setting.** Let Deluge listen on its real network interface only: *Preferences > Network > Incoming Address*, or
`listen_interface` in `core.conf`. Enter the network card's name, in a container usually `eth0`, or its own IPv4
address. The name is better in a container, because the address can change. If Deluge uses a VPN, it is the interface of
the VPN (for example `tun0` or `wg0`). Restart Deluge afterwards.

**A wrong value cuts off incoming connections**, and possibly every announce. So check it:

1. Look up the name first: `docker exec <deluge container> ip -4 addr` lists the interfaces with their addresses.
2. After the restart, *Preferences > Network > Test Active Port* must still say that the port is open.
3. Trackers that worked before must show "Announce OK" again after a few minutes, and the "unreachable" messages must be
   gone. **Candidates > Trackers** in ArrJanitor shows the numbers after the next scan.

If something is worse than before, empty the field again and restart.

### Outages it can miss

ArrJanitor treats trouble with 10 % or more of your torrents on a tracker as an outage and holds them. It cannot
recognise

- **an outage that touches only a few torrents** and lasts longer than 48 hours: fewer than about one in ten say "not
  found", and little else fails;
- one that spreads very slowly on a tracker where you have few torrents;
- if you let holds end by time: one that lasts longer than the days you chose.

**A torrent that still exists can then be offered as deleted.** Nothing is removed without your approval. In our
simulation of 270 outages of up to a week, 17 led to such an offer although every torrent was read in every scan. In all
of them fewer than a tenth of the tracker's torrents failed; typically you have 12 torrents there and a single one says
"not found" for three days or more. ArrJanitor cannot tell that from a real deletion.

**Before you approve several torrents of one tracker, look at the tracker's own page:** is it having trouble, and are
these torrents really gone there? If you know that a tracker has trouble, wait. With [Prowlarr](prowlarr.md) ArrJanitor
looks at the site for you.

You can be more careful: raise the minimum time (**Rules**, API setting `unregistered_min_hours`) from 48 to **192
hours**. That covers the first two cases for outages of up to a week. The price is that every torrent that really was
deleted waits 8 days, too.

### Older qBittorrent with many torrents

qBittorrent with a Web API before 2.11.7 has to be asked for every torrent one by one. ArrJanitor does that for at most
1,000 torrents per scan (by default). With more, each scan sees another part of them, and the waiting time of a deleted
torrent can start again and again: **on trackers where you have few torrents, deleted ones may never be offered.**
Nothing is removed wrongly because of this. To avoid it, raise **Settings > Requests per scan while indexing** until one
scan covers all your torrents (one request covers 100 with the default settings), or update qBittorrent.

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
