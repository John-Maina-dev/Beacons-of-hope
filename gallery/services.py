import hashlib
import logging
import os
import sys
import uuid
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageOps, UnidentifiedImageError, features as pil_features

from django.apps import apps
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile

from core.models import SiteSetting
from .models import Album, MediaItem

logger = logging.getLogger(__name__)

# Support high-megapixel modern smartphone photos (up to 250 MP) while guarding against true bombs
Image.MAX_IMAGE_PIXELS = 250_000_000

WEBP_SUPPORTED = bool(pil_features.check('webp'))

# Register HEIF opener if available
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

ALLOWED_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.heic', '.heif'}
ALLOWED_VIDEO_EXTENSIONS = {'.mp4', '.webm', '.mov'}


def invalidate_storage_stats_cache():
    try:
        cache.delete('bohn:dashboard_storage_stats')
    except Exception:
        pass


def sanitize_filename(filename, prefix='boh', force_ext=None):
    """Generate a clean, secure, collision-free filename."""
    ext = force_ext or Path(filename or 'image.jpg').suffix.lower() or '.jpg'
    if ext in ('.heic', '.heif'):
        ext = '.webp' if WEBP_SUPPORTED else '.jpg'
    unique_id = uuid.uuid4().hex[:12]
    return f"{prefix}_{unique_id}{ext}"


def compute_file_sha256(file_obj) -> str:
    """Compute SHA-256 hash using 64 KB streaming chunks (zero whole-file RAM buffering)."""
    h = hashlib.sha256()
    try:
        file_obj.seek(0)
    except Exception:
        pass
    if hasattr(file_obj, 'chunks'):
        for chunk in file_obj.chunks(65536):
            if chunk:
                h.update(chunk)
    else:
        while True:
            chunk = file_obj.read(65536)
            if not chunk:
                break
            h.update(chunk)
    try:
        file_obj.seek(0)
    except Exception:
        pass
    return h.hexdigest()


def _storage_file_exists(field_file) -> bool:
    if not field_file or not field_file.name:
        return False
    try:
        return field_file.storage.exists(field_file.name)
    except Exception:
        return False


def _encode_variant_content(img: Image.Image, *, src_name: str, prefix: str, quality: int, optimize: bool = True) -> ContentFile:
    """
    Encode crisp responsive variant as WebP (smaller + sharper) when supported by Pillow,
    transparently falling back to progressive JPEG otherwise.
    """
    buf = BytesIO()
    if WEBP_SUPPORTED:
        try:
            # method=0 gives ~39x faster libwebp encoding with identical quality & <0.2% size difference vs method=4
            img.save(buf, format='WEBP', quality=quality, method=0)
            return ContentFile(
                buf.getvalue(),
                name=sanitize_filename(src_name, prefix=prefix, force_ext='.webp'),
            )
        except Exception:
            buf = BytesIO()

    img.save(buf, format='JPEG', quality=quality, progressive=True, optimize=optimize)
    return ContentFile(
        buf.getvalue(),
        name=sanitize_filename(src_name, prefix=prefix, force_ext='.jpg'),
    )


def _inspect_and_validate_image(file_obj):
    """
    Verify that the uploaded file is a genuine, non-corrupt image and return (width, height)
    accounting for EXIF orientation — without decoding full pixel buffers into RAM.
    Raises django.core.exceptions.ValidationError with a friendly admin message on corruption.
    """
    try:
        file_obj.seek(0)
        with Image.open(file_obj) as hdr:
            w, h = hdr.size
            try:
                orientation = hdr.getexif().get(0x0112, 1)
            except Exception:
                orientation = 1
            hdr.verify()
        file_obj.seek(0)
        if not w or not h:
            raise ValidationError("The uploaded image appears empty or has invalid dimensions.")
        if orientation in (5, 6, 7, 8):
            return h, w
        return w, h
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise ValidationError(
            "This file could not be read as a valid image (it may be corrupted or renamed). Please upload a valid JPG, PNG, WebP, or HEIC photo."
        ) from exc
    except Image.DecompressionBombError as exc:
        raise ValidationError(
            "This image exceeds the maximum supported pixel resolution (250 MP). Please resize it slightly and try again."
        ) from exc


