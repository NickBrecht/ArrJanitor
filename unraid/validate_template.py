"""Check an Unraid Community Applications template (stdlib only).

    python3 unraid/validate_template.py unraid/arrjanitor.xml

Encodes the CA template conventions documented in docs/user/unraid.md ("How the template is checked"):
well-formed XML, Container version 2, required elements, category names, Config attribute values,
WebUI port placeholder bound to a Port config, https PNG icon, no privileged mode, sane defaults.
Exit code 0 = OK, 1 = problems (printed).
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - parsing our own repo file, not untrusted input
from pathlib import Path

REQUIRED = (
    "Name",
    "Repository",
    "Registry",
    "Network",
    "Support",
    "Project",
    "Overview",
    "Category",
    "WebUI",
    "TemplateURL",
    "Icon",
)
# Top-level element names CA/dockerMan understand (v2 schema). Anything else is flagged as a typo.
KNOWN = set(REQUIRED) | {
    "MyIP",
    "Shell",
    "Privileged",
    "ReadMe",
    "ExtraParams",
    "PostArgs",
    "CPUset",
    "DateInstalled",
    "DonateText",
    "DonateLink",
    "DonateImg",
    "Requires",
    "Config",
    "Maintainer",
    "Changes",
    "Screenshot",
    "Video",
    "Branch",
    "Beta",
    "Date",
    "Base",
    "Description",
    "GitHub",
    "ExtraSearchTerms",
    "License",
    "Licence",
}
# v1-era, CA-managed, or deprecated (Donate* moved to CA maintainer profiles in 2021). <Beta> is current: the CA
# field reference uses it to mark a template as a beta/pre-release channel (checked against the Repository tag below).
DEPRECATED = {"Date", "Base", "Description", "DonateText", "DonateLink", "DonateImg"}
CATEGORIES = {
    "Backup:",
    "Cloud:",
    "Crypto:",
    "Downloaders:",
    "Drivers:",
    "GameServers:",
    "HomeAutomation:",
    "Productivity:",
    "Security:",
    "Tools:",
    "Other:",
    "Plugins:",
    "AI:",
    "MediaApp:Video",
    "MediaApp:Music",
    "MediaApp:Books",
    "MediaApp:Photos",
    "MediaApp:Other",
    "MediaServer:Video",
    "MediaServer:Music",
    "MediaServer:Books",
    "MediaServer:Photos",
    "MediaServer:Other",
    "Network:Web",
    "Network:DNS",
    "Network:FTP",
    "Network:Proxy",
    "Network:Voip",
    "Network:Management",
    "Network:Messenger",
    "Network:VPN",
    "Network:Privacy",
    "Network:Other",
    "Tools:System",
    "Tools:Utilities",
    "Tools:Other",
}
TYPES = {"Port", "Path", "Variable", "Label", "Device"}
DISPLAYS = {"always", "always-hide", "advanced", "advanced-hide"}
PORT_MODES = {"tcp", "udp"}
PATH_MODES = {"rw", "ro", "rw,slave", "ro,slave", "rw,shared", "ro,shared"}
BOOLS = {"true", "false"}


def check(path: Path) -> list[str]:
    errs: list[str] = []
    try:
        root = ET.parse(path).getroot()  # noqa: S314
    except ET.ParseError as e:
        return [f"not well-formed XML: {e}"]
    if root.tag != "Container" or root.get("version") != "2":
        errs.append('root must be <Container version="2">')

    def text(tag: str) -> str:
        el = root.find(tag)
        return (el.text or "").strip() if el is not None else ""

    for child in root:
        if child.tag not in KNOWN:
            errs.append(f"unknown element <{child.tag}>")
        elif child.tag in DEPRECATED:
            errs.append(f"deprecated element <{child.tag}>")
    for tag in REQUIRED:
        if root.find(tag) is None or not text(tag):
            errs.append(f"missing or empty <{tag}>")
    for tag in {c.tag for c in root if c.tag not in {"Config", "Branch", "Screenshot"}}:
        if len(root.findall(tag)) > 1:
            errs.append(f"duplicate <{tag}>")

    repo = text("Repository")
    if repo != repo.lower():
        errs.append("Repository must be lowercase (registry requirement)")
    if text("Network") not in {"bridge", "host", "none"} and not text("Network").startswith("br"):
        errs.append("Network should be bridge/host/none or a custom network")
    if text("Privileged") not in {"", "false"}:
        errs.append("Privileged must be false")
    for cat in text("Category").split():
        if cat not in CATEGORIES:
            errs.append(f"unknown Category {cat!r}")
    icon = text("Icon")
    if not icon.startswith("https://") or not icon.lower().endswith((".png", ".jpg", ".jpeg")):
        errs.append("Icon must be an https URL to a PNG/JPG")
    for tag in ("Support", "Project", "TemplateURL", "Registry", "ReadMe"):
        if text(tag) and not text(tag).startswith("https://"):
            errs.append(f"{tag} must be https")
    for shot in root.findall("Screenshot"):
        u = (shot.text or "").strip()
        if not u.startswith("https://") or not u.lower().endswith((".png", ".jpg", ".jpeg")):
            errs.append(f"Screenshot {u!r} must be an https URL to a PNG/JPG")
    if text("Beta") not in {"", "true", "false"}:
        errs.append("Beta must be true or false")
    # A moving pre-release tag is a beta channel; a beta template must not track latest (and vice versa).
    tag = repo.rsplit(":", 1)[1] if ":" in repo.rsplit("/", 1)[-1] else "latest"
    if tag == "rc" and text("Beta") != "true":
        errs.append("Repository tag :rc needs <Beta>true</Beta>")
    if tag == "latest" and text("Beta") == "true":
        errs.append("Repository tag :latest (stable) must not be <Beta>true</Beta>")
    for empty in ("MyIP", "PostArgs", "CPUset", "DateInstalled", "Requires"):
        if root.find(empty) is not None and not text(empty):
            errs.append(f"empty <{empty}/>: dockerMan writes it itself, leave it out")
    overview = text("Overview")
    if overview and (len(overview) < 50 or re.search(r"<[a-z]+[ >/]", overview)):
        errs.append("Overview should be plain text of reasonable length")

    ports: set[str] = set()
    targets: set[tuple[str, str]] = set()
    for cfg in root.findall("Config"):
        name = cfg.get("Name") or "?"
        a = cfg.attrib
        for attr in ("Name", "Target", "Default", "Mode", "Description", "Type", "Display", "Required", "Mask"):
            if attr == "Mode" and a.get("Type") in {"Variable", "Label"}:
                continue
            if attr not in a:
                errs.append(f"Config {name!r}: missing attribute {attr}")
        t = a.get("Type")
        if t not in TYPES:
            errs.append(f"Config {name!r}: Type {t!r} not in {sorted(TYPES)}")
        if a.get("Display") not in DISPLAYS:
            errs.append(f"Config {name!r}: Display {a.get('Display')!r} invalid")
        for b in ("Required", "Mask"):
            if a.get(b) not in BOOLS:
                errs.append(f"Config {name!r}: {b} must be true/false")
        if t == "Port":
            if a.get("Mode") not in PORT_MODES or not (a.get("Target") or "").isdigit():
                errs.append(f"Config {name!r}: Port needs numeric Target and Mode tcp/udp")
            ports.add(a.get("Target", ""))
        if t == "Path" and (a.get("Mode") not in PATH_MODES or not (a.get("Target") or "").startswith("/")):
            errs.append(f"Config {name!r}: Path needs absolute Target and Mode rw/ro")
        key = (a.get("Target", ""), a.get("Mode", "") if t == "Port" else "")  # tcp+udp on one port is fine
        if key in targets:
            errs.append(f"Config {name!r}: duplicate Target {a.get('Target')}")
        targets.add(key)
        value = (cfg.text or "").strip()
        if value:
            errs.append(f"Config {name!r}: put the value in Default and leave the element empty (CA convention)")
        if a.get("Required") == "true" and not value and not a.get("Default"):
            errs.append(f"Config {name!r}: required but no value/default")
        if t == "Variable" and a.get("Mask") == "false" and re.search(r"(?i)key|pass|secret|token", a["Target"]):
            errs.append(f"Config {name!r}: looks like a secret, set Mask=true")

    m = re.fullmatch(r"https?://\[IP\]:\[PORT:(\d+)\](/.*)?", text("WebUI"))
    if not m:
        errs.append("WebUI must look like http://[IP]:[PORT:<port>]/")
    elif m.group(1) not in ports:
        errs.append(f"WebUI port {m.group(1)} has no matching Port Config Target")
    return errs


def main(argv: list[str]) -> int:
    paths = [Path(p) for p in argv] or [Path(__file__).with_name("arrjanitor.xml")]
    bad = 0
    for p in paths:
        errs = check(p)
        for e in errs:
            print(f"{p}: {e}")
        bad += bool(errs)
        if not errs:
            print(f"{p}: OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
