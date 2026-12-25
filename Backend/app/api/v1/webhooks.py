import json

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    WebhookConfigurationError,
    WebhookSignatureError,
    WebhookValidationError,
)
from app.core.logging import get_logger
from app.core.security import verify_github_webhook_signature
from app.database.session import get_db
from app.schemas.common import APIResponse
from app.services.github_webhook_service import GitHubWebhookService

logger = get_logger(__name__)
router = APIRouter(prefix="/webhooks")

MAX_WEBHOOK_BODY_BYTES = 5 * 1024 * 1024


async def get_github_webhook_body(request: Request) -> bytes:
    """Read the exact raw request body incrementally, enforcing the size cap.

    Stops consuming the stream as soon as the limit is exceeded instead of
    buffering an unbounded body first.
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_WEBHOOK_BODY_BYTES:
            raise WebhookValidationError()
        chunks.append(chunk)
    return b"".join(chunks)


def get_webhook_service(
    request: Request, db: Session = Depends(get_db)
) -> GitHubWebhookService:
    settings: Settings = request.app.state.settings
    return GitHubWebhookService(db=db, settings=settings)


@router.post("/github", response_model=APIResponse[dict[str, str]])
def github_webhook(
    request: Request,
    body: bytes = Depends(get_github_webhook_body),
    service: GitHubWebhookService = Depends(get_webhook_service),
) -> APIResponse[dict[str, str]]:
    """Receive a GitHub App webhook. Signature-verified over the raw body.

    No session/CSRF authentication applies: GitHub is the caller and the
    HMAC signature over the exact request bytes is the credential. This is
    a synchronous endpoint so FastAPI runs the synchronous SQLAlchemy
    service (and its session) in a worker thread instead of blocking the
    event loop; only the raw-body read is async, via the dependency above.
    """
    settings: Settings = request.app.state.settings
    secret = settings.GITHUB_APP_WEBHOOK_SECRET
    if not secret:
        raise WebhookConfigurationError()

    if len(body) > MAX_WEBHOOK_BODY_BYTES:
        raise WebhookValidationError()
    event_type = request.headers.get("X-GitHub-Event", "")
    delivery_id = request.headers.get("X-GitHub-Delivery", "")
    signature_header = request.headers.get("X-Hub-Signature-256", "")
    if not event_type or not delivery_id or not signature_header:
        raise WebhookValidationError()
    if not verify_github_webhook_signature(body, signature_header, secret):
        logger.warning("Rejected GitHub webhook with invalid signature")
        raise WebhookSignatureError()

    try:
        payload = json.loads(body)
    except ValueError:
        raise WebhookValidationError() from None
    if not isinstance(payload, dict):
        raise WebhookValidationError()

    status = service.process(event_type, delivery_id, payload)
    return APIResponse.ok(
        data={"status": status, "event": event_type},
        message="Webhook received.",
    )
