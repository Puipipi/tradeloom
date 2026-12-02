"""Render a catalog preview without clickable or remote resources."""
from base64 import b64decode
from binascii import Error as Base64Error

from django.utils.html import format_html
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

from workbench.delivery.storage import DeliveryStorageError, image_mime_type


_RASTER_FILENAMES = {"data:image/png": "preview.png", "data:image/jpeg": "preview.jpg"}
_MAX_RASTER_BYTES = 5 * 1024 * 1024
_MAX_BASE64_LENGTH = 4 * ((_MAX_RASTER_BYTES + 2) // 3)


def _render_image(renderer, tokens, index, options, env):
    token = tokens[index]
    alt = renderer.renderInlineAsText(token.children or [], options, env)
    source = token.attrGet("src") or ""
    mime, separator, encoded = source.partition(";base64,")
    filename = _RASTER_FILENAMES.get(mime)
    if separator and filename and 0 < len(encoded) <= _MAX_BASE64_LENGTH:
        try:
            content = b64decode(encoded, validate=True)
            if len(content) <= _MAX_RASTER_BYTES:
                image_mime_type(filename, content)
                return format_html('<img src="{}" alt="{}">', source, alt)
        except (Base64Error, DeliveryStorageError):
            pass
    return format_html("{}", alt)


_PARSER = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
_PARSER.add_render_rule("link_open", lambda *_: "")
_PARSER.add_render_rule("link_close", lambda *_: "")
_PARSER.add_render_rule("image", _render_image)


def render_catalog_markdown(source):
    # The parser escapes raw HTML. Custom link/image rules govern all URL attributes.
    return mark_safe(_PARSER.render(source))
