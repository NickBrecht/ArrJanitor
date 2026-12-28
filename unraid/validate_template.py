"""Check an Unraid Community Applications template and ca_profile.xml (stdlib only).

    python3 unraid/validate_template.py unraid/arrjanitor.xml ca_profile.xml
    python3 unraid/validate_template.py --urls unraid/arrjanitor.xml ca_profile.xml   # also GET every URL

Encodes the CA rules from the submission docs at https://ca.unraid.net/submit/help (Repository XML format, Repository
information XML, XML field reference; checked 2026-12-28) plus the conventions in docs/user/unraid.md:
well-formed XML, Container version 2, required elements, container-name rule, category names from CA's list,
Config entries with all nine attributes and the value in Default, WebUI port placeholder bound to a Port config,
https images on CA's approved hosts, no privileged mode, ExtraParams/PostArgs without blocked options or shell
operators, one <Requires>. A file whose root is <CommunityApplications> is checked as ca_profile.xml: non-empty
<Profile>, known tags, approved image hosts, https links, and (repository policy) no e-mail address or donation link.
--urls fetches every link anonymously and fails on anything but HTTP 200 (needs network; not run in CI because a
branch's new files only resolve on master after the merge).
Exit code 0 = OK, 1 = problems (printed).
"""

from __future__ import annotations

import re
import sys
import urllib.error
import urllib.request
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
    # Further tags from the CA XML field reference (ca.unraid.net/submit/help/xml-field-reference).
    "DefaultTagDescription",
    "Deprecated",
    "DeprecatedMaxVer",
    "Discord",
    "Facebook",
    "Icon-azure",
    "Icon-black",
    "Icon-gray",
    "Icon-white",
    "MaxVer",
    "MinVer",
    "Photo",
    "Reddit",
    "TailscaleStateDir",
    "Twitter",
}
# v1-era, CA-managed, or deprecated (Donate* moved to CA maintainer profiles in 2021). <Beta> is current: the CA
# field reference uses it to mark a template as a beta/pre-release channel (checked against the Repository tag below).
DEPRECATED = {"Date", "Base", "Description", "DonateText", "DonateLink", "DonateImg"}
# Exactly the values CA allows (Repository XML format, "Categories"); main categories keep their trailing colon.
CATEGORIES = {
    "AI:",
    "Backup:",
    "Cloud:",
    "Crypto:",
    "Downloaders:",
    "Drivers:",
    "GameServers:",
    "HomeAutomation:",
    "MediaApp:",
    "MediaApp:Books",
    "MediaApp:Music",
    "MediaApp:Photos",
    "MediaApp:Video",
    "MediaApp:Other",
    "MediaServer:",
    "MediaServer:Books",
    "MediaServer:Music",
    "MediaServer:Photos",
    "MediaServer:Video",
    "MediaServer:Other",
    "Network:",
    "Network:DNS",
    "Network:FTP",
    "Network:Management",
    "Network:Messenger",
    "Network:Proxy",
    "Network:Voip",
    "Network:VPN",
    "Network:Privacy",
    "Network:Web",
    "Network:Other",
    "Plugins:",
    "Productivity:",
    "Security:",
    "Tools:",
    "Tools:System",
    "Tools:Utilities",
    "Other:",
}
# Image hosts CA accepts for <Icon>, <Screenshot> and <Photo> (Repository XML format, "Image hosting").
IMAGE_HOSTS = ("raw.githubusercontent.com", "github.com", ".github.io", "gitlab.com", ".gitlab.io", "cdn.jsdelivr.net")
IMAGE_TAGS = ("Icon", "Icon-azure", "Icon-black", "Icon-gray", "Icon-white", "Screenshot", "Photo")
PROFILE_TAGS = {
    "Profile",
    "Forum",
    "WebPage",
    "Icon",
    "DonateLink",
    "DonateText",
    "Discord",
    "Facebook",
    "Photo",
    "Reddit",
    "Twitter",
    "Video",
}
# Docker options CA rewrites or rejects, and shell operators that get an app blocked (field reference, PostArgs).
BAD_EXTRA = re.compile(r"--cpuset-cpus|--restart|--privileged|--cap-add[= ]+(ALL|SYS_ADMIN)|--pid[= ]+host")
SHELL_OPS = re.compile(r"[;|<>`]|&&|\$\(")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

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
    if root.tag == "CommunityApplications":
        return check_profile(root)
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

    if text("Name") and not NAME_RE.fullmatch(text("Name")):
        errs.append("Name must be a valid container name (letters, digits, . _ -; starts with a letter or digit)")
    errs += image_host_errors(root)
    if len(root.findall("Requires")) > 1:
        errs.append("only one <Requires> (CA removes apps with more)")
    extra = text("ExtraParams")
    if BAD_EXTRA.search(extra):
        errs.append(f"ExtraParams {extra!r}: option CA rewrites or rejects (--cpuset-cpus, --restart, ...)")
    for tag in ("ExtraParams", "PostArgs"):
        if SHELL_OPS.search(text(tag)):
            errs.append(f"{tag}: shell operators or command substitution get the app blocked")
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


