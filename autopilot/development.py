"""Local development gates, linked worktrees and credential-free Maven checks."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .model import SHA, require
from .skills import SKILL_COMMIT, reference


def qualify(item, contract):
    require(
        item["kind"] == "issue" and item["state"] == "OPEN" and not item["machine"],
        "human issue required",
    )
    require(
        not any(
            item[k]
            for k in (
                "assigned",
                "claim_signal",
                "linked",
                "partial_comments",
                "partial_links",
                "needs_information",
            )
        ),
        "claim or incomplete context",
    )
    require(
        contract["issue"] == item["id"] and contract["thread"] == item["thread_digest"],
        "issue changed",
    )
    require(
        contract["kind"] in ("bug", "feature", "enhancement")
        and contract["scope"]
        and contract["acceptance"]
        and contract["non_goals"],
        "incomplete contract",
    )
    if contract["kind"] == "bug":
        require(
            all(contract.get(k) for k in ("reproduction", "actual", "expected", "version")),
            "missing reproduction",
        )
    require(
        contract.get("security") is False
        and contract.get("breaking") is False
        and contract.get("unclaimed") is True,
        "manual ownership required",
    )
    require(
        re.fullmatch(r"apollo-[a-z][a-z0-9-]*", contract["module"]), "single module required"
    )
    return contract["module"]


def allow_paths(module, paths):
    require(paths, "no changes")
    for path in paths:
        require(
            re.fullmatch(r"apollo-[a-z0-9-]+/src/(?:main|test)/[A-Za-z0-9_./-]+", path)
            and path.startswith(module + "/")
            and ".." not in path.split("/")
            and not re.search(
                r"(?i)\.sql$|(?:accesskey|oauth|security|permission|authenticat|authoriz|passwd|secrets?)",
                path,
            ),
            "manual review required for scope or security",
        )


def git(root, *args, patch=None):
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *args],
        env={
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
        },
        input=patch,
        check=True,
        capture_output=True,
        timeout=90,
    ).stdout


def worktree(checkout, destination, base, topic):
    require(
        SHA.fullmatch(base) and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,68}", topic), "unsafe ref"
    )
    dest = Path(destination).resolve()
    require(
        not dest.exists() and not dest.is_relative_to(Path(checkout).resolve()),
        "use a new sibling path",
    )
    git(checkout, "worktree", "add", "-b", "codex/" + topic, str(dest), base)
    require(git(dest, "rev-parse", "HEAD").decode().strip() == base, "wrong base")
    return dest


def apply_patch(tree, patch, module, phase):
    """Use only with an operator-selected patch in a disposable worktree."""
    require(phase in ("main", "test"), "invalid phase")
    require(
        b"GIT binary patch" not in patch and b" mode " not in patch and b"rename " not in patch,
        "only ordinary text patches",
    )
    paths = (
        git(tree, "apply", "--numstat", "-z", "-", patch=patch).decode().strip("\0").split("\0")
    )
    files = [s.split("\t", 2)[2] for s in paths]
    allow_paths(module, files)
    require(
        all(p.startswith(module + "/src/" + phase + "/") for p in files), "wrong patch phase"
    )
    git(tree, "apply", "--check", "-", patch=patch)
    git(tree, "apply", "-", patch=patch)
    git(tree, "diff", "--check")
    return {"sha256": hashlib.sha256(patch).hexdigest(), "paths": files}


def sandbox_command(source, tools, cache, java, module, test, agent=None):
    require(java in (17, 21), "unsupported JDK")
    require(
        re.fullmatch("apollo-[a-z][a-z0-9-]*", module) and re.fullmatch("[A-Za-z0-9_]+", test),
        "invalid test selector",
    )
    tools = Path(tools).resolve()
    cache = Path(cache).resolve()
    args = ["/usr/bin/bwrap", "--unshare-all", "--new-session", "--die-with-parent"]
    for path in ("/usr/bin", "/usr/lib", "/usr/lib64", "/usr/share"):
        args.extend(["--ro-bind", path, path])
    args += [
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/bin",
        "/bin",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(source),
        "/src",
        "--ro-bind",
        str(tools / f"jdk{java}"),
        "/opt/java",
        "--ro-bind",
        str(tools / "maven"),
        "/opt/maven",
        "--ro-bind",
        str(tools / "central.xml"),
        "/opt/central.xml",
        "--ro-bind",
        str(tools / "apollo-openapi.yaml"),
        "/opt/api.yaml",
        "--ro-bind",
        str(cache),
        "/m2",
        "--chdir",
        "/src",
    ]
    options = "-XX:ActiveProcessorCount=3"
    if agent:
        require(re.fullmatch(r"\d+\.\d+\.\d+", agent), "invalid test agent")
        options += f" -javaagent:/m2/net/bytebuddy/byte-buddy-agent/{agent}/byte-buddy-agent-{agent}.jar"
    env = {
        "PATH": "/opt/java/bin:/opt/maven/bin:/bin",
        "HOME": "/tmp",
        "JAVA_HOME": "/opt/java",
        "LD_LIBRARY_PATH": "/opt/java/lib:/opt/java/lib/server",
        "LANG": "C.UTF-8",
        "MAVEN_OPTS": "-Duser.home=/tmp -Xmx1800m",
        "JAVA_TOOL_OPTIONS": options,
    }
    for key, value in env.items():
        args += ["--setenv", key, value]
    return args + [
        "--",
        "/opt/maven/bin/mvn",
        "--offline",
        "--batch-mode",
        "--no-transfer-progress",
        "-s",
        "/opt/central.xml",
        "-Dmaven.repo.local=/m2",
        "-Dapollo.openapi.spec.url=/opt/api.yaml",
        "-pl",
        module,
        "-am",
        "-Dtest=" + test,
        "-Dsurefire.failIfNoSpecifiedTests=false",
        "test",
    ]


def maven_test(tree, tools, cache, java, module, test, log, agent=None):
    """Copy tracked sources only. Test code cannot modify the patch or Git metadata."""
    with tempfile.TemporaryDirectory(prefix="apollo-source-") as folder:
        src = Path(folder)
        for raw in git(
            tree, "ls-files", "--cached", "--others", "--exclude-standard", "-z"
        ).split(b"\0"):
            if not raw:
                continue
            rel = raw.decode()
            path = Path(tree) / rel
            require(
                path.resolve() == path.absolute()
                and path.is_file()
                and ".git" not in Path(rel).parts,
                "unsupported file, symlink or submodule",
            )
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, src / rel)
        args = sandbox_command(src, tools, cache, java, module, test, agent)
        with open(log, "xb") as out:
            rc = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                env={},
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=900,
            ).returncode
        raw = Path(log).read_bytes()
        totals = re.findall(
            rb"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)", raw
        )
        require(
            totals and (b" -- in " in raw) and test.encode() in raw,
            "infrastructure or selection failed",
        )
        count, failed, errors, skipped = map(int, totals[-1])
        require(
            count > skipped and (rc != 0 or failed + errors == 0),
            "no passing execution evidence",
        )
        return {
            "jdk": java,
            "exit": rc,
            "tests": count,
            "failed": failed,
            "errors": errors,
            "skipped": skipped,
            "log_sha256": hashlib.sha256(raw).hexdigest(),
        }


def candidate(
    store,
    contract,
    checkout,
    folder,
    test_patch,
    fix_patch,
    tools,
    cache,
    *,
    skill_commit=SKILL_COMMIT,
):
    """Validate a local Skill-produced patch. The operator supplies the contract."""
    import json
    from .model import canonical, digest, now, save

    key = contract["issue"]
    t = store.valid_task(key, "prepare_patch", now())
    require(
        t["worker"] == "qualify" and t["revision"] == contract["revision"],
        "refresh this candidate",
    )
    item = json.loads(
        store.one(
            "SELECT data FROM observations WHERE item=? AND fingerprint=?",
            key,
            t["fingerprint"],
        )["data"]
    )
    module = qualify(item, contract)
    meta = json.loads(
        store.one("SELECT metadata FROM repositories WHERE repo=?", t["repo"])["metadata"]
    )
    base = meta["oid"]
    require(
        base == contract["base"] and contract["test"] and contract["failure_contains"],
        "pin base and failing test",
    )
    require(
        git(checkout, "remote", "get-url", "origin").decode().strip().removesuffix(".git")
        == "https://github.com/" + t["repo"],
        "wrong upstream",
    )
    require(git(checkout, "rev-parse", "HEAD").decode().strip() == base, "checkout changed")
    test_hash = hashlib.sha256(test_patch).hexdigest()
    fix_hash = hashlib.sha256(fix_patch).hexdigest()
    require(contract["patches"] == [test_hash, fix_hash], "patch drift")
    require(re.fullmatch("[A-Za-z0-9_]+", contract["test"]), "invalid test")
    topic = f"issue-{item['number']}-{digest(contract)[:12]}"
    # Lock the issue across candidate revisions. The checkout stays local.
    resource = "development/" + key
    fence = store.acquire(resource, "developer", now(), 3600)
    result_dir = Path(folder) / "candidates" / t["repo"] / topic
    try:
        result_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        dest = worktree(checkout, result_dir / "source", base, topic)
        proofs = []
        for phase, patch in [("test", test_patch), ("main", fix_patch)]:
            changed = apply_patch(dest, patch, module, phase)
            log = result_dir / (phase + ".log")
            evidence = maven_test(
                dest,
                tools,
                cache,
                contract["jdk"],
                module,
                contract["test"],
                log,
                contract.get("agent"),
            )
            if phase == "test":
                require(
                    evidence["exit"] != 0
                    and evidence["errors"] + evidence["failed"] > 0
                    and contract["failure_contains"].encode() in log.read_bytes(),
                    "expected test failure absent",
                )
            else:
                require(
                    evidence["exit"] == 0
                    and evidence["skipped"] == 0
                    and evidence["tests"] == proofs[0]["evidence"]["tests"],
                    "regression or changed test count",
                )
            proofs.append({"phase": phase, "patch": changed, "evidence": evidence})
        result = {
            "issue": key,
            "base": base,
            "revision": t["revision"],
            "contract": digest(contract),
            "proofs": proofs,
            "skill": reference("apollo-pr-review", skill_commit),
            "state": "local_review_only",
            "branch": "codex/" + topic,
            "capabilities": [],
        }
        save(result_dir / "result.json", canonical(result))
        with store.transaction():
            store.check_lease(resource, fence, now())
            current = store.valid_task(key, "prepare_patch", now())
            require(
                current["revision"] == t["revision"], "new issue activity, stop local handoff"
            )
            store.record(now(), "candidate", key, result)
        return result
    finally:
        store.release(resource, fence)
