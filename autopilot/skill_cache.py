"""One shared, private cache. Only explicit refreshes, scans and new plans poll GitHub."""

import os
import subprocess
import tempfile
from datetime import timedelta
from pathlib import Path

from .checkpoints import require_preserved
from .model import SHA, canonical, iso, load, now, require, save, timestamp
from .skills import SKILL_COMMIT, SKILL_REPO, git, reference, verified_gates, verify_checkout

REMOTE = SKILL_REPO + ".git"
BRANCH = "refs/heads/main"
INTERVAL = timedelta(hours=6)
RETRY = timedelta(minutes=15)


def _recent(stamp, at, window):
    if stamp is None:
        return False
    age = timestamp(at) - timestamp(stamp)
    return timedelta(0) <= age < window


def _tip(root):
    # Share the existing 20s lookup budget between two connections. An invalid
    # reply is a validation failure and must not start another network attempt.
    args = ("ls-remote", "--exit-code", "--refs", REMOTE, BRANCH)
    try:
        reply = git(root, *args, timeout=10)
    except subprocess.SubprocessError:
        reply = git(root, *args, timeout=10)
    fields = reply.split()
    require(
        len(fields) == 2 and fields[1] == BRANCH and SHA.fullmatch(fields[0]),
        "invalid main ref",
    )
    return fields[0]


class _DownloadError(OSError):
    """The branch was resolved but the checkout could not be downloaded."""


def _download(tmp):
    args = (
        "clone",
        "--no-checkout",
        "--no-recurse-submodules",
        "--single-branch",
        "--branch",
        "main",
        "--no-tags",
        "--template=",
        REMOTE,
    )
    # An interrupted clone may leave a partial tree. Both attempts use private
    # directories, and only the successful one may enter the validation path.
    for name in ("source", "retry"):
        stage = Path(tmp) / name
        try:
            git(tmp, *args, str(stage), timeout=30)
            return stage
        except subprocess.SubprocessError as exc:
            if name == "retry":
                raise _DownloadError("Skill download failed") from exc


class SkillCache:
    """Snapshots never move. Atomic metadata selects a version only after validation."""

    def __init__(self, directory):
        self.root = Path(directory).expanduser()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        s = self.root.stat()
        require(
            not self.root.is_symlink() and s.st_uid == os.geteuid() and not s.st_mode & 0o077,
            "Skill cache must be private (0700)",
        )
        self.root = self.root.resolve()
        self.manifest = self.root / "active.json"

    def _read(self):
        require(not self.manifest.is_symlink(), "invalid Skill manifest")
        if not self.manifest.exists():
            return {"accepted": [], "checked_at": None, "attempted_at": None, "error": None}
        state = load(self.manifest)
        require(
            isinstance(state, dict)
            and isinstance(state.get("accepted"), list)
            and isinstance(state.get("release_gates", {}), dict)
            and all(isinstance(v, str) and SHA.fullmatch(v) for v in state["accepted"])
            and all(k in state for k in ("checked_at", "attempted_at", "error")),
            "invalid Skill manifest",
        )
        return state

    @staticmethod
    def _report(state, status):
        versions = state["accepted"]
        since = state["attempted_at"] if state["error"] else state["checked_at"]
        delay = RETRY if state["error"] else INTERVAL
        return {
            "status": status,
            "commit": versions[-1] if versions else SKILL_COMMIT,
            "installed": bool(versions),
            "previous": versions[-2] if len(versions) > 1 else None,
            "checked_at": state["checked_at"],
            "attempted_at": state["attempted_at"],
            "next_check_at": iso(timestamp(since) + delay) if since else None,
            "observed_main": state.get("observed_main"),
            "error": state["error"],
        }

    def status(self):
        state = self._read()
        return self._report(
            state,
            "stale" if state["error"] else "active" if state["accepted"] else "uninitialized",
        )

    def checkout(self, commit=None):
        accepted = self._read()["accepted"]
        require(accepted, "no verified Skills installed")
        if commit is None:
            commit = accepted[-1]
        require(commit in accepted, "Skill revision was never accepted")
        path = self.root / commit
        require(not path.is_symlink(), "unexpected Skill link")
        verify_checkout(path, commit)
        return path

    def guide(self, name, commit=None):
        ref = reference(name, self.status()["commit"] if commit is None else commit)
        path = self.checkout(ref["commit"])
        return {"skill": ref, "text": (path / name / "SKILL.md").read_text(encoding="utf-8")}

    def _install(self, tip, prior, previous_gates):
        def validate(path):
            gates = verified_gates(path, tip)
            require_preserved(previous_gates, gates)
            return gates

        target = self.root / tip
        require(not target.is_symlink(), "unexpected Skill link")
        if target.exists():
            # Includes a crash after the directory rename but before manifest publication.
            git(target, "merge-base", "--is-ancestor", prior, tip)
            return validate(target)
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=self.root) as tmp:
            stage = _download(tmp)
            require(git(stage, "rev-parse", "HEAD") == tip, "main changed during refresh")
            git(stage, "merge-base", "--is-ancestor", prior, tip)
            git(stage, "switch", "--detach", tip)
            gates = validate(stage)
            stage.rename(target)
            return gates

    def refresh(self, *, force=False):
        # Serialize only writers. A chat or a running release always reads an intact snapshot.
        import fcntl

        with (self.root / "refresh.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._read()
            at = now()
            if not force:
                if state["error"] and _recent(state["attempted_at"], at, RETRY):
                    return self._report(state, "stale")
                if not state["error"] and _recent(state["checked_at"], at, INTERVAL):
                    return self._report(state, "cached")
            state["attempted_at"] = at
            state["observed_main"] = None
            versions = state["accepted"]
            step = "lookup"
            try:
                tip = _tip(self.root)
                state["observed_main"] = tip
                step = "validation"
                prior = versions[-1] if versions else SKILL_COMMIT
                previous = state.get("release_gates")
                if versions and previous is None and tip != prior:
                    # A manifest written by an older coordinator has no gate history.
                    previous = verified_gates(self.root / prior, prior)
                gates = self._install(tip, prior, previous or {})
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                # A failed poll does not advance the success clock or replace a working pin.
                state["error"] = "download" if isinstance(exc, _DownloadError) else step
                status = "stale"
            else:
                state.update(checked_at=now(), error=None, release_gates=gates)
                status = "unchanged"
                if not versions or tip != versions[-1]:
                    versions.append(tip)
                    status = "updated"
            save(self.manifest, canonical(state))
            return self._report(state, status)
