#!/usr/bin/env python3
"""Verify the listing gate for miyako.github.io.

Every ``Plugin`` and every ``Component`` that wraps a CLI is listed only when its
latest release is signed on both platforms:

* macOS  - Developer ID Application signature (hardened runtime) on the
           ``.bundle`` and every Mach-O inside it, plus a notarization
           receipt (stapled ticket or an ``accepted`` receipt in the assets).
* Windows - Authenticode signature with a valid digest and an RFC 3161
           timestamp on every PE file shipped for Windows (``.4DX``, ``.dll``,
           ``.exe``). Microsoft-signed third-party runtimes pass through.

Usage:
    python3 scripts/verify_signing.py                 # all listed repos
    python3 scripts/verify_signing.py --repo 4d-plugin-OTP
    python3 scripts/verify_signing.py --json report.json --jobs 4

Exit status is 1 when a listed repository fails the gate, so it can be used as
a CI check before a listing is merged.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS_TS = os.path.join(ROOT, "src", "data", "projects.ts")
EXEMPTIONS = os.path.join(ROOT, "signing-exemptions.json")
TEAM_ID = "Y69CWUC25B"
MACHO_MAGIC = (
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
)
PE_SUFFIXES = (".4dx", ".dll", ".exe")


# --------------------------------------------------------------------------- #
# listing
# --------------------------------------------------------------------------- #
def listed_repos() -> list[tuple[str, str, str]]:
    """(category, repo, display name) for every gated entry in projects.ts."""
    src = open(PROJECTS_TS, encoding="utf-8").read()
    entries: list[tuple[str, str, str]] = []
    for match in re.finditer(r"\{\s*name: '([^']+)',(.*?)\n  \},", src, re.S):
        name, body = match.group(1), match.group(2)
        repo = re.search(r"repo: github\('([^']+)'\)", body)
        category = re.search(r"category: '(Plugin|Component)'", body)
        if repo and category:
            entries.append((category.group(1), repo.group(1), name))
    return entries


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def run(*cmd: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def gh_json(*args: str) -> dict:
    proc = run("gh", "api", *args)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "gh api failed")
    return json.loads(proc.stdout)


def latest_release(repo: str) -> dict:
    return gh_json(f"repos/miyako/{repo}/releases/latest")


def download(url: str, dest: str) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "miyako.github.io-verify"})
    with urllib.request.urlopen(request, timeout=600) as response, open(dest, "wb") as out:
        shutil.copyfileobj(response, out)


def extract(archive: str, dest: str) -> None:
    os.makedirs(dest, exist_ok=True)
    proc = run("ditto", "-x", "-k", archive, dest)
    if proc.returncode != 0:
        raise RuntimeError(f"cannot extract {os.path.basename(archive)}: {proc.stderr.strip()}")


def is_pe(path: str) -> bool:
    """PE by extension or by MZ magic (cosmopolitan APE binaries ship bare)."""
    if path.lower().endswith(PE_SUFFIXES):
        return True
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"MZ"
    except OSError:
        return False


def is_macho(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(4) in MACHO_MAGIC
    except OSError:
        return False


def walk(root: str):
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            yield os.path.join(dirpath, name)


def walk_dirs(root: str):
    for dirpath, dirnames, _ in os.walk(root):
        for name in dirnames:
            yield os.path.join(dirpath, name)


APE_MAGIC = b"MZqFpD='"


def is_ape(path: str) -> bool:
    """A cosmopolitan APE polyglot (``MZqFpD`` header).

    These files are a Windows PE, a POSIX shell script and a Mach-O image at
    once, so neither Authenticode nor a Developer ID signature can be applied
    without destroying the format.
    """
    try:
        with open(path, "rb") as handle:
            return handle.read(len(APE_MAGIC)) == APE_MAGIC
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# reviewed exceptions
# --------------------------------------------------------------------------- #
# An exception is a *claim the gate re-checks*, never a blanket skip: the entry
# names the deficiency it asserts, and the claim is only honoured while the
# release still shows exactly that shape. The moment the release changes (a
# Windows PE appears, an APE disappears) the claim fails and the listing fails.
CLAIMS = {
    "no-windows-payload": "ships no Windows binary, so there is nothing to sign",
    "polyglot-ape": "the payload is a cosmopolitan APE polyglot, which cannot take either signature",
}
PLATFORMS = ("macos", "windows")


def load_exemptions() -> dict[str, dict]:
    """Read and validate ``signing-exemptions.json`` (fails closed)."""
    if not os.path.exists(EXEMPTIONS):
        return {}
    try:
        with open(EXEMPTIONS, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"signing-exemptions.json is not readable JSON: {exc}") from None
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise SystemExit("signing-exemptions.json must be {\"schema\": 1, \"exemptions\": {...}}")
    exemptions = data.get("exemptions")
    if not isinstance(exemptions, dict):
        raise SystemExit("signing-exemptions.json has no exemptions object")
    for repo, entry in exemptions.items():
        if not isinstance(entry, dict) or set(entry) - {"reason", *PLATFORMS}:
            raise SystemExit(f"exemption {repo}: only reason and {PLATFORMS} are allowed")
        if not isinstance(entry.get("reason"), str) or len(entry["reason"].strip()) < 10:
            raise SystemExit(f"exemption {repo}: a written reason is required")
        claimed = {platform: claim for platform, claim in entry.items() if platform in PLATFORMS}
        if not claimed:
            raise SystemExit(f"exemption {repo}: no platform claim")
        for platform, claim in claimed.items():
            if claim not in CLAIMS:
                raise SystemExit(f"exemption {repo}: unknown {platform} claim {claim!r}")
    return exemptions


# --------------------------------------------------------------------------- #
# verification
# --------------------------------------------------------------------------- #
def verify_macho(path: str, is_main: bool) -> tuple[str, str]:
    """Classify a Mach-O as ``ours``, ``vendor`` (a third-party runtime such as
    4D's own ``lib4d`` dylib), or ``bad`` with the reason."""
    check = run("codesign", "--verify", "--strict", "--verbose=2", path)
    if check.returncode != 0:
        last = (check.stderr.strip().splitlines() or [""])[-1]
        return "bad", f"codesign --verify failed: {last}"
    detail = run("codesign", "-dv", "--verbose=4", path)
    info = detail.stderr  # codesign writes -dv output to stderr
    authority = re.search(r"Authority=Developer ID Application: ([^\n]+)", info)
    if not authority:
        return "bad", "not signed with a Developer ID Application certificate"
    team = re.search(r"TeamIdentifier=(\S+)", info)
    team_id = team.group(1) if team else "none"
    if team_id != TEAM_ID:
        # A library shipped by 4D itself (Contents/Libraries/lib4d-*.dylib):
        # we do not re-sign it, but it must carry a valid signature.
        return "vendor", f"third-party Developer ID: {authority.group(1)}"
    if not is_main:
        # dylibs and helper libraries: a Developer ID signature is enough;
        # the hardened runtime is required only on the bundle executable.
        return "ours", "Developer ID"
    flags = re.search(r"flags=(\S+)", info)
    if not flags or "runtime" not in flags.group(1):
        return "bad", "hardened runtime flag missing on the bundle executable"
    return "ours", "Developer ID, hardened runtime"


def verify_notarization(bundles: list[str], assets: list[dict], dmg: str | None = None) -> tuple[bool, str]:
    for bundle in bundles:
        if run("xcrun", "stapler", "validate", "-q", bundle).returncode == 0:
            return True, "notarization ticket stapled to the bundle"
    if dmg and run("xcrun", "stapler", "validate", "-q", dmg).returncode == 0:
        return True, f"notarization ticket stapled to {os.path.basename(dmg)}"
    for asset in assets:
        name = asset["name"].lower()
        if "notariz" not in name or not name.endswith(".json"):
            continue
        try:
            payload = gh_json(f"repos/miyako/{asset['_repo']}/releases/assets/{asset['id']}")
            url = payload.get("browser_download_url") or payload.get("url")
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"Accept": "application/octet-stream",
                                                     "User-Agent": "miyako.github.io-verify"}),
                timeout=120,
            ) as response:
                text = response.read().decode("utf-8", "replace").lower()
        except Exception:  # noqa: BLE001 - evidence is advisory, signature is the gate
            continue
        if '"accepted"' in text.replace(" ", "") or "status: accepted" in text:
            return True, f"notarization receipt {asset['name']} accepted"
    return False, "no notarization evidence (no stapled ticket, no accepted receipt)"


