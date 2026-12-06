"""Deciding a pending confirmation.

Typed chat and the voice agent both pause before a high-impact action and wait
for the person to approve it. Both paths decide through this one function, so
the rules are the same wherever the request came from.
"""

from __future__ import annotations

from privia_shared.errors import ConflictError, NotFoundError
from privia_shared.ids import utcnow

from .container import Container


def resolve_confirmation(
    container: Container, confirmation_id: str, approve: bool, session_id: str
) -> bool:
    """Record the person's decision and return whether the action may run.

    The stored record is the authority: it must exist, belong to this session,
    be unresolved, and not have expired. A client cannot approve an action by
    inventing an id, and a model cannot approve one at all: approval only ever
    arrives from the person's own client.
    """
    record = container.repositories.confirmations.get(confirmation_id)
    if record is None:
        raise NotFoundError(
            "That confirmation is no longer available. Ask again and I will show you a "
            "fresh preview.",
            details={"confirmation_id": confirmation_id},
        )
    if record.get("session_id") != session_id:
        raise NotFoundError("That confirmation belongs to a different conversation.")
    if record.get("resolved"):
        raise ConflictError("That confirmation was already answered.")
    expires_at = str(record.get("expires_at") or "")
    if expires_at and expires_at < utcnow().isoformat():
        container.repositories.confirmations.resolve(confirmation_id, False)
        raise ConflictError(
            "That confirmation expired. Ask again and I will show you a fresh preview."
        )
    container.repositories.confirmations.resolve(confirmation_id, approve)
    container.audit.record(
        "confirmation.approved" if approve else "confirmation.rejected",
        session_id=session_id,
        tool_name=record.get("tool_name"),
        target=str(record.get("payload", {}).get("target") or ""),
        outcome="success" if approve else "denied",
    )
    return approve
