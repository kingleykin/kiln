#!/usr/bin/env python3
"""Kiln: build and check the SideStore source for personal iOS apps.

Only the standard library is used, so the script runs the same on a laptop,
an ubuntu runner and a macos runner.

Commands:
  inspect      Read bundle id, versions, size, sha256 and permissions from an IPA.
  check-notes  Check release notes against the shared store standard.
  add-version  Put a new version of an app at the top of apps/<id>.json.
  generate     Write public/source.json from source.config.json and apps/*.json.
  validate     Check public/source.json and that it matches a fresh generate.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import plistlib
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APPS_DIR = ROOT / "apps"
CONFIG_PATH = ROOT / "source.config.json"
SOURCE_PATH = ROOT / "public" / "source.json"

CATEGORIES = {
    "developer", "entertainment", "games", "lifestyle",
    "other", "photo-video", "social", "utilities",
}
# Entitlements AltStore asks sources to leave out: the signer sets them itself.
IGNORED_ENTITLEMENTS = {
    "application-identifier",
    "com.apple.developer.team-identifier",
    "get-task-allow",
    "keychain-access-groups",
}
APP_PLIST_RE = re.compile(r"^Payload/[^/]+\.app/Info\.plist$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2}))?$")
HEX_RE = re.compile(r"^#?[0-9A-Fa-f]{6}$")

# Release notes standard: one plain text that every store shows the same way.
# 500 is Google Play's limit per language, the tightest of the stores (the App
# Store allows 4000). SideStore renders Markdown and shows 3 lines before
# "More", the other stores show plain text, so only "- " bullets are allowed.
NOTES_MAX_CHARS = 500
NOTES_MAX_LINES = 6
NOTES_MAX_LINE_CHARS = 100
NOTES_LABELS = {  # in the order they must appear
    "vi": ("Mới", "Cải thiện", "Sửa lỗi", "Lưu ý"),
    "en": ("New", "Improved", "Fixed", "Note"),
}
NOTES_LINE_RE = re.compile(r"^- ([^:]+): (\S.*)$")
# App Review Guideline 2.3.10 refuses names of other platforms and stores.
NOTES_PLATFORM_RE = re.compile(
    r"\b(SideStore|AltStore|Kiln|App ?Store|TestFlight|Google Play|Play Store|CH ?Play"
    r"|Android|iOS|iPhone|iPad)\b", re.IGNORECASE)
NOTES_MARKUP_RE = re.compile(r"[*_`]|\]\(|</?[A-Za-z][^>]*>")
NOTES_REFERENCE_RE = re.compile(r"https?://|#\d+")


class KilnError(Exception):
    """A problem the person running Kiln has to fix."""


# ---------------------------------------------------------------- helpers

def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise KilnError(f"Missing file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise KilnError(f"{path} is not valid JSON: {exc}") from exc


def dump_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_json(data), encoding="utf-8")


def absolute_url(base_url: str, value: str) -> str:
    if value.startswith(("https://", "http://")):
        return value
    return base_url.rstrip("/") + "/" + value.lstrip("/")


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(value: str) -> dt.datetime:
    """Read a version date. A bare date counts as midnight UTC, like SideStore does.

    SideStore shows a countdown instead of the Get button while a version's
    date is in the future, so a bare local date ("today" in Vietnam, UTC+7)
    can hide a new release for up to 7 hours. Kiln therefore writes full UTC
    timestamps.
    """
    if not DATE_RE.match(value or ""):
        raise ValueError(value)
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------- inspect

def _entitlements_from_binary(ipa: zipfile.ZipFile, app_dir: str, executable: str) -> list[str]:
    """Entitlements signed into the main binary, if any (macOS codesign only)."""
    member = f"{app_dir}{executable}"
    if member not in ipa.namelist():
        return []
    with tempfile.TemporaryDirectory() as tmp:
        binary = Path(tmp) / executable
        binary.write_bytes(ipa.read(member))
        try:
            result = subprocess.run(
                ["codesign", "-d", "--entitlements", ":-", str(binary)],
                capture_output=True, check=False, timeout=60,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return []
    if result.returncode != 0 or not result.stdout.strip():
        return []
    try:
        data = plistlib.loads(result.stdout)
    except Exception:  # noqa: BLE001 - unsigned or odd output means "none"
        return []
    return sorted(key for key in data if key not in IGNORED_ENTITLEMENTS)


def inspect_ipa(path: Path) -> dict:
    if not path.is_file():
        raise KilnError(f"IPA not found: {path}")
    try:
        ipa = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise KilnError(f"{path} is not a zip archive, so it is not an IPA") from exc
    with ipa:
        plists = [name for name in ipa.namelist() if APP_PLIST_RE.match(name)]
        if len(plists) != 1:
            raise KilnError(
                f"{path} must contain exactly one Payload/<App>.app/Info.plist, found {len(plists)}"
            )
        app_dir = plists[0][: -len("Info.plist")]
        info = plistlib.loads(ipa.read(plists[0]))
        extensions = sorted({
            name.split("/")[3] for name in ipa.namelist()
            if name.startswith(f"{app_dir}PlugIns/") and name.count("/") >= 4
        })
        entitlements = _entitlements_from_binary(ipa, app_dir, info.get("CFBundleExecutable", ""))

    for key in ("CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleVersion"):
        if not info.get(key):
            raise KilnError(f"Info.plist in {path} has no {key}")

    privacy = {
        key: str(value) for key, value in sorted(info.items())
        if key.startswith("NS") and key.endswith("UsageDescription")
    }
    return {
        "bundleIdentifier": info["CFBundleIdentifier"],
        "name": info.get("CFBundleDisplayName") or info.get("CFBundleName", ""),
        "version": str(info["CFBundleShortVersionString"]),
        "buildVersion": str(info["CFBundleVersion"]),
        "minOSVersion": str(info.get("MinimumOSVersion", "")),
        "size": path.stat().st_size,
        "sha256": sha256_of(path),
        "privacy": privacy,
        "entitlements": entitlements,
        "extensions": extensions,
        "backgroundModes": list(info.get("UIBackgroundModes", [])),
    }


# ---------------------------------------------------------------- check-notes

def check_notes(text: str) -> list[str]:
    """Problems that keep release notes from reading the same in every store."""
    notes = text.strip()
    if not notes:
        return ["release notes are empty"]
    problems = []
    if len(notes) > NOTES_MAX_CHARS:
        problems.append(f"{len(notes)} characters, the limit is {NOTES_MAX_CHARS}")
    lines = notes.splitlines()
    if len(lines) > NOTES_MAX_LINES:
        problems.append(f"{len(lines)} lines, the limit is {NOTES_MAX_LINES}")

    labels: list[str] = []
    for number, line in enumerate(lines, 1):
        match = NOTES_LINE_RE.match(line)
        if match:
            labels.append(match.group(1))
        else:
            problems.append(f"line {number}: must look like '- {NOTES_LABELS['vi'][0]}: ...'")
        if len(line) > NOTES_MAX_LINE_CHARS:
            problems.append(
                f"line {number}: {len(line)} characters, the limit is {NOTES_MAX_LINE_CHARS}")
        if NOTES_MARKUP_RE.search(line):
            problems.append(f"line {number}: no Markdown or HTML, some stores show it as typed")
        if NOTES_REFERENCE_RE.search(line):
            problems.append(f"line {number}: no links or issue numbers")
        platform = NOTES_PLATFORM_RE.search(line)
        if platform:
            problems.append(f"line {number}: no platform or store names ({platform.group(0)})")

    order = next((o for o in NOTES_LABELS.values() if labels and labels[0] in o), None)
    unknown = sorted(set(labels) - set(order or ()))
    if unknown:
        allowed = " or ".join(", ".join(o) for o in NOTES_LABELS.values())
        problems.append(f"unknown label {', '.join(unknown)}: use {allowed}, one language per file")
    elif order and labels != sorted(labels, key=order.index):
        problems.append(f"labels must be in this order: {', '.join(order)}")
    return problems


def require_notes(text: str) -> str:
    problems = check_notes(text)
    if problems:
        raise KilnError("Release notes do not follow the standard:\n  " + "\n  ".join(problems))
    return text.strip()


# ---------------------------------------------------------------- add-version

def app_path(app_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", app_id):
        raise KilnError(f"App id must be lowercase letters, digits and '-': {app_id!r}")
    return APPS_DIR / f"{app_id}.json"


def release_tag(app_id: str, version: str) -> str:
    return f"{app_id}-v{version}"


def add_version(app_id: str, ipa_path: Path, download_url: str, notes: str,
                date: str | None = None) -> dict:
    path = app_path(app_id)
    app = load_json(path)
    meta = inspect_ipa(ipa_path)

    if meta["bundleIdentifier"] != app["bundleIdentifier"]:
        raise KilnError(
            f"IPA bundle id {meta['bundleIdentifier']} does not match "
            f"{app['bundleIdentifier']} in {path.name}. The bundle id must never change."
        )
    if not SEMVER_RE.match(meta["version"]):
        raise KilnError(f"Version {meta['version']} is not Major.Minor.Patch")
    for old in app.get("versions", []):
        if old["version"] == meta["version"]:
            raise KilnError(
                f"{app_id} {meta['version']} is already published. Bump the version first."
            )
    if not download_url.startswith("https://"):
        raise KilnError("downloadURL must use https")
    notes = require_notes(notes)
    date = date or utc_now()
    try:
        when = parse_date(date)
    except ValueError as exc:
        raise KilnError(f"Date {date!r} must be YYYY-MM-DDTHH:MM:SSZ") from exc
    if when > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5):
        raise KilnError(
            f"Date {date} is in the future: SideStore would show a countdown instead of Get"
        )

    entry = {
        "version": meta["version"],
        "buildVersion": meta["buildVersion"],
        "date": date,
        "localizedDescription": notes,
        "downloadURL": download_url,
        "size": meta["size"],
        "sha256": meta["sha256"],
    }
    if meta["minOSVersion"]:
        entry["minOSVersion"] = meta["minOSVersion"]

    app["versions"] = [entry] + list(app.get("versions", []))
    # The newest IPA decides what the app asks for. AltStore refuses an install
    # when the source does not list every permission the IPA uses.
    app["appPermissions"] = {
        "entitlements": meta["entitlements"],
        "privacy": meta["privacy"],
    }
    write_json(path, app)
    return entry


# ---------------------------------------------------------------- generate

APP_KEYS = (
    "name", "bundleIdentifier", "developerName", "subtitle", "localizedDescription",
    "iconURL", "tintColor", "category", "screenshots", "appPermissions", "versions",
)


def load_apps() -> list[dict]:
    apps = []
    for path in sorted(APPS_DIR.glob("*.json")):
        app = load_json(path)
        app.setdefault("id", path.stem)
        if app["id"] != path.stem:
            raise KilnError(f"{path.name}: id {app['id']!r} must equal the file name")
        apps.append(app)
    apps.sort(key=lambda a: (a.get("order", 1000), a["name"].lower()))
    return apps


def build_source() -> dict:
    config = load_json(CONFIG_PATH)
    base = config["baseURL"]
    keep = int(config.get("keepVersions", 5))
    apps_out = []
    for app in load_apps():
        if not app.get("versions"):
            continue  # an app with nothing to install stays out of the source
        out = {key: app[key] for key in APP_KEYS if key in app}
        out["iconURL"] = absolute_url(base, app["iconURL"])
        if "screenshots" in out:
            out["screenshots"] = [absolute_url(base, s) for s in out["screenshots"]]
        out["versions"] = app["versions"][:keep]
        out.setdefault("appPermissions", {"entitlements": [], "privacy": {}})
        apps_out.append(out)

    source = {
        "name": config["name"],
        "identifier": config["identifier"],
        "subtitle": config.get("subtitle", ""),
        "description": config.get("description", ""),
        "iconURL": absolute_url(base, config["iconURL"]),
        "headerURL": absolute_url(base, config.get("headerURL", config["iconURL"])),
        "website": config.get("website", base),
        "tintColor": config.get("tintColor", ""),
        "sourceURL": absolute_url(base, "source.json"),
        "featuredApps": [a["bundleIdentifier"] for a in apps_out][:5],
        "apps": apps_out,
        "news": config.get("news", []),
    }
    return {k: v for k, v in source.items() if v != ""}


# ---------------------------------------------------------------- validate

def validate_source(source: dict) -> list[str]:
    problems: list[str] = []

    def need(cond: bool, message: str) -> None:
        if not cond:
            problems.append(message)

    for key in ("name", "identifier", "apps"):
        need(key in source, f"source: missing {key}")
    if source.get("tintColor"):
        need(bool(HEX_RE.match(source["tintColor"])), "source: tintColor must be a hex colour")

    seen: set[str] = set()
    for app in source.get("apps", []):
        label = app.get("bundleIdentifier", "<no bundle id>")
        for key in ("name", "bundleIdentifier", "developerName", "localizedDescription",
                    "iconURL", "versions", "appPermissions"):
            need(key in app, f"{label}: missing {key}")
        need(label not in seen, f"{label}: bundle id used twice")
        seen.add(label)
        need(app.get("category", "other") in CATEGORIES, f"{label}: unknown category")
        need(str(app.get("iconURL", "")).startswith("https://"), f"{label}: iconURL must be https")
        perms = app.get("appPermissions", {})
        need(isinstance(perms.get("entitlements"), list), f"{label}: entitlements must be a list")
        need(isinstance(perms.get("privacy"), dict), f"{label}: privacy must be an object")

        versions = app.get("versions", [])
        need(bool(versions), f"{label}: no versions")
        pairs = set()
        for index, ver in enumerate(versions):
            where = f"{label} versions[{index}]"
            for key in ("version", "buildVersion", "date", "downloadURL", "size"):
                need(key in ver, f"{where}: missing {key}")
            need(isinstance(ver.get("size"), int) and ver.get("size", 0) > 0,
                 f"{where}: size must be a positive number of bytes")
            need(bool(DATE_RE.match(str(ver.get("date", "")))),
                 f"{where}: date must be ISO 8601, for example 2026-12-11T17:21:10Z")
            need(str(ver.get("downloadURL", "")).startswith("https://"),
                 f"{where}: downloadURL must be https")
            pair = (ver.get("version"), ver.get("buildVersion"))
            need(pair not in pairs, f"{where}: version {pair} listed twice")
            pairs.add(pair)
        try:
            dates = [parse_date(str(v.get("date", ""))) for v in versions]
        except ValueError:
            dates = []
        need(dates == sorted(dates, reverse=True), f"{label}: versions must be newest first")
    return problems


# ---------------------------------------------------------------- CLI

def cmd_inspect(args: argparse.Namespace) -> int:
    print(dump_json(inspect_ipa(Path(args.ipa))), end="")
    return 0


def cmd_check_notes(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise KilnError(f"Release notes not found: {path}")
    notes = require_notes(path.read_text(encoding="utf-8"))
    print(f"{path}: {len(notes)}/{NOTES_MAX_CHARS} characters, OK")
    return 0


def cmd_add_version(args: argparse.Namespace) -> int:
    notes = args.notes or ""
    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8")
    entry = add_version(args.app, Path(args.ipa), args.download_url, notes, args.date)
    print(dump_json(entry), end="")
    return 0


def cmd_generate(_: argparse.Namespace) -> int:
    source = build_source()
    problems = validate_source(source)
    if problems:
        raise KilnError("Generated source is invalid:\n  " + "\n  ".join(problems))
    write_json(SOURCE_PATH, source)
    print(f"Wrote {SOURCE_PATH.relative_to(ROOT)} with {len(source['apps'])} app(s)")
    return 0


def cmd_validate(_: argparse.Namespace) -> int:
    current = load_json(SOURCE_PATH)
    problems = validate_source(current)
    if dump_json(current) != dump_json(build_source()):
        problems.append("public/source.json is out of date: run scripts/kiln.py generate")
    if problems:
        raise KilnError("public/source.json has problems:\n  " + "\n  ".join(problems))
    print("public/source.json is valid")
    return 0


def cmd_tag(args: argparse.Namespace) -> int:
    print(release_tag(args.app, args.version))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kiln", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("inspect", help="print what an IPA contains")
    p.add_argument("ipa")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("check-notes", help="check a release notes file")
    p.add_argument("file")
    p.set_defaults(func=cmd_check_notes)

    p = sub.add_parser("add-version", help="add a released IPA to apps/<id>.json")
    p.add_argument("--app", required=True)
    p.add_argument("--ipa", required=True)
    p.add_argument("--download-url", required=True)
    p.add_argument("--notes", default="")
    p.add_argument("--notes-file")
    p.add_argument("--date", help="UTC time YYYY-MM-DDTHH:MM:SSZ, default now")
    p.set_defaults(func=cmd_add_version)

    p = sub.add_parser("generate", help="write public/source.json")
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("validate", help="check public/source.json")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("tag", help="print the release tag for an app version")
    p.add_argument("--app", required=True)
    p.add_argument("--version", required=True)
    p.set_defaults(func=cmd_tag)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KilnError as exc:
        print(f"kiln: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
