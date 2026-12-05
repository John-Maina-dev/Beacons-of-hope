import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from celery import shared_task
from django.conf import settings
from django.db import close_old_connections, connection, transaction

logger = logging.getLogger(__name__)

# Single-worker local media pool bounds native Pillow RAM and avoids SQLite lock storms
# when Redis/Celery isn't running locally.
_media_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='boh_media_worker')


def _run_media_job_with_clean_db(fn, *args, **kwargs):
    close_old_connections()
    try:
        return fn(*args, **kwargs)
    except Exception:
        logger.exception('Background media optimization job failed: %s(%s)', fn.__name__, args)
        return False
    finally:
        if threading.current_thread() is not threading.main_thread():
            try:
                connection.close()
            except Exception:
                pass


@shared_task(bind=True, max_retries=2, default_retry_delay=15)
def generate_media_variants_task(self, media_item_id: int, force: bool = False):
    """Generate crisp large/medium/thumbnail variants for an uploaded gallery MediaItem."""
    from .services import build_media_item_variants
    return build_media_item_variants(media_item_id, force=force)


@shared_task(bind=True, max_retries=2, default_retry_delay=15)
def generate_model_image_variants_task(self, app_label: str, model_name: str, pk: int, force: bool = False):
    """Generate crisp web/thumbnail variants for HeroSlide, TeamMember, Testimonial, Album, or Program."""
    from .services import build_model_image_variants
    return build_model_image_variants(app_label, model_name, pk, force=force)


def _should_use_celery() -> bool:
    return bool(getattr(settings, 'CELERY_BROKER_URL', '')) and not bool(
        getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', True)
    )


def enqueue_media_variants(media_item_id: int, *, sync: bool | None = None, force: bool = False):
    """
    Dispatch responsive image variant generation for a MediaItem:
    - Uses Celery worker when CELERY_BROKER_URL is configured and eager mode is off.
    - Runs synchronously during `manage.py test` or on Vercel serverless (when no Celery worker
      exists) so background threads are never frozen mid-job.
    - Otherwise schedules on the dedicated single-worker background executor strictly AFTER DB commit.
    """
    from .services import build_media_item_variants

    is_serverless_sync = bool(getattr(settings, 'IS_VERCEL', False)) and not _should_use_celery()
    if sync is None:
        sync = ('test' in sys.argv) or is_serverless_sync

    if sync:
        return build_media_item_variants(media_item_id, force=force)

    if _should_use_celery():
        transaction.on_commit(lambda: generate_media_variants_task.delay(media_item_id, force=force))
        return True

    transaction.on_commit(
        lambda: _media_executor.submit(_run_media_job_with_clean_db, build_media_item_variants, media_item_id, force)
    )
    return True


def enqueue_model_image_variants(app_label: str, model_name: str, pk: int, *, sync: bool | None = None, force: bool = False):
    """Dispatch web/thumb generation for HeroSlide, TeamMember, Testimonial, Album, or Program."""
    from .services import build_model_image_variants

    is_serverless_sync = bool(getattr(settings, 'IS_VERCEL', False)) and not _should_use_celery()
    if sync is None:
        sync = ('test' in sys.argv) or is_serverless_sync

    if sync:
        return build_model_image_variants(app_label, model_name, pk, force=force)

    if _should_use_celery():
        transaction.on_commit(lambda: generate_model_image_variants_task.delay(app_label, model_name, pk, force=force))
        return True

    transaction.on_commit(
        lambda: _media_executor.submit(
            _run_media_job_with_clean_db, build_model_image_variants, app_label, model_name, pk, force
        )
    )
    return True
