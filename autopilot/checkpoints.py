"""Read the checkpoint order from a verified release Skill without importing it."""

import ast
import re

from .model import require

SERVER = "apolloconfig/apollo"
JAVA = SERVER + "-java"
HELM = SERVER + "-helm-chart"
QUICK = SERVER + "-quick-start"

# The bundled revision sets the minimum sequence. Additional gates can only pause work.
GATES = {
    SERVER: (
        "PUSH_RELEASE_PR",
        "CREATE_PRERELEASE",
        "TRIGGER_PACKAGE_WORKFLOW",
        "TRIGGER_DOCKER_WORKFLOW",
        "PROMOTE_RELEASE",
        "CREATE_ANNOUNCEMENT_DISCUSSION",
        "MANAGE_MILESTONES",
        "PUSH_POST_RELEASE_PR",
    ),
    JAVA: (
        "PUSH_RELEASE_PR",
        "CREATE_PRERELEASE",
        "TRIGGER_RELEASE_WORKFLOW",
        "CREATE_ANNOUNCEMENT_DISCUSSION",
        "PUSH_POST_RELEASE_PR",
    ),
    QUICK: ("TRIGGER_SYNC_WORKFLOW", "TRIGGER_DOCKER_WORKFLOW"),
    HELM: ("REVIEW_CHART_DIFF", "PUSH_BRANCH", "CREATE_PR"),
}


def require_preserved(previous, current):
    """Every prior confirmation must survive in its original relative order."""
    for repo, gates in previous.items():
        require(
            repo in current and isinstance(gates, (list, tuple)), "invalid prior checkpoints"
        )
        require(
            [g for g in current[repo] if g in gates] == list(gates),
            "release checkpoints removed or reordered",
        )


def checkpoints(repo, guide, tree):
    # CHECKPOINTS is a set. The source order of functions is unrelated to the order
    # in which they run, so use the ordered list in the matching SKILL.md.
    declarations = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "CHECKPOINTS" for t in node.targets)
    ]
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_checkpoint"
    ]
    sections = re.split(r"(?m)^### Supported checkpoints[ \t]*$", guide)
    if repo == HELM:
        # Chart releases print manual commands and have no CLI checkpoint protocol.
        require(
            not declarations and not calls and len(sections) == 1,
            "unexpected chart checkpoints",
        )
        return GATES[repo]
    require(
        len(sections) == 2 and len(declarations) == 1 and isinstance(declarations[0], ast.Set),
        "missing or ambiguous release checkpoints",
    )
    block = sections[1].strip().split("\n\n", 1)[0]
    ordered = []
    for line in block.splitlines():
        match = re.fullmatch(r"- `([A-Z][A-Z0-9_]{0,79})`", line.strip())
        require(match, "invalid checkpoint in Skill guide")
        ordered.append(match[1])

    def literal(value):
        require(
            isinstance(value, ast.Constant) and isinstance(value.value, str),
            "expected a literal release checkpoint",
        )
        return value.value

    declared = [literal(v) for v in declarations[0].elts]
    require(all(call.args for call in calls), "expected a named checkpoint")
    used = {literal(call.args[0]) for call in calls}
    require(
        len(ordered) == len(set(ordered)) == len(declared)
        and set(ordered) == set(declared) == used,
        "release checkpoints disagree",
    )
    return tuple(ordered)