def image_host_errors(root: ET.Element) -> list[str]:
    errs = []
    for tag in IMAGE_TAGS:
        for el in root.findall(tag):
            url = (el.text or "").strip()
            host = re.sub(r"^https://([^/]+)/.*$", r"\1", url) if url.startswith("https://") else ""
            if not host or not any(host == h or (h.startswith(".") and host.endswith(h)) for h in IMAGE_HOSTS):
                errs.append(f"<{tag}> {url!r} must be https on an approved CA image host {IMAGE_HOSTS}")
    return errs


def check_profile(root: ET.Element) -> list[str]:
    """ca_profile.xml: Repository information XML rules, plus repository policy (no e-mail, no donation links)."""
    errs = []
    for child in root:
        if child.tag not in PROFILE_TAGS:
            errs.append(f"unknown ca_profile.xml element <{child.tag}>")
    prof = root.find("Profile")
    if prof is None or not (prof.text or "").strip():
        errs.append("missing or empty <Profile> (CA blocks the submission)")
    errs += image_host_errors(root)
    for el in root:
        val = (el.text or "").strip()
        if el.tag not in {"Profile", "DonateText"} and val and not val.startswith("https://"):
            errs.append(f"<{el.tag}> must be an https link")
        if EMAIL_RE.search(val):
            errs.append(f"<{el.tag}> contains an e-mail address (repository policy: none)")
    for tag in ("DonateLink", "DonateText"):
        if root.find(tag) is not None:
            errs.append(f"<{tag}>: no donation links (repository policy)")
    return errs


def urls_in(path: Path) -> list[str]:
    """Every http(s) link in element text and attributes, without Unraid placeholders like [IP]."""
    root = ET.parse(path).getroot()  # noqa: S314
    found: list[str] = []
    for el in root.iter():
        for val in [el.text or "", *el.attrib.values()]:
            for u in re.findall(r"https?://[^\s<>\"')]+", val):
                u = u.rstrip(".,")
                if "[" not in u and u not in found:
                    found.append(u)
    return found


def url_errors(path: Path) -> list[str]:
    errs = []
    for url in urls_in(path):
        req = urllib.request.Request(url, headers={"User-Agent": "template-link-check"})  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https links from our files
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
        except OSError as e:
            status = f"error {e}"
        print(f"{path}: {status} {url}")
        if status != 200:
            errs.append(f"link {url} -> {status}")
    return errs


def main(argv: list[str]) -> int:
    check_urls = "--urls" in argv
    paths = [Path(p) for p in argv if p != "--urls"] or [Path(__file__).with_name("arrjanitor.xml")]
    bad = 0
    for p in paths:
        errs = check(p)
        if check_urls and not any(e.startswith("not well-formed") for e in errs):
            errs += url_errors(p)
        for e in errs:
            print(f"{p}: {e}")
        bad += bool(errs)
        if not errs:
            print(f"{p}: OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
