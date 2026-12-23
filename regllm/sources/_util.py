"""Helpers shared by the source adapters (standard library only)."""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from regllm.errors import SourceError

Clock = Callable[[], datetime]

_WS = re.compile(r"[ \t\r\f\v\u00a0\u2002-\u200a]+")
_DOCTYPE = re.compile(rb"<!DOCTYPE[^>\[]*(\[[^\]]*\])?\s*>", re.IGNORECASE)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_date(clock: Clock) -> str:
    return clock().astimezone(timezone.utc).date().isoformat()


def nfc(text: str) -> str:
    """Unicode NFC form, so the same words always hash and compare the same."""
    return unicodedata.normalize("NFC", text)


def clean(text: str) -> str:
    """Collapse runs of spaces (not newlines), trim, and normalise to NFC."""
    return nfc(_WS.sub(" ", text).strip())


_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,;:.)])")


def tidy(text: str) -> str:
    """Collapse all whitespace and drop spaces left before punctuation by markup."""
    return _SPACE_BEFORE_PUNCT.sub(r"\1", " ".join(text.split()))


def local_name(tag: object) -> str:
    """Element tag without its XML namespace."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_xml(data: bytes, where: str) -> ET.Element:
    """Parse XML, dropping any DOCTYPE so no external DTD or entity is used."""
    try:
        return ET.fromstring(_DOCTYPE.sub(b"", data, count=1))
    except ET.ParseError as exc:
        raise SourceError(f"{where}: could not parse XML ({exc})") from exc


def user_files(path: str | Path, suffixes: tuple[str, ...]) -> list[Path]:
    """Files under ``path`` (a file or a directory) with one of ``suffixes``."""
    root = Path(path)
    if root.is_file():
        return [root]
    if not root.is_dir():
        raise SourceError(f"path not found: {root}")
    files = [
        p
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix.lower() in suffixes and not p.name.startswith(".")
    ]
    if not files:
        raise SourceError(f"no {'/'.join(suffixes)} files found under {root}")
    return files


# --------------------------------------------------------------------- HTML -> text

_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "tr",
    "table",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "dt",
    "dd",
    "blockquote",
    "pre",
    "hr",
}
_SKIP_TAGS = {"script", "style", "head", "noscript", "template"}
_VOID_TAGS = {"br", "img", "hr", "input", "meta", "link", "col", "area", "base", "wbr"}


#: Struck-out text: superseded wording that consolidated texts (Planalto, the
#: Banco Central do Brasil) keep on the page next to the current wording.
STRUCK_TAGS = frozenset({"s", "strike", "del"})


class _TextExtractor(HTMLParser):
    def __init__(self, drop: frozenset[str] = frozenset(), wrap: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.drop = drop
        self.wrap = wrap
        #: Open elements whose content is dropped: [tag, nested same-tag count].
        self.dropping: list[list] = []

    def _drop_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if self.dropping and self.dropping[-1][0] == tag:
            self.dropping[-1][1] += 1
            return True
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        if tag in self.drop or (self.drop and "line-through" in style):
            self.dropping.append([tag, 0])
            return True
        return bool(self.dropping)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            if self.dropping:
                return
        elif self._drop_start(tag, attrs):
            return
        if tag in _SKIP_TAGS:
            self.skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self.dropping:
            if self.dropping[-1][0] == tag:
                if self.dropping[-1][1]:
                    self.dropping[-1][1] -= 1
                else:
                    self.dropping.pop()
            return
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip and not self.dropping:
            self.parts.append(data.replace("\n", " ") if self.wrap else data)


def html_to_text(html: str, *, drop: frozenset[str] = frozenset(), wrap: bool = False) -> str:
    """Plain text from HTML: one line per block element, scripts dropped.

    ``drop`` names elements whose content is left out entirely (for example
    :data:`STRUCK_TAGS`; text styled ``line-through`` is then dropped too).
    With ``wrap=True`` line breaks inside an element are treated as spaces, as
    a browser does, so hard-wrapped source HTML still gives one line per block.
    """
    parser = _TextExtractor(drop, wrap)
    parser.feed(html)
    parser.close()
    lines = [clean(line) for line in "".join(parser.parts).split("\n")]
    return "\n".join(line for line in lines if line)


_MARKDOWN_BLOCK_PREFIX = re.compile(r"^[ \t]*(?:(?:#{1,6}|[-+*])[ \t]+|>[ \t]*)+")
_STAR_EMPHASIS = re.compile(r"(?<![\w\\*])(\*{1,2})(?![\s*])([^*]+?)(?<!\s)\1(?![\w*])")
_UNDERSCORE_EMPHASIS = re.compile(
    r"(?<![\w\\_])(_{1,2})(?![\s_])((?:[^_]|(?<=\w)_(?=\w))+?)(?<!\s)\1(?!\w)"
)


def read_user_text(path: Path) -> str:
    """Read a user-supplied text, markdown or HTML file as plain text lines."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm", ".xhtml"):
        return html_to_text(raw)
    lines = raw.splitlines()
    if suffix in (".md", ".markdown"):
        lines = [_MARKDOWN_BLOCK_PREFIX.sub("", line) for line in lines]
        for pattern in (_STAR_EMPHASIS, _UNDERSCORE_EMPHASIS):
            lines = [pattern.sub(r"\2", line) for line in lines]
    lines = [clean(line) for line in lines]
    return "\n".join(line for line in lines if line)


def iter_blocks(lines: list[str], start: re.Pattern[str]) -> Iterator[tuple[re.Match[str], str]]:
    """Split lines into blocks, each starting at a line matching ``start``."""
    current: re.Match[str] | None = None
    body: list[str] = []
    for line in lines:
        m = start.match(line)
        if m:
            if current is not None:
                yield current, "\n".join(body).strip()
            current, body = m, [line[m.end() :].strip()]
        elif current is not None:
            body.append(line)
    if current is not None:
        yield current, "\n".join(body).strip()


# ----------------------------------------------------------------- languages

_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
_JAPANESE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f]")
_LETTER = re.compile(r"[^\W\d_]")
_ISO_639_1 = re.compile(r"^[a-z]{2}$")


def detect_language(text: str, latin: str = "en") -> str:
    """``ar`` or ``ja`` when that script dominates ``text``, otherwise ``latin``.

    Only tells scripts apart: Arabic-script text is taken to be Arabic and
    kana/kanji to be Japanese. Text in the Latin alphabet gets ``latin``, the
    language the caller expects (``pt`` for Brazilian sources, else ``en``).
    """
    sample = text[:20000]
    letters = len(_LETTER.findall(sample)) or 1
    if len(_ARABIC.findall(sample)) / letters > 0.3:
        return "ar"
    if len(_JAPANESE.findall(sample)) / letters > 0.3:
        return "ja"
    return latin


def check_language(code: str | None) -> str | None:
    """Validate an ISO 639-1 code given on the command line (``None`` passes)."""
    if code is None:
        return None
    code = code.strip().lower()
    if not _ISO_639_1.match(code):
        raise SourceError(
            f"--language must be a two-letter ISO 639-1 code such as ar, got {code!r}"
        )
    return code


_EASTERN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹０１２３４５６７８９", "0123456789" * 3)


def ascii_digits(text: str) -> str:
    """Arabic-Indic, Persian and full-width digits as ASCII digits."""
    return text.translate(_EASTERN_DIGITS)
