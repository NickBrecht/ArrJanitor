"""Self-hosted, script-free API reference at /api/v1/docs (security N2: no third-party CDN, strict CSP).

Rendered from the app's own OpenAPI schema; the machine-readable spec stays at /api/v1/openapi.json.
"""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

router = APIRouter(include_in_schema=False)

_METHODS = ("get", "post", "put", "patch", "delete")
_CSS = """body{font:14px/1.45 system-ui,sans-serif;margin:2rem auto;max-width:72rem;padding:0 1rem;color:#1d232a}
h2{margin-top:2rem;border-bottom:1px solid #d0d7de}table{border-collapse:collapse;width:100%}
td{padding:.3rem .5rem;border-bottom:1px solid #eaeef2;vertical-align:top}code{font-size:13px}
.m{font-weight:600;text-transform:uppercase;width:5rem}.get{color:#0a6b2d}.post{color:#0550ae}
.patch,.put{color:#8a4600}.delete{color:#a40e26}.d{color:#57606a}
"""


def _render(schema: dict) -> str:
    groups: dict[str, list[str]] = {}
    for path, ops in schema.get("paths", {}).items():
        for method in _METHODS:
            op = ops.get(method)
            if not op:
                continue
            tag = (op.get("tags") or ["other"])[0]
            summary = op.get("summary") or ""
            desc = (op.get("description") or "").strip().splitlines()
            groups.setdefault(tag, []).append(
                f'<tr><td class="m {method}">{method}</td><td><code>{escape(path)}</code></td>'
                f"<td>{escape(summary)}" + (f'<div class="d">{escape(desc[0])}</div>' if desc else "") + "</td></tr>"
            )
    info = schema.get("info", {})
    sections = "".join(f"<h2>{escape(tag)}</h2><table>{''.join(rows)}</table>" for tag, rows in sorted(groups.items()))
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{escape(info.get('title', 'API'))} API</title>"
        '<link rel="stylesheet" href="docs/style.css"></head><body>'
        f"<h1>{escape(info.get('title', 'API'))} API {escape(info.get('version', ''))}</h1>"
        '<p>Machine-readable schema: <a href="openapi.json">openapi.json</a> (import it into any OpenAPI viewer). '
        "Authenticate with the <code>X-Api-Key</code> header or a session cookie plus <code>X-CSRF-Token</code>.</p>"
        f"{sections}</body></html>"
    )


@router.get("/docs", response_class=HTMLResponse)
def docs_page(request: Request) -> HTMLResponse:
    app = request.app
    html = getattr(app.state, "docs_html", None)
    if html is None:
        html = app.state.docs_html = _render(app.openapi())
    return HTMLResponse(html)


@router.get("/docs/style.css")
def docs_css() -> Response:
    return Response(_CSS, media_type="text/css")
