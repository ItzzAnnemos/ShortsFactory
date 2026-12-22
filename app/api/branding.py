from __future__ import annotations

from typing import Dict

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.errors import NotFoundError, ValidationError
from app.models.campaign import OverlayPosition, OverlaySize
from app.services import branding

router = APIRouter(prefix="/api/branding", tags=["campaigns"])


@router.post("")
async def upload_branding(request: Request) -> Dict[str, str]:
    """Receive a PNG as the plain request body."""
    # Browsers do not let other websites send this content type here.
    if request.headers.get("content-type") != "application/octet-stream":
        raise ValidationError("Send the picture as application/octet-stream.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > branding.MAX_BYTES:
            raise ValidationError(f"This picture is too large (at most {branding.MAX_BYTES // 1024 ** 2} MB).")
    return await run_in_threadpool(branding.save, bytes(data))


@router.get("/{image}")
def get_branding(image: str) -> FileResponse:
    if not branding.path(image).exists():
        raise NotFoundError("Branding picture not found")
    return FileResponse(branding.path(image), media_type="image/png")


@router.get("/{image}/preview")
def preview_branding(image: str, position: OverlayPosition = "top", size: OverlaySize = "medium",
                     shadow: bool = False) -> Response:
    return Response(branding.preview(image, position, size, shadow), media_type="image/jpeg")
