# Plex check and path mappings

With a Plex server configured, ArrJanitor adds one more rule on top of everything in
[safety rules](safety-rules.md): **a torrent is never removed while Plex still lists a file that came from it.**
This is optional; without a media server nothing changes. Jellyfin and Emby may follow later.

## How the check decides

For every torrent that Sonarr/Radarr say is fully replaced, ArrJanitor reads every movie and TV library in Plex
(music libraries are skipped) and keeps the torrent if either is true:

- **Path match:** Plex lists a library path that was produced by an import from this torrent, including later
  renames and old paths of files the *arr has already deleted (Plex may not have rescanned yet).
- **Name and size match:** Plex lists a file with the same file name (ignoring case) and the same size as a
  file inside the torrent, wherever it is.

A kept torrent shows the reason **"still in media server"**, for example *Plex 'home' still lists Dune (2021)
(Movies)*. The candidate page lists which server and which file matched (path or name and size).

If Plex cannot be read (down, token rejected, a library that returns nothing at all), the scan is **partial**
and **nothing is removed** in that scan. An empty listing counts as a failure on purpose: a wrong token or an
unmounted library must never look like "Plex lists nothing".

## Where kept torrents show up

Torrents kept only because Plex still lists their files are not hidden. The dashboard says *"N torrents kept by
a media server"* (a link), **Candidates** has a **Kept by media server** filter, and every run summary counts them
("... 6 kept by media server"). Each one names the Plex file that keeps it. They become candidates by themselves at
a later scan once Plex stops listing those files.

## In-place upgrades: rescan Plex

Often Sonarr/Radarr put the upgraded file at the **same path** as the old one (naming without a quality in it,
PROPER/REPACK, a same-quality re-grab). Plex then lists the same path before and after the upgrade, so the path
alone cannot tell old from new. ArrJanitor compares sizes:

- If Plex reports the **same size as the new file** in Sonarr/Radarr, Plex has seen the upgrade, and that path no
  longer protects the old torrent.
- If Plex still reports the **old size** (it has not rescanned), or a size is unknown, the old torrent is kept
  (*still in media server*) until Plex rescans.

For a season pack, every episode must have been seen by Plex: one episode Plex has not rescanned keeps the whole
pack. So if upgraded torrents sit in *Kept by media server* for long, **rescan the library in Plex** (or turn on
*Scan my library automatically* / *Run a partial scan when changes are detected*), and empty the trash (below).

Accepted limits: if the new file has exactly the old file's byte count and Plex has not rescanned, the old entry
cannot be told apart and does not protect the torrent (two video releases with an identical byte count are very
unlikely). And a new file with the same name and size as a file inside the old torrent always keeps that torrent.

## Adding Plex

**Media servers > Add**:

| Field | What to enter |
|---|---|
| Name | anything, e.g. `home` |
| URL | the Plex server's address, e.g. `http://192.168.1.10:32400` (or `http://plex:32400` in a shared Docker network) |
| Token | your `X-Plex-Token` (below). Stored like the other secrets: masked in the UI and API, never logged, sent only as a header. |
| Path mappings | only if Plex sees your media under different paths than Sonarr/Radarr (below) |

**Finding the token:** in Plex Web, open any movie, choose *Get Info* > *View XML*. The address of the page
that opens ends in `X-Plex-Token=...`; copy the value after the `=`. (Plex's support article "Finding an
authentication token / X-Plex-Token" describes the same steps.) Treat it like a password.

Use **Test**. It shows the Plex version; the first scan stores how many files Plex listed
(`last_file_count` on the media server).

## Path mappings (Unraid example)

The path match compares paths as **Sonarr/Radarr** see them. If Plex runs in a container with different
volume mappings, translate Plex's prefixes into the *arr prefixes.

Typical Unraid setup:

| Container | Host path | Container path | A movie as that container sees it |
|---|---|---|---|
| Radarr | `/mnt/user/Media/Movies` | `/media/movies` | `/media/movies/Dune (2021)/Dune.mkv` |
| Plex | `/mnt/user/Media/Movies` | `/data/movies` | `/data/movies/Dune (2021)/Dune.mkv` |

Mapping to add: **server prefix** `/data/movies` -> **arr prefix** `/media/movies` (and one per other library,
e.g. `/data/tv` -> `/media/tv`). Mappings apply to whole path components and the longest matching prefix wins;
paths that match no mapping are compared unchanged.

Without a needed mapping, the path match cannot work and only the name and size match protects you. That
still catches most cases (the library file usually has the same size as the torrent file, and often the same
name), but configure the mapping anyway.

## "Empty trash" in Plex

When Sonarr/Radarr delete an upgraded file, Plex keeps listing it (as unavailable, in the trash) until its trash
is emptied. ArrJanitor counts those entries as "still listed", so the old torrent **stays until Plex empties its
trash**. This is intended: it errs on the side of keeping. Either enable *Settings > Library > Empty trash
automatically after every scan* in Plex, or run *Empty Trash* on the library now and then.

## Troubleshooting

- **Every scan is partial since adding Plex:** open *Media servers* and read the error. "listed no library files"
  means the token sees no movie/TV library or the libraries are empty; check the token and that the server owner
  account (not a managed user) is used.
- **A torrent stays "still in media server" although the movie was upgraded long ago:** Plex has not rescanned
  the folder (for upgrades at the same path it still reports the old size) or still has the old file in its trash
  (see above). The candidate page names the file Plex lists. Rescan the library and empty the trash in Plex; the
  next ArrJanitor scan picks it up.
