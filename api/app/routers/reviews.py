"""评语：只评不投。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.deps import (
    API_PREFIX,
    ERROR_RESPONSES,
    AccountDep,
    IdempotencyDep,
    require_event,
    scoped_idempotency_key,
)
from app.domain.moderation import assert_clean
from app.domain.rules import assert_comment
from app.errors import forbidden, not_found
from app.schemas import CommentRequest, Envelope, ReviewCreated
from app.security.context import CtxDep
from app.security.ratelimit import limiter
from app.store import store

router = APIRouter(
    prefix=API_PREFIX,
    tags=["评语"],
    dependencies=[Depends(require_event)],
    responses=ERROR_RESPONSES,
)


@router.post("/works/{workId}/reviews", response_model=Envelope[ReviewCreated], summary="只评不投")
def create_review(
    workId: str,
    payload: CommentRequest,
    account: AccountDep,
    ctx: CtxDep,
    key: IdempotencyDep = None,
) -> Envelope[ReviewCreated]:
    limiter.hit("review", account_id=account.accountId, ip_hash=ctx.ipHash)
    if account.status == "frozen":
        raise forbidden("账号因异常投票被暂停，请联系活动运营")
    if store.get_work(workId) is None:
        raise not_found("作品不存在")
    key = scoped_idempotency_key(account.accountId, key)
    comment = payload.comment.strip()
    assert_comment(comment)
    assert_clean(comment, "评语")
    record = store.add_review(
        account_id=account.accountId, work_id=workId, comment=comment, idempotency_key=key
    )
    store.add_event(account.accountId, "review.write", payload={"workId": workId}, ctx=ctx)
    return Envelope(data=ReviewCreated(reviewId=record.reviewId, status=record.status))
