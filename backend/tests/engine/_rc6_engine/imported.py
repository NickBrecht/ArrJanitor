"""Video files of a torrent that no recorded import accounts for (SPEC 5.8).

"Superseded" only looks at the items the arrs imported. A pack grabbed for 10 episodes of which 8 were imported and
replaced may hold the only copy of the other 2, so such files are counted and the owner is asked.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from arrjanitor.contracts.models import TorrentInfo, normalize_path

from ._common import fold_name

_VIDEO = frozenset(
    ".mkv .mp4 .m4v .avi .ts .m2ts .mov .wmv .mpg .mpeg .webm .vob".split()
)  # fmt: skip
_MIN_BYTES = 1 << 20
_MOVIE_EXTRA_SHARE = 10  # next to a movie, a video under a tenth of the largest one is an extra


def _words(*patterns: str) -> re.Pattern[str]:
    return re.compile(r"(?<![^\W_])(?:" + "|".join(patterns) + r")(?![^\W_])")


# Only believed for a video under half the size of the largest one: these are also words in real titles.
_EXTRA_NAME = _words("samples?", "trailers?", "proof", "featurettes?", r"ncop\d*", r"nced\d*", "creditless")
_EXTRA_FOLDER = _words(
    "samples?", "trailers?", "proof", "featurettes?", "extras", "bonus", "behind the scenes", "deleted scenes",
    "interviews",
)  # fmt: skip
# "cd1", "part 2", ... of one movie or episode; a part number only counts after a year or an episode number, so that
# "Film Part 1" and "Film Part 2" stay two films and "Show Part 1" and "Show Part 2" two episodes
_DISC = re.compile(r"(?<![^\W_])(?:cd|dis[ck]|dvd)[\W_]*\d{1,2}(?![^\W_])")
_PART = re.compile(r"(?<![^\W_])(?:part|pt)[\W_]*\d{1,2}(?![^\W_])")
_EPISODE = re.compile(r"(?<![^\W_])(?:s\d{1,4}[\W_]*e\d{1,4}|\d{1,2}x\d{2,3})")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")


@dataclass(frozen=True, slots=True)
class Source:
    """One imported file: where the arr took it from (None if the history does not say) and what identifies it."""

    instance_id: int
    dropped_path: str | None
    identity: object


def _videos(t: TorrentInfo, movies: bool) -> list[str]:
    """Folded paths of the videos that count, relative to the save path."""
    if not t.files or t.file_list_problem:
        return []
    known = t.file_sizes is not None and len(t.file_sizes) == len(t.files)
    found: list[tuple[str, int | None]] = []
    for i, f in enumerate(t.files):
        path = fold_name(normalize_path(f) or "")
        size = t.file_sizes[i] if known and t.file_sizes is not None else None
        if posixpath.splitext(path)[1] in _VIDEO and (size is None or size >= _MIN_BYTES):
            found.append((path, size))
    largest = max((s for _, s in found if s is not None), default=0)
    return [p for p, size in found if size is None or not _is_extra(p, size, largest, movies)]


def _is_extra(path: str, size: int, largest: int, movies: bool) -> bool:
    if movies and size * _MOVIE_EXTRA_SHARE < largest:
        return True
    if size * 2 >= largest:
        return False
    folder, name = posixpath.split(path)
    plain = re.sub(r"[._-]+", " ", folder)
    return bool(_EXTRA_NAME.search(posixpath.splitext(name)[0]) or _EXTRA_FOLDER.search(plain))


def _without_part(path: str, movies: bool) -> str | None:
    """``path`` without its disc or part number, or None when it is not one part of a movie or episode."""
    stem = posixpath.splitext(path)[0]
    name_at = stem.rfind("/") + 1
    for pattern in (_DISC, _PART):
        m = pattern.search(stem, name_at)
        if m is None:
            continue
        before = stem[name_at : m.start()]
        if _EPISODE.search(before) or (movies and (pattern is _DISC or _YEAR.search(before))):
            return stem[: m.start()] + "\0" + stem[m.end() :]
    return None


def _tail(path: str, parts: int) -> str:
    return "/".join(path.rsplit("/", parts)[-parts:])


def unaccounted_files(t: TorrentInfo, sources: Iterable[Source], *, movies: bool) -> int:
    """Number of video files of ``t`` that match none of its imports. 0 without a usable file list: nothing can be
    told, and the data of such a torrent is not deleted (4.4)."""
    videos = _videos(t, movies)
    if not videos:
        return 0
    sources = list(sources)
    dropped = {fold_name(s.dropped_path) for s in sources if s.dropped_path}
    names = {_tail(p, 1) for p in dropped}
    in_folder = {_tail(p, 2) for p in dropped}
    times = Counter(_tail(v, 1) for v in videos)
    # the same file name in several folders: the folder has to match as well
    left = [v for v in videos if not (_tail(v, 1) in names if times[_tail(v, 1)] == 1 else _tail(v, 2) in in_folder)]
    if not left:
        return 0
    imported = {_without_part(v, movies) for v in videos if v not in set(left)} - {None}
    left = [v for v in left if _without_part(v, movies) not in imported]
    return max(0, len(left) - _without_a_file(t, sources, names))


def _without_a_file(t: TorrentInfo, sources: Sequence[Source], names: set[str]) -> int:
    """Imports that came from this torrent but name none of its files: the history has no source path, or the file was
    renamed in the client afterwards. Each stands for one file; two arrs may have imported the same ones."""
    own = {fold_name(posixpath.basename(normalize_path(f) or "")) for f in t.files or ()}
    renamed = len(names - own)
    per: dict[int, set[object]] = {}
    for s in sources:
        if not s.dropped_path:
            per.setdefault(s.instance_id, set()).add(s.identity)
    return renamed + max((len(x) for x in per.values()), default=0)


__all__ = ["Source", "unaccounted_files"]
