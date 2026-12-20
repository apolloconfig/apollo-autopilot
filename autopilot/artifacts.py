"""Compare retrieved artifacts with an independently trusted release manifest."""

import hashlib
import re
from pathlib import Path

from .development import git
from .model import SHA, digest, load, require
from .release import HELM, JAVA, QUICK, SERVER, VERSION

SERVICES = ("apollo-adminservice", "apollo-configservice", "apollo-portal")
CHARTS = ("apollo-service", "apollo-portal")
DIGEST = re.compile("sha256:[0-9a-f]{64}")


def requirements(repo, version):
    if repo == SERVER:
        return {f"{name}-{version}-github.zip" for name in SERVICES}, set(SERVICES)
    if repo == QUICK:
        return {f"apollo-quick-start-{version}.zip"}, {"apollo-quick-start"}
    if repo == JAVA:
        return {f"apollo-client-{version}.jar"}, set()
    require(repo == HELM, "unsupported release project")
    return {f"{name}-{version}.tgz" for name in CHARTS}, set()


def local_file(root, name):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name), "use a single file name")
    path = Path(root).resolve() / name
    require(
        path.resolve() == path and path.is_file() and path.stat().st_size > 0,
        "missing or linked evidence",
    )
    return path


def verify_files(manifest, folder):
    version = manifest["version"]
    require(VERSION.fullmatch(version), "invalid version")
    archives, images = requirements(manifest["repo"], version)
    require(
        set(manifest["archives"]) == archives and set(manifest["images"]) == images,
        "missing or unexpected artifact",
    )
    for name, expected in manifest["archives"].items():
        algorithm, hexsum = expected.split(":", 1)
        require(algorithm in ("sha256", "sha512"), "use SHA-256 or SHA-512")
        with local_file(folder, name).open("rb") as f:
            require(
                hashlib.file_digest(f, algorithm).hexdigest() == hexsum,
                "archive digest mismatch",
            )
    platforms = {}
    for name, spec in manifest["images"].items():
        require(DIGEST.fullmatch(spec["digest"]), "pin the image index digest")
        report = load(local_file(folder, spec["metadata"]))
        require(
            report.get("name") == version and report.get("digest") == spec["digest"],
            "image tag or digest mismatch",
        )
        linux = {
            r["architecture"]: r["digest"]
            for r in report["images"]
            if r.get("os") == "linux" and DIGEST.fullmatch(r.get("digest") or "")
        }
        require({"arm64", "amd64"} <= linux.keys(), "missing image platform")
        platforms[name] = linux
    return platforms


def verify_artifacts(manifest, checkout, folder):
    """A hash comparison proves consistency only. Do not infer provenance or acceptance."""
    repo = manifest["repo"]
    version = manifest["version"]
    expected = manifest["commit"]
    require(SHA.fullmatch(expected) and VERSION.fullmatch(version), "pin version and commit")
    require(
        git(checkout, "rev-parse", "--is-shallow-repository").strip() == b"false",
        "full checkout required",
    )
    require(
        git(checkout, "remote", "get-url", "origin").decode().strip().removesuffix(".git")
        in ("https://github.com/" + repo, "git@github.com:" + repo),
        "origin mismatch",
    )
    if repo == HELM:
        # Charts are published in the repository index, without a release tag.
        index = git(checkout, "show", expected + ":docs/index.yaml").decode()
        for chart in CHARTS:
            name = f"{chart}-{version}.tgz"
            data = git(checkout, "show", expected + ":docs/" + name)
            actual = hashlib.sha256(data).hexdigest()
            entries = re.split(r"(?m)^  - apiVersion:.*$", index)
            require(
                any(
                    re.search(r"(?m)^    digest: " + actual + r"$", entry)
                    and re.search(r"(?m)^    - " + re.escape(name) + r"$", entry)
                    for entry in entries
                ),
                "chart missing from the pinned index",
            )
            require(manifest["archives"][name] == "sha256:" + actual, "chart hash mismatch")
    else:
        require(
            git(checkout, "rev-parse", "--verify", f"refs/tags/v{version}^{{commit}}")
            .decode()
            .strip()
            == expected,
            "tag moved or wrong source commit",
        )
    platforms = verify_files(manifest, folder)
    return {
        "status": "matches_manifest",
        "repo": repo,
        "version": version,
        "commit": expected,
        "manifest": digest(manifest),
        "archives": manifest["archives"],
        "platforms": platforms,
        "consumer_acceptance": "unverified",
        "announcement": "unverified",
    }
