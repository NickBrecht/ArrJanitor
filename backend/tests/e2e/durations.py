"""Writes durations.json, by which the CI shards are balanced, from the output of e2e runs.

  uv run pytest -q -m e2e --durations=0 -vv > run.log       (or one log per shard)
  uv run python tests/e2e/durations.py run*.log
Seconds per test function, setup and teardown included, averaged over its parameters. Worth repeating when the longest
shard takes much longer than the shortest; nothing breaks when it is old."""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

LINE = re.compile(r"^([\d.]+)s (?:call|setup|teardown)\s+tests/e2e/(test_\w+\.py::\w+)(\[.*\])?$")


def main(logs: list[str]) -> None:
    total: dict[str, float] = defaultdict(float)
    cases: dict[str, set[str]] = defaultdict(set)
    for log in logs:
        for line in Path(log).read_text(errors="replace").splitlines():
            if m := LINE.match(line):
                total[m[2]] += float(m[1])
                cases[m[2]].add(m[3] or "")
    out = {k: round(total[k] / len(cases[k]), 1) for k in sorted(total)}
    Path(__file__).with_name("durations.json").write_text(json.dumps(out, indent=0) + "\n")
    print(len(out), "tests,", round(sum(total.values()) / 60), "minutes in all")


if __name__ == "__main__":
    main(sys.argv[1:])
