import html
from html.parser import HTMLParser
import re

try:
    import bleach
except ImportError:
    bleach = None


ALLOWED_RICH_TAGS = [
    'p',
    'br',
    'strong',
    'b',
    'em',
    'i',
    'u',
    'h2',
    'h3',
    'h4',
    'ul',
    'ol',
    'li',
    'blockquote',
    'a',
    'img',
    'figure',
    'figcaption',
    'table',
    'thead',
    'tbody',
    'tr',
    'th',
    'td',
    'div',
    'span',
    'hr',
]

VOID_TAGS = {'br', 'img', 'hr'}

ALLOWED_RICH_ATTRIBUTES = {
    'a': ['href', 'title', 'target', 'rel', 'class'],
    'img': ['src', 'alt', 'title', 'width', 'height', 'loading', 'class'],
    'figure': ['class'],
    'figcaption': ['class'],
    'div': ['class', 'data-video-embed'],
    'span': ['class'],
    'table': ['class'],
    'th': ['scope', 'colspan', 'rowspan'],
    'td': ['colspan', 'rowspan'],
}

ALLOWED_PROTOCOLS = ('http://', 'https://', 'mailto:', 'tel:', '/')

# Matches raw HTML tag patterns that may have been entity-escaped (e.g. &lt;p&gt; or &lt;strong&gt;)
ESCAPED_TAG_RE = re.compile(
    r'&lt;(/?(?:p|br|strong|b|em|i|u|h[1-6]|ul|ol|li|blockquote|a|img|div|span|table|tr|td|th)\b[^&]*?)&gt;',
    re.IGNORECASE,
)
HTML_TAG_CHECK_RE = re.compile(
    r'<(?:p|br|strong|b|em|i|u|h[1-6]|ul|ol|li|blockquote|a|img|figure|table|div)\b',
    re.IGNORECASE,
)


class _SafeHTMLSanitizer(HTMLParser):
    """Allow-list HTML sanitizer used when bleach is not installed."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out = []
        self._allowed_tags = set(ALLOWED_RICH_TAGS)

    def _filter_attrs(self, tag: str, attrs):
        allowed = set(ALLOWED_RICH_ATTRIBUTES.get(tag, []))
        clean_attrs = []
        for k, v in attrs:
            if not k:
                continue
            k_low = k.lower()
            if k_low.startswith('on') or k_low not in allowed:
                continue
            val = (v or '').strip()
            if k_low in ('href', 'src'):
                val_low = val.lower()
                if val_low.startswith('javascript:') or val_low.startswith('data:text/html'):
                    continue
                if ':' in val_low and not val_low.startswith(ALLOWED_PROTOCOLS):
                    continue
            clean_attrs.append(f'{k_low}="{html.escape(val, quote=True)}"')
        return (' ' + ' '.join(clean_attrs)) if clean_attrs else ''

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in self._allowed_tags:
            attr_str = self._filter_attrs(t, attrs)
            self.out.append(f'<{t}{attr_str}>')

    def handle_startendtag(self, tag, attrs):
        t = tag.lower()
        if t in self._allowed_tags:
            attr_str = self._filter_attrs(t, attrs)
            if t in VOID_TAGS:
                self.out.append(f'<{t}{attr_str}>')
            else:
                self.out.append(f'<{t}{attr_str}></{t}>')

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in self._allowed_tags and t not in VOID_TAGS:
            self.out.append(f'</{t}>')

    def handle_data(self, data):
        self.out.append(html.escape(data, quote=False))

    def handle_entityref(self, name):
        self.out.append(f'&{name};')

    def handle_charref(self, name):
        self.out.append(f'&#{name};')


def sanitize_rich_text(value: str) -> str:
    """
    Sanitize rich-text content into clean, safe HTML with zero scripts, zero inline Word/Docs styles,
    and zero double-escaped raw tags (`&lt;p&gt;` -> `<p>`).
    """
    if not value:
        return ''

    text = str(value).strip()
    if not text:
        return ''

    # 1. Remove dangerous <script> and <style> blocks with their inner contents before tag stripping
    text = re.sub(
        r'<\s*(script|style|iframe|object|embed)\b[^>]*>.*?<\s*/\s*\1\s*>',
        '',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # 2. If content has entity-escaped formatting tags (e.g., &lt;p&gt; or &lt;strong&gt;), unescape them
    # so visitors never see literal <p> or <strong> tags on the page.
    for _ in range(2):
        if ESCAPED_TAG_RE.search(text):
            text = html.unescape(text)
            text = re.sub(
                r'<\s*(script|style|iframe|object|embed)\b[^>]*>.*?<\s*/\s*\1\s*>',
                '',
                text,
                flags=re.IGNORECASE | re.DOTALL,
            )

    # 3. Strip Microsoft Word / Google Docs / WhatsApp comments and XML tags
    text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
    text = re.sub(r'</?(?:o|w|m|v):[^>]*>', '', text, flags=re.IGNORECASE)

    # 4. If plain text with newlines and no HTML block tags at all, wrap paragraphs cleanly
    if not HTML_TAG_CHECK_RE.search(text):
        paragraphs = [p.strip() for p in re.split(r'\r?\n\s*\r?\n', text) if p.strip()]
        if len(paragraphs) > 1:
            text = ''.join(f'<p>{p.replace(chr(10), "<br>")}</p>' for p in paragraphs)
        elif '\n' in text:
            text = f'<p>{text.replace(chr(10), "<br>")}</p>'
        else:
            text = f'<p>{text}</p>'

    # 5. Sanitize allow-list (strips all `style=`, `on*=`, and unknown tags)
    if bleach is not None:
        cleaned = bleach.clean(
            text,
            tags=ALLOWED_RICH_TAGS,
            attributes=ALLOWED_RICH_ATTRIBUTES,
            protocols=['http', 'https', 'mailto', 'tel'],
            strip=True,
        )
    else:
        parser = _SafeHTMLSanitizer()
        parser.feed(text)
        parser.close()
        cleaned = ''.join(parser.out)

    # 6. Normalize empty paragraphs
    cleaned = re.sub(r'<p>\s*(?:&nbsp;|\s)*\s*</p>', '', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()
