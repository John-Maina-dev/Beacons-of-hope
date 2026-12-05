"""
S3-compatible object storage & direct browser upload helpers.
Supports Cloudflare R2, AWS S3, DigitalOcean Spaces, Backblaze B2, and MinIO.
Direct presigned PUT uploads keep large photos, videos, and PDFs off Vercel's
4.5 MB serverless request-body limit.
"""
import mimetypes
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage

ALLOWED_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.heic', '.heif', '.gif'}
ALLOWED_VIDEO_EXTENSIONS = {'.mp4', '.webm', '.mov'}
ALLOWED_DOC_EXTENSIONS = {'.pdf', '.doc', '.docx', '.xls', '.xlsx', '.csv', '.txt'}

# Maps upload purpose keys to (storage_prefix, allowed_extensions, limit_kind)
UPLOAD_PURPOSES = {
    'gallery_photo': ('gallery/originals/', {'.jpg', '.jpeg', '.png', '.webp', '.heic', '.heif'}, 'image'),
    'gallery_video': ('gallery/videos/', ALLOWED_VIDEO_EXTENSIONS, 'video'),
    'album_cover': ('gallery/covers/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'hero_image': ('hero_slides/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'team_photo': ('team/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'testimonial_photo': ('testimonials/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'partner_logo': ('partners/', ALLOWED_IMAGE_EXTENSIONS | {'.svg'}, 'image'),
    'program_cover': ('programs/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'story_cover': ('stories/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'news_cover': ('news/', ALLOWED_IMAGE_EXTENSIONS, 'image'),
    'site_logo': ('site/', ALLOWED_IMAGE_EXTENSIONS | {'.svg', '.ico'}, 'image'),
    'transparency_doc': ('transparency/', ALLOWED_DOC_EXTENSIONS, 'doc'),
    'general_media': ('uploads/', ALLOWED_IMAGE_EXTENSIONS | ALLOWED_VIDEO_EXTENSIONS | ALLOWED_DOC_EXTENSIONS, 'doc'),
}

SAFE_MEDIA_PREFIXES = tuple(sorted({cfg[0] for cfg in UPLOAD_PURPOSES.values()}))


def is_s3_configured() -> bool:
    """Return True when S3-compatible media storage settings are active and populated."""
    return bool(
        getattr(settings, 'USE_S3_MEDIA', False)
        and getattr(settings, 'AWS_STORAGE_BUCKET_NAME', '')
        and getattr(settings, 'AWS_ACCESS_KEY_ID', '')
        and getattr(settings, 'AWS_SECRET_ACCESS_KEY', '')
    )


def get_s3_boto_client():
    """Construct a boto3 S3 client configured with v4 signatures for AWS S3, R2, Spaces, or B2."""
    if not is_s3_configured():
        raise ValidationError('S3-compatible media storage is not configured.')
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise ValidationError('boto3 / django-storages is not installed in this environment.') from exc

    cfg = Config(
        signature_version=getattr(settings, 'AWS_S3_SIGNATURE_VERSION', 's3v4') or 's3v4',
        s3={'addressing_style': getattr(settings, 'AWS_S3_ADDRESSING_STYLE', 'auto') or 'auto'},
    )
    kwargs = {
        'aws_access_key_id': settings.AWS_ACCESS_KEY_ID,
        'aws_secret_access_key': settings.AWS_SECRET_ACCESS_KEY,
        'region_name': getattr(settings, 'AWS_S3_REGION_NAME', None) or 'auto',
        'config': cfg,
    }
    endpoint = getattr(settings, 'AWS_S3_ENDPOINT_URL', None)
    if endpoint:
        kwargs['endpoint_url'] = endpoint
    return boto3.client('s3', **kwargs)


def _max_bytes_for_kind(kind: str) -> int:
    from core.models import SiteSetting

    site_cfg = SiteSetting.get_solo()
    if kind == 'video':
        mb = int(getattr(site_cfg, 'max_video_upload_mb', 500) or 500)
    elif kind == 'doc':
        mb = max(int(getattr(site_cfg, 'max_image_upload_mb', 25) or 25), 50)
    else:
        mb = int(getattr(site_cfg, 'max_image_upload_mb', 25) or 25)
    return mb * 1024 * 1024


def create_presigned_put_upload(
    *,
    purpose: str,
    filename: str,
    content_type: str = '',
    file_size: int = 0,
    expires_in: int = 900,
) -> dict:
    """
    Validate file metadata against SiteSetting limits and generate a presigned S3/R2 PUT URL
    so the browser uploads binary payloads straight to object storage without hitting Vercel's
    4.5 MB serverless body limit.
    """
    if purpose not in UPLOAD_PURPOSES:
        raise ValidationError('Unsupported upload destination purpose.')

    prefix, allowed_exts, limit_kind = UPLOAD_PURPOSES[purpose]
    ext = Path(filename or '').suffix.lower()
    if not ext or ext not in allowed_exts:
        raise ValidationError(
            f'File type "{ext or "unknown"}" is not permitted for {purpose.replace("_", " ")}.'
        )

    try:
        size_int = int(file_size or 0)
    except (TypeError, ValueError) as exc:
        raise ValidationError('Invalid file size reported.') from exc
    if size_int <= 0:
        raise ValidationError('Cannot upload an empty file.')

    max_bytes = _max_bytes_for_kind(limit_kind)
    if size_int > max_bytes:
        raise ValidationError(
            f'File exceeds maximum allowed limit ({max_bytes // (1024 * 1024)} MB).'
        )

    guessed_ct = mimetypes.guess_type(f'file{ext}')[0] or 'application/octet-stream'
    clean_ct = (content_type or guessed_ct).split(';', 1)[0].strip()[:120] or guessed_ct
    short_tag = uuid.uuid4().hex[:14]
    object_key = f'{prefix}{short_tag}{ext}'

    client = get_s3_boto_client()
    params = {
        'Bucket': settings.AWS_STORAGE_BUCKET_NAME,
        'Key': object_key,
        'ContentType': clean_ct,
    }
    upload_url = client.generate_presigned_url(
        ClientMethod='put_object',
        Params=params,
        ExpiresIn=expires_in,
    )
    return {
        'upload_url': upload_url,
        'key': object_key,
        'content_type': clean_ct,
        'max_bytes': max_bytes,
        'expires_in': expires_in,
        'headers': {'Content-Type': clean_ct},
    }


def verify_uploaded_s3_key(raw_key: str, *, allowed_prefixes: tuple[str, ...] = SAFE_MEDIA_PREFIXES) -> tuple[str, int]:
    """
    Validate a client-supplied object key against safe prefixes and verify it exists
    in the configured storage backend. Returns `(clean_key, byte_size)`.
    """
    if not is_s3_configured():
        raise ValidationError('Direct object storage uploads require USE_S3_MEDIA=True.')

    key = (raw_key or '').strip().lstrip('/')
    if not key or '..' in key or '\\' in key or key.startswith('http'):
        raise ValidationError('Invalid uploaded object key.')
    if not any(key.startswith(pfx) for pfx in allowed_prefixes):
        raise ValidationError('Uploaded object key is outside allowed media prefixes.')
    if not default_storage.exists(key):
        raise ValidationError('Uploaded file could not be verified in object storage. Please retry.')

    size = 0
    try:
        size = int(default_storage.size(key) or 0)
    except Exception:
        size = 0
    return key, size


def consume_direct_upload_for_field(request, field_name: str, *, allowed_prefixes: tuple[str, ...]):
    """
    If `request.FILES` lacks `field_name` but POST carries `direct_s3_key__<field_name>`,
    verify the object exists in storage and return the clean key string (else None).
    """
    if request.FILES.get(field_name):
        return None
    raw_key = (request.POST.get(f'direct_s3_key__{field_name}') or '').strip()
    if not raw_key:
        return None
    clean_key, _size = verify_uploaded_s3_key(raw_key, allowed_prefixes=allowed_prefixes)
    return clean_key

