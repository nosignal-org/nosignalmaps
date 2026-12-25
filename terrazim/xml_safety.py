"""Safe XML parsing helpers preventing XXE, DTD retrieval, and billion-laughs entity expansion."""

from __future__ import annotations

from pathlib import Path
import re
import xml.etree.ElementTree as ET

try:
    import defusedxml.ElementTree as _DEFUSED_ET  # type: ignore[import-not-found]
except ImportError:
    _DEFUSED_ET = None

DEFAULT_MAX_XML_BYTES: int = 32 * 1024 * 1024  # 32 MiB
_FORBIDDEN_DTD_RE = re.compile(
    r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)\b",
    re.IGNORECASE,
)


def _decode_and_guard_xml(raw: str | bytes, *, max_bytes: int) -> bytes:
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if isinstance(raw, str):
        raw_bytes = raw.encode("utf-8")
        text_view = raw
    else:
        raw_bytes = bytes(raw)
        if len(raw_bytes) > max_bytes:
            raise ValueError(f"XML payload exceeds max_bytes={max_bytes} ({len(raw_bytes)} bytes)")
        # Handle UTF-16 BOM or standard UTF-8/ASCII
        if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            text_view = raw_bytes.decode("utf-16", errors="replace")
        else:
            text_view = raw_bytes.decode("utf-8", errors="replace")

    if len(raw_bytes) > max_bytes:
        raise ValueError(f"XML payload exceeds max_bytes={max_bytes} ({len(raw_bytes)} bytes)")

    if _FORBIDDEN_DTD_RE.search(text_view):
        raise ValueError("Forbidden XML DTD / ENTITY declaration rejected")

    return raw_bytes


def safe_xml_fromstring(
    data: str | bytes,
    *,
    max_bytes: int = DEFAULT_MAX_XML_BYTES,
) -> ET.Element:
    """Parse XML text/bytes while blocking DTD/ENTITY declarations and oversized inputs."""
    raw_bytes = _decode_and_guard_xml(data, max_bytes=max_bytes)
    if _DEFUSED_ET is not None:
        return _DEFUSED_ET.fromstring(raw_bytes)
    return ET.fromstring(raw_bytes)


def safe_xml_parse(
    source: Path | str,
    *,
    max_bytes: int = DEFAULT_MAX_XML_BYTES,
) -> ET.ElementTree:
    """Parse an XML file on disk while blocking DTD/ENTITY declarations and oversized inputs."""
    path = Path(source)
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"XML file {path.name!r} exceeds max_bytes={max_bytes} ({size} bytes)")
    raw_bytes = path.read_bytes()
    root = safe_xml_fromstring(raw_bytes, max_bytes=max_bytes)
    return ET.ElementTree(root)
