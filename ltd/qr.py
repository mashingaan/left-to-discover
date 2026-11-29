"""Payment QR rendering.

QR images are an optional convenience: the address is always shown as text with a
copy control, so a deployment without the optional ``segno`` dependency still
takes payments correctly. A missing encoder is reported, never faked.
"""


def available():
    try:
        import segno  # noqa: F401
    except ImportError:
        return False
    return True


def svg(text, scale=4):
    """Return an inline SVG QR for ``text``, or None when no encoder is installed."""
    try:
        import segno
    except ImportError:
        return None
    try:
        return segno.make(text, error="m").svg_inline(scale=scale, border=2, omitsize=True)
    except Exception:
        return None
