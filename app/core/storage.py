import uuid
from pathlib import Path

from app.core.config import settings
from app.core.errors import AppError

IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _sniff_image(content: bytes) -> str | None:
    """Detect the real image type from its signature; the client's content type is not trusted."""
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def _s3_client():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
    )


def save_image(prefix: str, content: bytes) -> str:
    """Store an uploaded image and return its public URL."""
    content_type = _sniff_image(content)
    extension = IMAGE_TYPES.get(content_type or "")
    if content_type is None or extension is None:
        raise AppError(422, "unsupported_media_type", "Upload a JPEG, PNG or WebP image")
    if len(content) > settings.max_upload_bytes:
        raise AppError(413, "payload_too_large", "Image is larger than 5 MB")

    key = f"{prefix}/{uuid.uuid4().hex}.{extension}"
    if settings.storage_backend == "local":
        path = Path(settings.local_media_dir) / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return f"{settings.api_base_url}/media/{key}"

    _s3_client().put_object(
        Bucket=settings.s3_bucket, Key=key, Body=content, ContentType=content_type
    )
    return f"{settings.s3_public_url}/{settings.s3_bucket}/{key}"