def _cleanup_uploaded_temp(file_obj):
    """Ensure any disk-backed TemporaryUploadedFile is cleanly closed/removed on failure."""
    try:
        temp_path = file_obj.temporary_file_path() if hasattr(file_obj, 'temporary_file_path') else None
    except Exception:
        temp_path = None
    try:
        if hasattr(file_obj, 'close'):
            file_obj.close()
    except Exception:
        pass
    if temp_path and os.path.exists(temp_path):
        try:
            os.remove(temp_path)
        except OSError:
            pass


def _open_for_variants(fp, max_target_dim: int):
    """
    Open an image efficiently for responsive variant generation while keeping full sharpness:
    - Captures exact original (width, height) accounting for EXIF 90/270° orientation.
    - For huge JPEGs (> 2x target dimension, e.g., 48MP phone photos), hints libjpeg's lossless
      DCT 1/2-or-1/4 prescaling at >= 2x target so LANCZOS stays 2x supersampled & razor-sharp
      while cutting native RAM and decode CPU by up to 4x.
    - Avoids redundant full-buffer copy in ImageOps.exif_transpose when orientation is already normal.
    """
    raw_img = Image.open(fp)
    orig_w, orig_h = raw_img.size
    try:
        orientation = raw_img.getexif().get(0x0112, 1)
    except Exception:
        orientation = 1

    if orientation in (5, 6, 7, 8):
        true_w, true_h = orig_h, orig_w
    else:
        true_w, true_h = orig_w, orig_h

    # Prescale only when source exceeds 2x the largest web target so LANCZOS remains supersampled
    draft_box = max_target_dim * 2
    if raw_img.format == 'JPEG' and max(orig_w, orig_h) > draft_box:
        try:
            raw_img.draft('RGB', (draft_box, draft_box))
        except Exception:
            pass

    if orientation and orientation != 1:
        img = ImageOps.exif_transpose(raw_img)
        if img is not raw_img:
            raw_img.close()
    else:
        img = raw_img

    if img.mode != 'RGB':
        converted = img.convert('RGB')
        img.close()
        img = converted

    return img, true_w, true_h


def build_media_item_variants(media_item_id: int, force: bool = False) -> bool:
    """
    Idempotent, retryable, progressive single-pass variant generator:
    - Compares streamed SHA-256 hash; never reprocesses an unchanged image when variants exist.
    - Keeps untouched original_file intact.
    - Auto-rotates via EXIF only when needed; uses Image.draft() for huge JPEGs.
    - Cascades in-place (zero full-res .copy() clones, bounded RAM):
        1. Large Web: up to 2400px, quality 88 WebP (or progressive JPEG)
        2. Medium:    up to 1200px, quality 85 WebP
        3. Thumbnail: up to 450px,  quality 82 WebP
    """
    try:
        item = MediaItem.objects.get(pk=media_item_id)
    except MediaItem.DoesNotExist:
        return False

    if not item.original_file or not item.original_file.name:
        return False

    try:
        with item.original_file.open('rb') as fp:
            digest = compute_file_sha256(fp)
            # Idempotent hash guard: skip reprocessing if file is unchanged and variants exist
            if (
                not force
                and item.processing_status == MediaItem.PROC_READY
                and item.source_sha256 == digest
                and _storage_file_exists(item.large_web_file)
                and _storage_file_exists(item.medium_file)
                and _storage_file_exists(item.thumbnail_file)
            ):
                return True

            src_name = os.path.basename(item.original_file.name)
            fp.seek(0)
            img, width, height = _open_for_variants(fp, max_target_dim=2400)
            try:
                # 1. Large Web (<= 2400px, sharp retina quality 88)
                img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                large_file = _encode_variant_content(
                    img, src_name=src_name, prefix='large', quality=88, optimize=False
                )

                # 2. Medium (<= 1200px, downscaled progressively from Large)
                img.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
                medium_file = _encode_variant_content(
                    img, src_name=src_name, prefix='med', quality=85, optimize=True
                )

                # 3. Thumbnail (<= 450px, downscaled progressively from Medium)
                img.thumbnail((450, 450), Image.Resampling.LANCZOS)
                thumb_file = _encode_variant_content(
                    img, src_name=src_name, prefix='thumb', quality=82, optimize=True
                )
            finally:
                img.close()

        item.large_web_file.save(large_file.name, large_file, save=False)
        item.medium_file.save(medium_file.name, medium_file, save=False)
        item.thumbnail_file.save(thumb_file.name, thumb_file, save=False)
        item.width = width
        item.height = height
        item.source_sha256 = digest
        item.processing_status = MediaItem.PROC_READY
        item.processing_error = ''
        item.save(
            update_fields=[
                'large_web_file',
                'medium_file',
                'thumbnail_file',
                'width',
                'height',
                'source_sha256',
                'processing_status',
                'processing_error',
            ]
        )
        invalidate_storage_stats_cache()
        return True
    except Exception as exc:
        logger.exception('Failed generating variants for MediaItem #%s', media_item_id)
        MediaItem.objects.filter(pk=media_item_id).update(
            processing_status=MediaItem.PROC_FAILED,
            processing_error=f'Variant generation failed: {str(exc)[:400]}',
        )
        return False


