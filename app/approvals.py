"""Pausing a reply until the user approves or declines a risky action.

The reply's stream waits on a Future; the user's click arrives as a separate
request that resolves it. Both live in this one process, so a dict is enough.
"""

import asyncio
import secrets

TIMEOUT = 300  # seconds before an unanswered request counts as declined

# approval id -> (user id, future that receives True/False)
_pending: dict[str, tuple[int, asyncio.Future]] = {}


def open_request(user_id: int) -> str:
    approval_id = secrets.token_urlsafe(12)
    _pending[approval_id] = (user_id, asyncio.get_running_loop().create_future())
    return approval_id


async def wait(approval_id: str) -> bool:
    _, future = _pending[approval_id]
    try:
        return await asyncio.wait_for(future, TIMEOUT)
    except TimeoutError:
        return False


def close(approval_id: str) -> None:
    """Forgets a request, answered or not. Without this, a tab closed while its
    question was on screen left the request here for the life of the process."""
    _pending.pop(approval_id, None)


def answer(user_id: int, approval_id: str, approved: bool) -> bool:
    """Resolves a pending request. False if it doesn't exist or isn't this user's."""
    owner, future = _pending.get(approval_id, (None, None))
    if owner != user_id or future.done():
        return False
    future.set_result(approved)
    return True
