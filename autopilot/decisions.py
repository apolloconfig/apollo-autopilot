"""Operator-only decisions and outbox. The adapter must authenticate the envelope."""

import json
import secrets
from dataclasses import dataclass

from .model import add, canonical, digest, require

# These actions only prepare private evidence. GitHub reviews and publishing use
# the upstream controls and cannot be approved through this module.
ALLOWED = {
    "prepare_patch": {"qualify"},
    "prepare_candidate": {"track", "verify", "follow_up"},
    "prepare_review": {"review"},
    "prepare_proposal": {"scope"},
}


@dataclass(frozen=True)
class Channel:
    owner: str
    conversation: str
    service: str

    def __post_init__(self):
        require(
            all((self.owner, self.conversation, self.service)) and self.owner != self.service,
            "invalid private channel",
        )


@dataclass(frozen=True)
class VerifiedReply:
    sender: str
    conversation: str
    service: str
    message_id: str
    text: str
    received_at: str
    direct: bool


def issue(store, item, action, plan, at, minutes=60):
    require(action in ALLOWED and 0 < minutes <= 1440, "unsupported request")
    require(
        isinstance(plan, dict) and plan.get("target") and plan.get("revision"),
        "plan target required",
    )
    with store.transaction():
        task = store.valid_task(item, action, at)
        require(task["worker"] in ALLOWED[action], "action outside task scope")
        require(
            plan["revision"] == task["revision"] and plan["target"] == item, "wrong plan scope"
        )
        payload = canonical(plan)
        existing = store.one(
            """SELECT id FROM decisions WHERE item=? AND revision=? AND action=?
              AND plan=? AND used IS NULL AND expires>?""",
            item,
            task["revision"],
            action,
            payload,
            at,
        )
        if existing:
            return existing["id"]
        code = secrets.token_hex(6)
        store.con.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?,?,?,NULL,NULL)",
            (code, item, task["revision"], action, payload, at, add(at, minutes=minutes)),
        )
        store.record(
            at, "decision_issued", item, {"id": code, "plan": digest(plan), "action": action}
        )
        return code


def command(row):
    return f"confirm {row['id']} {row['action']} {row['item']} {digest(json.loads(row['plan']))[:12]}"


def consume(store, channel, reply, at, current_plan):
    """Atomically consume an exact reply and reserve its one local action."""
    require(
        reply.direct is True
        and reply.sender == channel.owner
        and reply.service == channel.service
        and reply.conversation == channel.conversation
        and reply.message_id,
        "untrusted reply",
    )
    parts = reply.text.split()
    require(len(parts) == 5 and parts[0] == "confirm", "explicit command required")
    with store.transaction():
        row = store.one("SELECT * FROM decisions WHERE id=?", parts[1])
        require(
            row and not row["used"] and reply.text == command(row),
            "unknown, changed or used decision",
        )
        require(
            row["issued"] <= reply.received_at <= at < row["expires"],
            "decision expired or out of order",
        )
        require(
            not store.one("SELECT 1 FROM decisions WHERE message=?", reply.message_id),
            "duplicate message",
        )
        task = store.valid_task(row["item"], row["action"], at)
        require(
            task["revision"] == row["revision"]
            and task["watermark"] >= reply.received_at
            and canonical(current_plan) == row["plan"],
            "refresh and reissue after a change",
        )
        op = reserve_locked(
            store, row["item"], row["revision"], row["action"], current_plan, at
        )
        store.con.execute(
            "UPDATE decisions SET used=?,message=? WHERE id=?",
            (at, reply.message_id, row["id"]),
        )
        store.record(at, "decision_used", row["item"], {"id": row["id"], "operation": op})
        return op


def reserve_locked(store, item, revision, action, payload, at):
    operation = digest([item, action, payload])
    require(
        not store.one("SELECT 1 FROM effects WHERE operation=?", operation),
        "already attempted, reconcile",
    )
    require(
        not store.one(
            """SELECT 1 FROM effects WHERE item=? AND action=?
                            AND state IN ('reserved','unknown','pending')""",
            item,
            action,
        ),
        "outstanding operation, reconcile",
    )
    store.con.execute(
        "INSERT INTO effects VALUES(?,?,?,?,?,NULL,?)",
        (operation, item, revision, action, "reserved", at),
    )
    store.record(at, "reserved", item, {"operation": operation, "action": action})
    return operation


def reserve_notice(store, recipient_key, content, at):
    """Call once after a verified, exact preview. Never retry an ambiguous send."""
    require(recipient_key and content.strip(), "empty notification")
    item = "notice/" + digest(recipient_key)
    with store.transaction():
        require(
            not store.one("SELECT 1 FROM pauses WHERE scope IN ('*','notify',?)", item),
            "notifications paused",
        )
        return reserve_locked(store, item, digest(content), "notify", digest(content), at)


def record_status(store, operation, status, receipt, at):
    with store.transaction():
        row = store.one("SELECT * FROM effects WHERE operation=?", operation)
        require(
            row and row["state"] in ("reserved", "pending", "unknown"),
            "no outstanding operation",
        )
        require(
            status in ("pending", "confirmed", "unknown", "failed") and receipt,
            "receipt required",
        )
        store.con.execute(
            "UPDATE effects SET state=?,receipt=?,updated=? WHERE operation=?",
            (status, canonical(receipt), at, operation),
        )
        store.record(
            at,
            "receipt",
            row["item"],
            {"operation": operation, "status": status, "proof": digest(receipt)},
        )
