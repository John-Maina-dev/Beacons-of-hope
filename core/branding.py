import io
import os
import uuid
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps


ALLOWED_LOGO_EXTENSIONS = {'.png', '.svg', '.webp', '.jpg', '.jpeg'}
ALLOWED_FAVICON_EXTENSIONS = {'.png', '.svg', '.webp', '.jpg', '.jpeg', '.ico'}
MAX_LOGO_MB = 10


def validate_and_optimize_logo(uploaded_file, is_favicon: bool = False):
    """
    Validate an uploaded logo or favicon file type & size, and optimize raster images
    while preserving transparency (PNG/WebP) or vector fidelity (SVG).
    Returns a clean Django File ready to assign to `SiteSetting.logo_light`, `logo_dark`, or `favicon`.
    """
    if not uploaded_file:
        return None

    name = getattr(uploaded_file, 'name', 'logo.png') or 'logo.png'
    ext = os.path.splitext(name)[1].lower()
    allowed = ALLOWED_FAVICON_EXTENSIONS if is_favicon else ALLOWED_LOGO_EXTENSIONS
    if ext not in allowed:
        allowed_list = ', '.join(sorted(e.upper().lstrip('.') for e in allowed))
        raise ValidationError(
            f'Unsupported file type "{ext or "unknown"}". Please upload a valid {allowed_list} file.'
        )

    size_bytes = getattr(uploaded_file, 'size', 0) or 0
    if size_bytes > MAX_LOGO_MB * 1024 * 1024:
        raise ValidationError(
            f'Logo file is too large ({size_bytes / (1024 * 1024):.1f} MB). Maximum size is {MAX_LOGO_MB} MB.'
        )

    # SVG / ICO small-file validation
    if ext == '.svg':
        uploaded_file.seek(0)
        raw_bytes = uploaded_file.read()
        uploaded_file.seek(0)
        text_head = raw_bytes[:4096].decode('utf-8', errors='ignore').lower()
        if '<svg' not in text_head:
            raise ValidationError('The uploaded .svg file does not contain valid SVG vector markup.')
        full_svg = raw_bytes.decode('utf-8', errors='ignore')
        if '<script' in full_svg.lower() or 'onload=' in full_svg.lower() or 'onerror=' in full_svg.lower():
            raise ValidationError('SVG files containing embedded scripts are not allowed for security.')
        clean_name = f"{'favicon' if is_favicon else 'logo'}_{uuid.uuid4().hex[:8]}.svg"
        return ContentFile(raw_bytes, name=clean_name)

    if ext == '.ico':
        uploaded_file.seek(0)
        raw_bytes = uploaded_file.read()
        uploaded_file.seek(0)
        clean_name = f"favicon_{uuid.uuid4().hex[:8]}.ico"
        return ContentFile(raw_bytes, name=clean_name)

    # Single-pass Pillow decode directly from uploaded file stream (avoids double open + raw_bytes RAM copy)
    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as raw_img:
            raw_img.load()
            img = ImageOps.exif_transpose(raw_img)
            if img is not raw_img:
                raw_img.close()
    except Exception as exc:
        raise ValidationError('The uploaded file is not a valid image.') from exc

    max_dim = (128, 128) if is_favicon else (600, 240)
    img.thumbnail(max_dim, Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    has_alpha = img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info)
    if has_alpha:
        img = img.convert('RGBA')
        out_ext = '.png' if ext != '.webp' else '.webp'
        fmt = 'PNG' if out_ext == '.png' else 'WEBP'
        img.save(buf, format=fmt, optimize=True)
    else:
        img = img.convert('RGB')
        if ext in ('.jpg', '.jpeg'):
            out_ext = '.jpg'
            img.save(buf, format='JPEG', quality=90, optimize=True)
        elif ext == '.webp':
            out_ext = '.webp'
            img.save(buf, format='WEBP', quality=90, optimize=True)
        else:
            out_ext = '.png'
            img.save(buf, format='PNG', optimize=True)

    clean_name = f"{'favicon' if is_favicon else 'logo'}_{uuid.uuid4().hex[:8]}{out_ext}"
    return ContentFile(buf.getvalue(), name=clean_name)


def process_inline_editor_image(uploaded_file, max_mb: int = 15):
    """
    Validate and optimize an image dragged or uploaded into the plain-English rich-text editor.
    Returns (ContentFile, width, height).
    """
    if not uploaded_file:
        raise ValidationError('No image file received.')

    name = getattr(uploaded_file, 'name', 'photo.jpg') or 'photo.jpg'
    ext = os.path.splitext(name)[1].lower()
    if ext not in {'.png', '.webp', '.jpg', '.jpeg', '.gif'}:
        raise ValidationError('Please choose a valid photo (JPG, PNG, WebP, or GIF).')

    size_bytes = getattr(uploaded_file, 'size', 0) or 0
    if size_bytes > max_mb * 1024 * 1024:
        raise ValidationError(f'Photo is too large. Please upload a photo under {max_mb} MB.')

    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as raw_img:
            raw_img.load()
            img = ImageOps.exif_transpose(raw_img)
            if img is not raw_img:
                raw_img.close()
    except Exception as exc:
        raise ValidationError('The selected file is not a valid image.') from exc

    img.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
    width, height = img.size
    buf = io.BytesIO()
    if img.mode in ('RGBA', 'LA'):
        if img.mode != 'RGBA':
            img = img.convert('RGBA')
        out_ext = '.png'
        img.save(buf, format='PNG', optimize=True)
    else:
        if img.mode != 'RGB':
            img = img.convert('RGB')
        out_ext = '.jpg'
        img.save(buf, format='JPEG', quality=85, progressive=True, optimize=True)
    img.close()

    clean_name = f"story_photo_{uuid.uuid4().hex[:10]}{out_ext}"
    return ContentFile(buf.getvalue(), name=clean_name), width, height