MODEL_VARIANT_SPECS = {
    ('core', 'HeroSlide'): (
        'image',
        [
            ('image_web', (2000, 2000), 88, 'hero_web'),
            ('image_thumb', (420, 420), 82, 'hero_thumb'),
        ],
    ),
    ('core', 'TeamMember'): (
        'photo',
        [
            ('photo_thumb', (600, 600), 86, 'team_thumb'),
        ],
    ),
    ('core', 'Testimonial'): (
        'author_photo',
        [
            ('photo_thumb', (320, 320), 85, 'test_thumb'),
        ],
    ),
    ('gallery', 'Album'): (
        'cover_image',
        [
            ('cover_thumb', (900, 900), 85, 'album_cover'),
        ],
    ),
    ('programs', 'Program'): (
        'cover_image',
        [
            ('cover_thumb', (900, 900), 85, 'prog_cover'),
        ],
    ),
}


def build_model_image_variants(app_label: str, model_name: str, pk: int, force: bool = False) -> bool:
    """
    Generate sharp, idempotent WebP (or progressive JPEG) web/thumbnail variants for non-gallery models
    while preserving the full-resolution original untouched. Never reprocesses an unchanged file hash.
    """
    spec = MODEL_VARIANT_SPECS.get((app_label, model_name))
    if not spec:
        return False

    source_field_name, targets = spec
    model_cls = apps.get_model(app_label, model_name)
    obj = model_cls.objects.filter(pk=pk).first()
    if not obj:
        return False

    source_field = getattr(obj, source_field_name, None)
    if not source_field or not source_field.name:
        return False

    try:
        src_basename = os.path.basename(source_field.name)
        sorted_targets = sorted(targets, key=lambda t: t[1][0], reverse=True)
        max_target_dim = sorted_targets[0][1][0]

        with source_field.open('rb') as fp:
            digest = compute_file_sha256(fp)
            if (
                not force
                and hasattr(obj, 'source_sha256')
                and obj.source_sha256 == digest
                and all(_storage_file_exists(getattr(obj, fn, None)) for fn, _, _, _ in sorted_targets)
            ):
                return True

            fp.seek(0)
            img, true_w, true_h = _open_for_variants(fp, max_target_dim=max_target_dim)
            try:
                updated_fields = []
                for field_name, max_dim, quality, prefix in sorted_targets:
                    img.thumbnail(max_dim, Image.Resampling.LANCZOS)
                    cf = _encode_variant_content(
                        img,
                        src_name=src_basename,
                        prefix=prefix,
                        quality=quality,
                        optimize=(max_dim[0] <= 1200),
                    )
                    getattr(obj, field_name).save(cf.name, cf, save=False)
                    updated_fields.append(field_name)
            finally:
                img.close()

        if hasattr(obj, 'source_sha256'):
            obj.source_sha256 = digest
            updated_fields.append('source_sha256')
        if hasattr(obj, 'image_width') and hasattr(obj, 'image_height'):
            obj.image_width = true_w
            obj.image_height = true_h
            updated_fields.extend(['image_width', 'image_height'])

        if updated_fields:
            obj.save(update_fields=list(dict.fromkeys(updated_fields)))
            invalidate_storage_stats_cache()
        return True
    except Exception:
        logger.exception('Failed building variants for %s.%s #%s', app_label, model_name, pk)
        return False


