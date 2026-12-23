"""Singapore Statutes Online (sso.agc.gov.sg) adapter.

The Attorney-General's Chambers (AGC) permits reuse of SSO text with
attribution, and permits automated extraction only between 03:00 and 07:00
Singapore Time (UTC+8). This adapter enforces that window in code: outside it,
it refuses to fetch and asks for a local copy instead. Reading a copy the user
saved themselves (``path=``) is always allowed.

Sections are found by SSO's provision markup: each section heading is an
element whose class is ``prov1Hdr`` and whose id is ``pr<number>-``; the
section text runs to the next such heading. Text inside other headings (parts,
divisions) and amendment notes is left out.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, time, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from regllm.errors import SourceError
from regllm.schema import Provision
from regllm.sources._util import Clock, clean, iso_date, user_files, utc_now
from regllm.sources.http import HttpClient

#: Redistribution position (docs/legal-positions.md).
POSITION = "ships"
ATTRIBUTION = (
    "© Government of Singapore, reproduced with the permission of the Attorney-General's "
    "Chambers. Unofficial text from Singapore Statutes Online; check https://sso.agc.gov.sg "
    "for the latest version."
)
SSO_BASE = "https://sso.agc.gov.sg"
SGT = timezone(timedelta(hours=8), "SGT")
WINDOW_START = time(3, 0)
WINDOW_END = time(7, 0)
MIN_INTERVAL = 5.0

#: Act codes as used in SSO URLs -> short titles.
ACTS = {
    "SFA2001": "Securities and Futures Act 2001",
    "FAA2001": "Financial Advisers Act 2001",
    "PSA2019": "Payment Services Act 2019",
    "BA1970": "Banking Act 1970",
    "MASA1970": "Monetary Authority of Singapore Act 1970",
    "IA1966": "Insurance Act 1966",
}

_ACT_CODE = re.compile(r"[A-Za-z]{1,12}\d{4}")
_PROV_ID = re.compile(r"^pr(?P<num>\d+[A-Z]*)-$")
_LEADING_NUM = re.compile(r"^(?P<num>\d+[A-Z]*)\.\s*[—–-]?\s*")
_SKIP_CLASS = re.compile(r"(Hdr|Hd$|amendNote|legisNote|footnote)")
_BLOCK = {"p", "div", "br", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6"}
_VOID = {"br", "img", "hr", "input", "meta", "link", "col", "area", "base", "wbr"}


def in_extraction_window(now: datetime) -> bool:
    """True between 03:00 (inclusive) and 07:00 (exclusive) Singapore Time."""
    if now.tzinfo is None:
        raise ValueError("clock must return a timezone-aware datetime")
    local = now.astimezone(SGT).time()
    return WINDOW_START <= local < WINDOW_END


class _SsoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str]] = []  # (tag, role) role: hdr|skip|body
        self.sections: list[dict[str, list[str] | str]] = []
        self.page_title: list[str] = []
        self.in_title = False

    def _role(self) -> str:
        for _, role in reversed(self.stack):
            if role != "body":
                return role
        return "body"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        if tag == "title":
            self.in_title = True
        role = "body"
        if "prov1Hdr" in classes:
            m = _PROV_ID.match(a.get("id", ""))
            self.sections.append({"num": m["num"] if m else "", "title": [], "body": []})
            role = "hdr"
        elif any(_SKIP_CLASS.search(c) for c in classes) or tag in ("script", "style"):
            role = "skip"
        if tag in _BLOCK and self.sections and self._role() == "body":
            self.sections[-1]["body"].append("\n")  # type: ignore[union-attr]
        if tag not in _VOID:
            self.stack.append((tag, role))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag in _BLOCK and self.sections and self._role() == "body":
            self.sections[-1]["body"].append("\n")  # type: ignore[union-attr]

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.page_title.append(data)
            return
        if not self.sections:
            return
        role = self._role()
        if role == "hdr":
            self.sections[-1]["title"].append(data)  # type: ignore[union-attr]
        elif role == "body":
            self.sections[-1]["body"].append(data)  # type: ignore[union-attr]


def parse_sso_html(
    html: str,
    act: str,
    act_title: str | None = None,
    retrieved_at: str | None = None,
) -> list[Provision]:
    """Turn an SSO Act page (fetched or saved by the user) into section provisions."""
    parser = _SsoParser()
    parser.feed(html)
    parser.close()
    title = act_title or ACTS.get(act.upper())
    if not title:
        page = clean("".join(parser.page_title)).split(" - ")[0]
        title = page or act
    out: list[Provision] = []
    seen: set[str] = set()
    for sec in parser.sections:
        lines = [clean(x) for x in "".join(sec["body"]).split("\n")]
        lines = [x for x in lines if x]
        if not lines:
            continue
        num = str(sec["num"])
        m = _LEADING_NUM.match(lines[0])
        if m:
            num = num or m["num"]
            lines[0] = lines[0][m.end() :]
        lines = [x for x in lines if x]
        if not num or not lines or num in seen:
            continue
        seen.add(num)
        heading = clean("".join(sec["title"])) or f"Section {num}"
        out.append(
            Provision(
                jurisdiction="SG",
                regulator="Parliament of Singapore",
                instrument=title,
                provision_id=f"{title}, section {num}",
                title=heading,
                source_url=f"{SSO_BASE}/Act/{act}#pr{num}-",
                source_licence=ATTRIBUTION,
                position=POSITION,
                text="\n".join(lines),
                retrieved_at=retrieved_at,
            )
        )
    return out


class SgStatutesAdapter:
    """Sections of a Singapore Act, from SSO (in the permitted window) or a local copy."""

    name = "sg-statutes"
    redistribution_warning = None

    def __init__(
        self,
        act: str,
        *,
        path: str | Path | None = None,
        act_title: str | None = None,
        client: HttpClient | None = None,
        clock: Clock = utc_now,
    ) -> None:
        if not _ACT_CODE.fullmatch(act or ""):
            raise SourceError(f"SSO act code must look like SFA2001, got {act!r}")
        self.act = act.upper()
        self.path = Path(path) if path else None
        self.act_title = act_title
        if client is not None:
            client.min_interval = max(client.min_interval, MIN_INTERVAL)
        self.client = client
        self.clock = clock

    @property
    def url(self) -> str:
        return f"{SSO_BASE}/Act/{self.act}?WholeDoc=1"

    def provisions(self) -> Iterator[Provision]:
        if self.path is not None:
            provs: list[Provision] = []
            for file in user_files(self.path, (".html", ".htm")):
                html = file.read_text(encoding="utf-8", errors="replace")
                provs.extend(parse_sso_html(html, self.act, self.act_title))
        else:
            now = self.clock()
            if not in_extraction_window(now):
                local = now.astimezone(SGT).strftime("%H:%M")
                raise SourceError(
                    "Singapore Statutes Online allows automated extraction only between "
                    f"03:00 and 07:00 Singapore Time (it is {local} SGT now). Run again "
                    "inside that window, or save the Act page yourself and pass --path FILE."
                )
            client = self.client or HttpClient(min_interval=MIN_INTERVAL)
            try:
                resp = client.get(self.url, {"Accept": "text/html"})
            except SourceError as exc:
                raise SourceError(
                    f"{exc}. If SSO refuses automated requests from your network, open the "
                    "Act in a browser, save the page and pass it with --path FILE."
                ) from exc
            provs = parse_sso_html(resp.text(), self.act, self.act_title, iso_date(self.clock))
        if not provs:
            raise SourceError(
                f"no sections (elements with class 'prov1Hdr') found for {self.act}; "
                "if this is a saved page, save the whole Act view"
            )
        yield from provs
