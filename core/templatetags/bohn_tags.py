import logging

from django import template
from django.urls import NoReverseMatch, reverse
from django.utils.safestring import mark_safe

from core.sanitizer import sanitize_rich_text

logger = logging.getLogger(__name__)
register = template.Library()


@register.filter(name='rich_html')
def rich_html(value):
    """
    Render rich-text content safely as clean HTML without ever exposing raw `<p>` or `<strong>` tags
    or unsafe scripts/styles.
    """
    if not value:
        return ''
    return mark_safe(sanitize_rich_text(value))


@register.simple_tag
def safe_url(viewname, *args, **kwargs):
    """
    Resolve a named URL safely without crashing the enclosing template if an optional route
    is missing or renamed. Returns an empty string on NoReverseMatch and logs a warning.
    """
    if not viewname:
        return ''
    try:
        return reverse(viewname, args=args or None, kwargs=kwargs or None)
    except NoReverseMatch:
        logger.warning('safe_url could not resolve viewname=%r args=%r kwargs=%r', viewname, args, kwargs)
        return ''

