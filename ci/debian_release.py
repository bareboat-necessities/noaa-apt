#!/usr/bin/env python3
"""Stage validated Debian assets and publish them through a GitHub draft."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


SUITES = {"bookworm": "deb12u1", "trixie": "deb13u1"}
ARCHES = ("amd64", "arm64", "armhf")
PACKAGE_ARCHES = {"noaa-apt": set(ARCHES), "noaa-apt-src": {"all"}}
MANIFEST = "debian-packages.json"
CHECKSUMS = "SHA256SUMS"
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,179}\Z")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9.+-]+\Z")
TAG = re.compile(r"v[0-9]+(?:\.[0-9]+)+-[0-9]+\Z")
REPOSITORY = re.compile(r"[a-z0-9-]+/[a-z0-9_.-]+\Z")


class AssetMismatch(ValueError):
    """The server returned an asset with different bytes."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*command, cwd=None):
    process = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=180)
    if process.returncode != 0:
        raise ValueError(f"{command[0]} failed: {process.stderr.strip()}")
    return process.stdout.strip()


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def safe_asset(path):
    require(path.is_file() and not path.is_symlink() and NAME.fullmatch(path.name)
            and ".." not in path.name and path.stat().st_size > 0, f"Missing or invalid asset {path}")


def context():
    marker = json.loads(Path("embarcos-pkg.json").read_text())
    require(set(marker) == {"schema_version", "url", "release_tag", "name", "description"}
            and type(marker["schema_version"]) is int and marker["schema_version"] == 1,
            "Invalid upstream marker")
    repository = os.environ["GITHUB_REPOSITORY"].lower()
    require(REPOSITORY.fullmatch(repository), "Invalid GitHub repository")
    url = f"https://github.com/{repository}"
    tag = marker["release_tag"]
    require(marker["url"] == url and isinstance(tag, str) and TAG.fullmatch(tag),
            "Marker URL or tag does not match this repository")
    require(run("dpkg-parsechangelog", "-S", "Version") == tag[1:],
            "The Debian changelog version must match the release tag")
    commit = run("git", "rev-parse", "HEAD")
    require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit), "Invalid Git source commit")
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/"):
        require(ref == f"refs/tags/{tag}" and run("git", "rev-parse", f"{ref}^{{commit}}") == commit,
                "The tag must resolve to the marked source checkout")
    second = int(run("git", "show", "-s", "--format=%ct", "HEAD"))
    minute = datetime.fromtimestamp(second, timezone.utc).strftime("%Y%m%d%H%M")
    return {"schema": 1, "repository": url, "tag": tag, "source_commit": commit}, minute


def binary(path, suite, version):
    package, actual_version, arch = run(
        "dpkg-deb", "-W", "--showformat=${Package}\n${Version}\n${Architecture}", str(path),
    ).splitlines()
    require(PACKAGE.fullmatch(package) and arch in (*ARCHES, "all"), f"Invalid binary control fields: {path}")
    require(actual_version == version, f"Unexpected Debian version: {path}")
    require(path.name == f"{package}_{version}_{arch}.deb", f"Noncanonical Debian asset name: {path}")
    return {"asset": path.name, "suite": suite, "package": package, "version": version,
            "architecture": arch, "size": path.stat().st_size, "sha256": digest(path)}


def verify_matrix(rows, directory, versions):
    actual = defaultdict(set)
    for row in rows:
        suite, package = row["suite"], row["package"]
        coverage = actual[suite, package]
        arch = row["architecture"]
        require(row["version"] == versions[suite], f"Wrong version for {row['asset']}")
        require(arch not in coverage, f"Duplicate Debian package: {row['asset']}")
        coverage.add(arch)
    require(set(actual) == {(suite, package) for suite in SUITES for package in PACKAGE_ARCHES},
            "Packages must match the expected list in both Debian suites")
    for (suite, package), coverage in actual.items():
        require(coverage == PACKAGE_ARCHES[package], f"Incomplete package matrix: {suite}/{package}")
    for version in versions.values():
        for suffix in (".dsc", ".debian.tar.xz"):
            safe_asset(directory / f"noaa-apt_{version}{suffix}")
        upstream_version = version.rsplit("-", 1)[0]
        safe_asset(directory / f"noaa-apt_{upstream_version}.orig.tar.gz")


