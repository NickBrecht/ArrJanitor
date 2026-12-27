"""Write the OpenAPI document to docs/api/openapi.json (or the path given). Run after any API change.

uv run python scripts/export_openapi.py [--check]
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig

TARGET = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.json"


def main() -> int:
    check = "--check" in sys.argv
    with tempfile.TemporaryDirectory() as tmp:
        doc = create_app(EnvConfig(config_dir=Path(tmp))).openapi()
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if check:
        if not TARGET.exists() or TARGET.read_text() != text:
            print(f"{TARGET} is out of date; run scripts/export_openapi.py", file=sys.stderr)
            return 1
        print("openapi.json up to date")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(text)
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