def verify_pe(path: str) -> tuple[bool, str]:
    proc = run("osslsigncode", "verify", "-in", path)
    out = proc.stdout + proc.stderr
    current = re.search(r"Current message digest\s*:\s*([0-9A-Fa-f]+)", out)
    calculated = re.search(r"Calculated message digest\s*:\s*([0-9A-Fa-f]+)", out)
    signer = re.search(r"Subject:\s*(.+)", out)
    if not current or not calculated:
        return False, "no Authenticode signature"
    if current.group(1).lower() != calculated.group(1).lower():
        return False, "digest mismatch (file modified after signing)"
    if not signer:
        return False, "no signer in signature"
    subject = signer.group(1).strip()
    ours = "miyako" in subject.lower() or "\u30d5\u30a9\u30fc\u30c7\u30a3\u30fc" in subject
    if not ours:
        # Third-party runtime (Microsoft, Oracle, ...): we do not re-sign it,
        # but it must carry a valid signature over the bytes we ship.
        return True, f"third-party pass-through: {subject}"
    if "Timestamp time" not in out:
        return False, "signature has no RFC 3161 timestamp"
    return True, f"{subject} (timestamped)"


# --------------------------------------------------------------------------- #
# per-repository gate
# --------------------------------------------------------------------------- #
def check_repo(repo: str, workdir: str) -> dict:
    result: dict = {"repo": repo, "ok": False, "macos": [], "windows": [], "errors": []}
    try:
        release = latest_release(repo)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"no release: {exc}")
        return result

    assets = release.get("assets", [])
    for asset in assets:
        asset["_repo"] = repo
    result["tag"] = release.get("tag_name", "")

    def pick(predicate) -> list[dict]:
        return [a for a in assets if predicate(a["name"].lower())]

    def is_cli(name: str) -> bool:
        if any(token in name for token in ("windows", "macos", "darwin", "linux", "-cli")):
            return True
        return bool(re.search(r"(^|[-_.])win([-_.0-9]|$)", name))

    bundles = pick(lambda n: n.endswith(".zip") and not is_cli(n) and "source" not in n)
    if not bundles:
        bundles = pick(lambda n: n.endswith(".zip"))
    cli_archives = pick(lambda n: n.endswith(".zip") and is_cli(n) and "source" not in n)
    macos_cli = {a["name"] for a in cli_archives
                 if "macos" in a["name"].lower() or "darwin" in a["name"].lower()}
    dmgs = pick(lambda n: n.endswith(".dmg") and not is_cli(n))

    repo_dir = os.path.join(workdir, repo)
    os.makedirs(repo_dir, exist_ok=True)

    def fetch(asset: dict, tag: str) -> str:
        target = os.path.join(repo_dir, re.sub(r"[^A-Za-z0-9._-]", "_", asset["name"]))
        if not os.path.exists(target):
            download(f"https://github.com/miyako/{repo}/releases/download/{tag}/{asset['name']}", target)
        return target

    paths: dict[str, str] = {}

    def inspect(archive: str, label: str, want_bundle: bool, want_macos: bool) -> None:
        out = os.path.join(repo_dir, os.path.basename(archive) + ".d")
        if not os.path.isdir(out):
            extract(archive, out)
        found_bundles = [p for p in walk_dirs(out) if p.endswith(".bundle")]
        ours = 0
        for path in walk(out):
            rel = os.path.relpath(path, out)
            if is_macho(path):
                is_main = label.endswith(".zip") and "/Contents/MacOS/" in path.replace(out, "")
                verdict, why = verify_macho(path, is_main)
                ok = verdict != "bad"
                if verdict == "ours":
                    ours += 1
                result["macos"].append((f"{label}:{rel}", ok, why))
            elif is_pe(path):
                ok, why = verify_pe(path)
                result["windows"].append((f"{label}:{rel}", ok, why))
            paths[f"{label}:{rel}"] = path
        if (want_bundle or want_macos) and not ours:
            result["errors"].append(f"{label}: no Developer ID signed macOS binary found")
        if found_bundles:
            dmg = None
            for asset in dmgs:
                try:
                    dmg = fetch(asset, result["tag"])
                    break
                except Exception:  # noqa: BLE001 - the receipt check can still pass
                    continue
            ok, why = verify_notarization(found_bundles, assets, dmg)
            result["macos"].append((f"{label}: notarization", ok, why))

    for asset in bundles:
        try:
            inspect(fetch(asset, result["tag"]), asset["name"], want_bundle=True, want_macos=True)
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"{asset['name']}: {exc}")
    for asset in cli_archives:
        try:
            mac = asset["name"] in macos_cli or "macos" in asset["name"].lower() or "darwin" in asset["name"].lower()
            inspect(fetch(asset, result["tag"]), asset["name"], want_bundle=False, want_macos=mac)
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"{asset['name']}: {exc}")

    mac_ok = bool(result["macos"]) and all(ok for _, ok, _ in result["macos"])
    win_ok = bool(result["windows"]) and all(ok for _, ok, _ in result["windows"])
    if not result["windows"]:
        result["errors"].append("no Windows PE file in the release")
    for label, ok, why in result["windows"]:
        if not ok and "WindowsARM" in label:
            result["errors"].append(f"unsigned Windows ARM binary: {label}")

    def failing(platform: str) -> list[str]:
        return [label for label, ok, _ in result[platform] if not ok]

    def claim_holds(platform: str, claim: str) -> str:
        """Return "" while the documented shape still holds, else the objection."""
        if claim == "no-windows-payload":
            if result["windows"]:
                return "the release now ships a Windows binary"
            return ""
        if claim == "polyglot-ape":
            offending = failing(platform)
            if platform == "windows" and not offending:
                return "no unsigned Windows binary is left to exempt"
            for label in offending:
                path = paths.get(label)
                if not path or not is_ape(path):
                    return f"{label} is not a cosmopolitan APE polyglot"
            return ""
        return f"unknown claim {claim!r}"

    exemptions = load_exemptions().get(repo, {})
    for platform, ok in (("macos", mac_ok), ("windows", win_ok)):
        if ok or platform not in exemptions:
            continue
        claim = exemptions[platform]
        objection = claim_holds(platform, claim)
        if objection:
            result["errors"].append(
                f"{platform} exemption {claim!r} no longer holds: {objection}")
            continue
        if platform == "windows" and not result["windows"]:
            result["errors"] = [e for e in result["errors"] if e != "no Windows PE file in the release"]
            result["errors"] = [e for e in result["errors"] if not e.startswith("unsigned Windows ARM binary")]
        result.setdefault("exempt", {})[platform] = {
            "claim": claim, "reason": exemptions.get("reason", ""), "detail": CLAIMS[claim]}
        if platform == "macos":
            mac_ok = True
        else:
            win_ok = True
    result["ok"] = mac_ok and win_ok and not result["errors"]
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", action="append", help="limit to one or more repository names")
    parser.add_argument("--jobs", type=int, default=4, help="parallel downloads (default 4)")
    parser.add_argument("--json", help="write the full report to this path")
    parser.add_argument("--keep", action="store_true", help="keep the downloaded releases")
    args = parser.parse_args()

    entries = listed_repos()
    if args.repo:
        wanted = set(args.repo)
        entries = [entry for entry in entries if entry[1] in wanted]

    workdir = tempfile.mkdtemp(prefix="listing-gate-")
    results: list[dict] = []
    try:
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            futures = {pool.submit(check_repo, repo, workdir): (cat, repo, name)
                       for cat, repo, name in entries}
            for future in futures:
                cat, repo, name = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001
                    result = {"repo": repo, "ok": False, "macos": [], "windows": [], "errors": [str(exc)]}
                result.update(category=cat, name=name)
                results.append(result)
                status = "PASS" if result["ok"] else "FAIL"
                if result["ok"] and result.get("exempt"):
                    status += " (reviewed exception)"
                print(f"{status}  {repo}", flush=True)
    finally:
        if not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)

    failures = [r for r in results if not r["ok"]]
    print()
    for result in failures:
        print(f"FAIL {result['repo']} ({result.get('tag', '')})")
        for label, ok, why in result["macos"] + result["windows"]:
            if not ok:
                print(f"  macOS/Windows: {label}: {why}")
        for error in result["errors"]:
            print(f"  {error}")
    exempted = [r for r in results if r.get("exempt")]
    if exempted:
        print("Reviewed exceptions")
        for result in exempted:
            for platform, entry in sorted(result["exempt"].items()):
                print(f"  {result['repo']} ({platform}): {entry['claim']} — {entry['reason']}")
    print()
    print(f"{len(results) - len(failures)}/{len(results)} listed repositories signed on both platforms")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
