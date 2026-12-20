import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from autopilot.artifacts import verify_files, verify_artifacts
from autopilot.development import git
from autopilot.model import Guard
from autopilot.release import QUICK, JAVA


class Artifacts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.archive = "apollo-quick-start-1.2.3.zip"
        (self.folder / self.archive).write_bytes(b"example-body")
        checksum = hashlib.sha256(b"example-body").hexdigest()
        self.manifest = {
            "repo": QUICK,
            "version": "1.2.3",
            "archives": {self.archive: "sha256:" + checksum},
            "images": {
                "apollo-quick-start": {"metadata": "image.json", "digest": "sha256:" + "a" * 64}
            },
        }
        self.image = {
            "name": "1.2.3",
            "digest": "sha256:" + "a" * 64,
            "images": [
                {"architecture": arch, "digest": "sha256:" + c * 64, "os": "linux"}
                for arch, c in [("amd64", "b"), ("arm64", "c")]
            ],
        }
        self.write_metadata()

    def write_metadata(self):
        (self.folder / "image.json").write_text(json.dumps(self.image))

    def test_archive_and_both_linux_platforms(self):
        self.assertEqual(
            set(verify_files(self.manifest, self.folder)["apollo-quick-start"]),
            {"arm64", "amd64"},
        )
        self.image["images"].pop()
        self.write_metadata()
        with self.assertRaises(Guard):
            verify_files(self.manifest, self.folder)

    def test_digest_mismatch_or_empty_set_stops(self):
        (self.folder / self.archive).write_bytes(b"tampered")
        with self.assertRaises(Guard):
            verify_files(self.manifest, self.folder)
        with self.assertRaises(Guard):
            verify_files({**self.manifest, "archives": {}}, self.folder)

    def test_image_drift_and_metadata_path(self):
        self.image["digest"] = "sha256:" + "d" * 64
        self.write_metadata()
        with self.assertRaises(Guard):
            verify_files(self.manifest, self.folder)
        self.manifest["images"]["apollo-quick-start"]["metadata"] = "../image.json"
        with self.assertRaises(Guard):
            verify_files(self.manifest, self.folder)

    def test_pinned_release_tag_and_origin(self):
        repo = self.folder / "checkout"
        repo.mkdir()
        git(repo, "init", "-b", "main")
        git(repo, "remote", "add", "origin", "https://github.com/" + QUICK + ".git")
        git(repo, "status", "--short")
        git(repo, "diff")
        git(
            repo,
            "-c",
            "user.name=Example",
            "-c",
            "user.email=example@example.org",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "--allow-empty",
            "-m",
            "test: pin release fixture",
        )
        git(repo, "tag", "v1.2.3")
        self.manifest["commit"] = git(repo, "rev-parse", "HEAD").decode().strip()
        record = verify_artifacts(self.manifest, repo, self.folder)
        self.assertEqual(record["consumer_acceptance"], "unverified")
        with self.assertRaises(Guard):
            verify_artifacts({**self.manifest, "commit": "c" * 40}, repo, self.folder)
        with self.assertRaises(Guard):
            verify_artifacts({**self.manifest, "repo": JAVA}, repo, self.folder)