def suite_versions(tag, minute):
    return {suite: f"{tag[1:]}+{revision}+{minute}" for suite, revision in SUITES.items()}


def checksum_contents(directory):
    return "".join(f"{digest(path)}  {path.name}\n" for path in sorted(directory.iterdir())
                   if path.name != CHECKSUMS)


def stage(artifacts, directory):
    manifest, minute = context()
    versions = suite_versions(manifest["tag"], minute)
    targets = {f"packages-{suite}-{arch}": (suite, arch) for suite in SUITES for arch in ARCHES}
    require(targets.keys() == {path.name for path in artifacts.iterdir()}, "Incomplete Debian target artifacts")
    directory.mkdir(parents=True)
    rows = []
    for target in sorted(targets):
        suite, arch = targets[target]
        for path in sorted((artifacts / target).iterdir()):
            safe_asset(path)
            require(path.name not in {MANIFEST, CHECKSUMS}, f"Reserved asset name: {path.name}")
            if path.suffix == ".deb":
                row = binary(path, suite, versions[suite])
                require(row["architecture"] == arch or (row["architecture"] == "all" and arch == "amd64"),
                        f"Wrong architecture for {target}: {path}")
                if not row["package"].endswith("-dbgsym"):
                    rows.append(row)
            destination = directory / path.name
            if destination.exists():
                require(path.suffix != ".deb" and digest(destination) == digest(path),
                        f"Conflicting asset: {path.name}")
            else:
                shutil.copyfile(path, destination)
    verify_matrix(rows, directory, versions)
    manifest["packages"] = sorted(rows, key=lambda row: (row["suite"], row["package"], row["architecture"]))
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (directory / CHECKSUMS).write_text(checksum_contents(directory))


def release(repo, tag):
    response = run("gh", "api", "--paginate", f"repos/{repo}/releases?per_page=100", "--jq",
                   f".[] | select(.tag_name == {json.dumps(tag)})")
    if not response:
        return None
    rows = [json.loads(line) for line in response.splitlines()]
    require(len(rows) == 1, f"Expected one release for {tag}")
    return rows[0]


def assets(repo, release_id):
    response = run("gh", "api", "--paginate", f"repos/{repo}/releases/{release_id}/assets?per_page=100",
                   "--jq", ".[]")
    values = [json.loads(line) for line in response.splitlines()]
    result = {asset["name"]: asset for asset in values}
    require(len(result) == len(values), "Duplicate remote asset names")
    return result


def verify_asset(repo, asset, path, expected_digest):
    require(asset["state"] == "uploaded", f"Remote asset has an unexpected state: {path.name}")
    if asset["size"] != path.stat().st_size:
        raise AssetMismatch(f"Remote asset has an unexpected size: {path.name}")
    actual = asset.get("digest")
    if actual is None:
        with tempfile.TemporaryDirectory() as temporary:
            downloaded = Path(temporary) / path.name
            with downloaded.open("wb") as destination:
                subprocess.run(("gh", "api", "-H", "Accept: application/octet-stream",
                                f"repos/{repo}/releases/assets/{asset['id']}"), stdout=destination,
                               check=True, timeout=180)
            actual = f"sha256:{digest(downloaded)}"
    if actual != f"sha256:{expected_digest}":
        raise AssetMismatch(f"Remote asset checksum mismatch: {path.name}")


