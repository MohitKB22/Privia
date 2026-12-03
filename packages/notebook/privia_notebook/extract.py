"""Turn a document into plain text, keeping page boundaries where they exist.

Supported: PDF (text layer, via pypdf), Word ``.docx`` (read with the standard
library), plain text, Markdown and HTML. Everything here treats the input as
hostile: sizes are capped before anything is decompressed or parsed, DOCX XML
with a DTD is refused (no entity expansion), and nothing in a document is ever
executed or followed.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import NoReturn

# XML is only ever parsed through _parse_xml, which refuses DTDs and entities.
from xml.etree import ElementTree  # nosec B405
from xml.parsers import expat  # nosec B407

from privia_integrations.browser.extract import extract_text
from privia_shared.errors import BadRequestError

#: Longest text kept from one source. Beyond this the rest is dropped and the
#: source is marked as truncated.
MAX_TEXT_CHARS = 2_000_000
MAX_PDF_PAGES = 2_000
#: Largest uncompressed XML part read from a .docx.
MAX_DOCX_XML_BYTES = 40 * 1024 * 1024

SUPPORTED = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".text": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
}
UNSUPPORTED_MESSAGE = (
    "PRIVIA reads PDF, Word (.docx), text, Markdown and HTML files. "
    "Paste other text as a text source."
)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DC = "{http://purl.org/dc/elements/1.1/}"


@dataclass
class Extracted:
    title: str
    text: str
    media_type: str
    #: Character offset at which each page starts (page n is index n-1).
    page_starts: list[int] = field(default_factory=list)
    truncated: bool = False

    @property
    def pages(self) -> int | None:
        return len(self.page_starts) or None


def media_type_for(filename: str, data: bytes) -> str:
    """Decide what a file is, preferring its content over its name."""
    if data[:5] == b"%PDF-":
        return SUPPORTED[".pdf"]
    if data[:4] == b"PK\x03\x04":
        return SUPPORTED[".docx"]
    suffix = PurePath(filename).suffix.lower()
    if suffix in SUPPORTED and suffix not in (".pdf", ".docx"):
        return SUPPORTED[suffix]
    raise BadRequestError(UNSUPPORTED_MESSAGE, details={"file": PurePath(filename).name})


def extract(data: bytes, filename: str) -> Extracted:
    media_type = media_type_for(filename, data)
    fallback_title = PurePath(filename).stem or "Untitled"
    if media_type == SUPPORTED[".pdf"]:
        result = _pdf(data, fallback_title)
    elif media_type == SUPPORTED[".docx"]:
        result = _docx(data, fallback_title)
    elif media_type == "text/html":
        title, text, _links = extract_text(decode_text(data))
        result = Extracted(title=title or fallback_title, text=text, media_type=media_type)
    else:
        text = decode_text(data)
        result = Extracted(
            title=_markdown_title(text) or fallback_title, text=text, media_type=media_type
        )
    return finish(result)


def from_text(text: str, title: str, media_type: str = "text/plain") -> Extracted:
    return finish(Extracted(title=title, text=text, media_type=media_type))


def finish(result: Extracted) -> Extracted:
    """Normalise whitespace, cap the length and refuse an empty result."""
    text = result.text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t\f\v]+\n", "\n", text)
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        result.truncated = True
    result.text = text
    result.page_starts = [min(p, len(text)) for p in result.page_starts]
    if not text.strip():
        raise BadRequestError(
            "No readable text was found. If this is a scanned PDF, it has no text layer and "
            "PRIVIA cannot read it yet."
        )
    result.title = re.sub(r"\s+", " ", result.title).strip()[:200] or "Untitled"
    return result


def decode_text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if b"\x00" in data[:4096]:
        raise BadRequestError("That file looks binary, not text. " + UNSUPPORTED_MESSAGE)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _markdown_title(text: str) -> str:
    match = re.search(r"^#\s+(.+)$", text[:4000], re.MULTILINE)
    return match.group(1).strip() if match else ""


# --- PDF ----------------------------------------------------------------------


def _pdf(data: bytes, fallback_title: str) -> Extracted:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise BadRequestError("This PDF is password-protected. Remove the password first.")
        parts: list[str] = []
        page_starts: list[int] = []
        offset = 0
        for index, page in enumerate(reader.pages):
            if index >= MAX_PDF_PAGES:
                break
            page_text = (page.extract_text() or "").strip()
            page_starts.append(offset)
            chunk = page_text + "\n\n"
            parts.append(chunk)
            offset += len(chunk)
            if offset > MAX_TEXT_CHARS:
                break
        title = ""
        try:
            meta = reader.metadata
            title = str(meta.title) if meta and meta.title else ""
        except Exception:  # metadata is optional and often malformed
            title = ""
    except BadRequestError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise BadRequestError(
            "PRIVIA could not read this PDF. It may be damaged.",
            details={"reason": type(exc).__name__},
        ) from exc
    return Extracted(
        title=title or fallback_title,
        text="".join(parts),
        media_type=SUPPORTED[".pdf"],
        page_starts=page_starts,
        truncated=len(reader.pages) > MAX_PDF_PAGES,
    )


# --- DOCX ---------------------------------------------------------------------


def _read_part(archive: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_DOCX_XML_BYTES:
        raise BadRequestError("This Word document is too large to read.")
    with archive.open(info) as handle:
        data = handle.read(MAX_DOCX_XML_BYTES + 1)
    if len(data) > MAX_DOCX_XML_BYTES:
        raise BadRequestError("This Word document is too large to read.")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        # Word never writes a DTD. One here can only be an entity-expansion trick.
        raise BadRequestError("This Word document contains XML PRIVIA will not parse.")
    return data


def _refuse_dtd(*_args: object) -> NoReturn:
    raise BadRequestError("This Word document contains XML PRIVIA will not parse.")


def _qualified(name: str) -> str:
    """Expat reports ``uri}local``; ElementTree expects ``{uri}local``."""
    if "}" in name:
        uri, local = name.rsplit("}", 1)
        return f"{{{uri}}}{local}"
    return name


def _parse_xml(data: bytes) -> ElementTree.Element:
    """Parse XML with every DTD and entity hook set to refuse.

    This is the defence defusedxml applies, done directly on expat: no document
    type declaration, no entity declarations and no external entities are
    accepted, so no entity is ever expanded, whatever the encoding. The byte
    check in :func:`_read_part` is only a fast path.
    """
    builder = ElementTree.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _refuse_dtd
    parser.EntityDeclHandler = _refuse_dtd
    parser.UnparsedEntityDeclHandler = _refuse_dtd
    parser.ExternalEntityRefHandler = _refuse_dtd
    parser.StartElementHandler = lambda name, attrs: builder.start(
        _qualified(name), {_qualified(k): v for k, v in attrs.items()}
    )
    parser.EndElementHandler = lambda name: builder.end(_qualified(name))
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise ElementTree.ParseError(str(exc)) from exc
    return builder.close()


def _docx(data: bytes, fallback_title: str) -> Extracted:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            body_xml = _read_part(archive, "word/document.xml")
            if body_xml is None:
                raise BadRequestError(
                    "This is a zip file, not a Word document. " + UNSUPPORTED_MESSAGE
                )
            core_xml = _read_part(archive, "docProps/core.xml")
        root = _parse_xml(body_xml)
    except BadRequestError:
        raise
    except (zipfile.BadZipFile, ElementTree.ParseError, OSError, RuntimeError) as exc:
        raise BadRequestError(
            "PRIVIA could not read this Word document. It may be damaged.",
            details={"reason": type(exc).__name__},
        ) from exc

    body = root.find(f"{_W}body")
    lines: list[str] = []
    for element in list(body) if body is not None else []:
        if element.tag == f"{_W}p":
            line = _paragraph(element)
            if line:
                lines.append(line)
        elif element.tag == f"{_W}tbl":
            for row in element.iter(f"{_W}tr"):
                cells = [
                    " ".join(filter(None, (_paragraph(p) for p in cell.iter(f"{_W}p"))))
                    for cell in row.iter(f"{_W}tc")
                ]
                if any(cells):
                    lines.append(" | ".join(cells))
    title = ""
    if core_xml:
        try:
            node = _parse_xml(core_xml).find(f"{_DC}title")
            title = (node.text or "").strip() if node is not None else ""
        except (ElementTree.ParseError, BadRequestError):
            title = ""
    return Extracted(
        title=title or fallback_title,
        text="\n\n".join(lines),
        media_type=SUPPORTED[".docx"],
    )


def _paragraph(paragraph: ElementTree.Element) -> str:
    pieces: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{_W}t" and node.text:
            pieces.append(node.text)
        elif node.tag == f"{_W}tab":
            pieces.append("\t")
        elif node.tag in (f"{_W}br", f"{_W}cr"):
            pieces.append("\n")
    text = "".join(pieces).strip()
    if not text:
        return ""
    style = paragraph.find(f"{_W}pPr/{_W}pStyle")
    value = style.get(f"{_W}val", "") if style is not None else ""
    match = re.match(r"(?i)^(heading|title)\s*(\d)?$", value)
    if match:
        level = int(match.group(2) or 1) if match.group(1).lower() == "heading" else 1
        return f"{'#' * min(level, 6)} {text}"
    return text