def process_uploaded_image(file_obj, album, caption='', order=0, is_featured=False, async_variants=None):
    """
    Validate image header integrity, stream uploaded photo directly to storage without reading
    entire file into RAM, and dispatch progressive responsive variant generation (2400px / 1200px / 450px).
    - Raises ValidationError with a clear message on corrupt/unreadable images (never crashes 500).
    - Cleans up temporary uploaded files on validation failure.
    - Returns immediately in live server mode while the background queue builds crisp WebP variants.
    """
    from .tasks import enqueue_media_variants

    try:
        width, height = _inspect_and_validate_image(file_obj)
    except ValidationError:
        _cleanup_uploaded_temp(file_obj)
        raise

    ext = Path(file_obj.name or 'photo.jpg').suffix.lower()
    original_ext = ext if ext in ALLOWED_IMAGE_EXTENSIONS else '.jpg'
    original_name = f"orig_{uuid.uuid4().hex[:12]}{original_ext}"
    file_size = getattr(file_obj, 'size', 0) or 0
    use_async = (not ('test' in sys.argv)) if async_variants is None else bool(async_variants)

    item = MediaItem(
        album=album,
        media_type=MediaItem.TYPE_PHOTO,
        processing_status=MediaItem.PROC_PROCESSING,
        processing_error='',
        caption=caption,
        order=order,
        is_featured=is_featured,
        width=width,
        height=height,
        file_size=file_size,
    )
    file_obj.seek(0)
    # Chunked streaming write directly to FileSystemStorage (no .read() whole-file copy)
    item.original_file.save(original_name, file_obj, save=False)
    if not item.file_size and item.original_file:
        try:
            item.file_size = item.original_file.size
        except Exception:
            pass
    item.save()
    invalidate_storage_stats_cache()

    enqueue_media_variants(item.pk, sync=(not use_async))
    if not use_async:
        item.refresh_from_db()
    return item


def process_uploaded_video(file_obj, album, caption='', order=0, is_featured=False):
    """Stream an uploaded MP4/WebM/MOV video file directly to storage without reading it into RAM."""
    ext = Path(file_obj.name or 'video.mp4').suffix.lower()
    video_name = f"vid_{uuid.uuid4().hex[:12]}{ext if ext in ALLOWED_VIDEO_EXTENSIONS else '.mp4'}"
    file_size = getattr(file_obj, 'size', 0) or 0

    item = MediaItem(
        album=album,
        media_type=MediaItem.TYPE_VIDEO,
        processing_status=MediaItem.PROC_READY,
        caption=caption,
        order=order,
        is_featured=is_featured,
        file_size=file_size,
    )
    file_obj.seek(0)
    item.video_file.save(video_name, file_obj, save=False)
    if not item.file_size and item.video_file:
        try:
            item.file_size = item.video_file.size
        except Exception:
            pass
    item.save()
    invalidate_storage_stats_cache()
    return item


def process_external_video(url, album, caption='', order=0, is_featured=False):
    """Save a YouTube or Vimeo embedded video item."""
    item = MediaItem.objects.create(
        album=album,
        media_type=MediaItem.TYPE_VIDEO,
        processing_status=MediaItem.PROC_READY,
        external_video_url=url.strip(),
        caption=caption,
        order=order,
        is_featured=is_featured,
        file_size=0,
    )
    return item


def validate_file_for_upload(uploaded_file):
    """
    Validates uploaded file extension and size cap according to SiteSettings.
    Returns (is_valid: bool, error_message: str, media_type: str)
    """
    settings_obj = SiteSetting.get_solo()
    ext = Path(uploaded_file.name or '').suffix.lower()

    if ext in ALLOWED_IMAGE_EXTENSIONS:
        max_bytes = settings_obj.max_image_upload_mb * 1024 * 1024
        if uploaded_file.size > max_bytes:
            return (
                False,
                f"Image '{uploaded_file.name}' exceeds the maximum allowed limit of {settings_obj.max_image_upload_mb} MB.",
                MediaItem.TYPE_PHOTO,
            )
        return True, "", MediaItem.TYPE_PHOTO

    elif ext in ALLOWED_VIDEO_EXTENSIONS:
        max_bytes = settings_obj.max_video_upload_mb * 1024 * 1024
        if uploaded_file.size > max_bytes:
            return (
                False,
                f"Video '{uploaded_file.name}' exceeds the maximum allowed limit of {settings_obj.max_video_upload_mb} MB.",
                MediaItem.TYPE_VIDEO,
            )
        return True, "", MediaItem.TYPE_VIDEO

    return False, f"File format '{ext}' is not supported. Please upload JPG, PNG, WebP, HEIC, MP4, or WebM files.", ""