def publish(directory, notes=None):
    identity, minute = context()
    manifest = json.loads((directory / MANIFEST).read_text())
    rows = manifest.pop("packages")
    require(rows, "Release manifest contains no Debian packages")
    require(manifest == identity, "Manifest does not describe the tagged checkout")
    tag = identity["tag"]
    versions = suite_versions(tag, minute)
    require(os.environ.get("GITHUB_REF") == f"refs/tags/{tag}", "Publishing requires the marked release tag")
    repo = identity["repository"].removeprefix("https://github.com/")
    remote_commit = run("gh", "api", f"repos/{repo}/commits/{tag}", "--jq", ".sha")
    require(remote_commit == identity["source_commit"], "Remote tag differs from the staged source")
    for path in directory.iterdir():
        safe_asset(path)
    for row in rows:
        require(NAME.fullmatch(row["asset"]) and ".." not in row["asset"], "Unsafe manifest asset name")
        require(row == binary(directory / row["asset"], row["suite"], versions[row["suite"]]),
                f"Staged asset differs from the manifest: {row['asset']}")
    verify_matrix(rows, directory, versions)
    require((directory / CHECKSUMS).read_text() == checksum_contents(directory), "Staged checksum file differs")
    paths = sorted(directory.iterdir(), key=lambda path: (path.name in {MANIFEST, CHECKSUMS}, path.name))
    expected = {path.name: digest(path) for path in paths}
    marker = f"<!-- debian-release-source: {identity['source_commit']} -->"
    entry = release(repo, tag)
    if entry is None:
        release_notes = notes.read_text() if notes else "Debian Bookworm and Trixie packages for amd64, arm64 and armhf."
        # The release list can temporarily omit a draft just created by GitHub.
        entry = json.loads(run(
            "gh", "api", "--method", "POST", f"repos/{repo}/releases",
            "--raw-field", f"tag_name={tag}", "--raw-field", f"target_commitish={remote_commit}",
            "--raw-field", f"name={tag}", "--raw-field", f"body={release_notes.rstrip()}\n\n{marker}\n",
            "--field", "draft=true", "--field", "prerelease=false",
        ))
        require(entry["draft"], f"GitHub did not create a draft for {tag}")
    require(entry["tag_name"] == tag and not entry["prerelease"], f"Invalid release for {tag}")
    owned_draft = entry["draft"] and marker in (entry.get("body") or "").splitlines()
    current = assets(repo, entry["id"])
    require(current.keys() <= expected.keys(), "Unexpected existing release assets")
    for path in paths:
        asset = current.get(path.name)
        if asset:
            starter = asset["state"] == "starter" and asset["size"] == 0
            if not starter:
                try:
                    verify_asset(repo, asset, path, expected[path.name])
                except AssetMismatch:
                    if not owned_draft:
                        raise
                else:
                    continue
            require(owned_draft, f"Refusing to replace an asset outside the build's draft: {path.name}")
            # Build information can differ across complete CI reruns of the same tag.
            run("gh", "api", "--method", "DELETE", f"repos/{repo}/releases/assets/{asset['id']}")
        require(entry["draft"], f"Published release is missing {path.name}")
        try:
            run("gh", "release", "upload", tag, str(path), "--repo", repo)
        except ValueError:
            # The server can accept the upload even if the client loses the response.
            current = assets(repo, entry["id"])
            if path.name not in current:
                raise
        else:
            current = assets(repo, entry["id"])
        asset = current.get(path.name)
        require(asset, f"Asset name changed during upload: {path.name}")
        verify_asset(repo, asset, path, expected[path.name])
    require(current.keys() == expected.keys(), "Verified assets do not match the staged release")
    if entry["draft"]:
        run("gh", "release", "edit", tag, "--repo", repo, "--draft=false")
    print(f"Verified {len(rows)} Debian packages in {identity['repository']}/releases/tag/{tag}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage")
    staging.add_argument("artifacts", type=Path)
    staging.add_argument("directory", type=Path)
    publishing = commands.add_parser("publish")
    publishing.add_argument("directory", type=Path)
    publishing.add_argument("--notes", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "stage":
            stage(args.artifacts, args.directory)
        else:
            publish(args.directory, args.notes)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f"Debian release: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
