"""US Electronic Code of Federal Regulations (eCFR) adapter.

Uses the public eCFR versioner API on ecfr.gov:

* ``/api/versioner/v1/titles.json`` gives each title's ``up_to_date_as_of``
  date, which is used as the point-in-time date unless one is given;
* ``/api/versioner/v1/full/{date}/title-{N}.xml?part=P[&section=S]`` gives the
  full text as XML. This endpoint answers HTTP 406 unless the request accepts
  gzip, so the adapter always sends ``Accept-Encoding: gzip`` and the client
  decodes the body.

US federal regulations are works of the US government and in the public
domain. SEC rules are in Title 17 and are read through this adapter; it never
contacts sec.gov.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from regllm.errors import SourceError
from regllm.schema import Provision
from regllm.sources._util import (
    Clock,
    clean,
    iso_date,
    local_name,
    parse_xml,
    user_files,
    utc_now,
)
from regllm.sources.http import HttpClient

BASE_URL = "https://www.ecfr.gov"
#: Redistribution position (docs/legal-positions.md).
POSITION = "ships"
ATTRIBUTION = (
    "Source: Electronic Code of Federal Regulations (eCFR), ecfr.gov, current as of {date}. "
    "US Government work, public domain; not the official legal edition."
)
#: Seconds between requests; regllm keeps to one eCFR request per second.
MIN_INTERVAL = 1.0

_TEXT_TAGS = {"P", "FP"}
_SKIP_TAGS = {"HEAD", "CITA", "SECAUTH", "AUTH", "SOURCE", "EDNOTE", "FTNT", "HD1", "HED"}
_HEAD_RE = re.compile(r"^§+\s*(?P<num>\S+)\s*(?P<title>.*?)\.?$")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# (title, first part, last part) -> regulator. Used only to label provisions;
# pass ``regulator=`` in a selection to override.
_REGULATORS = (
    (12, 1, 199, "OCC"),
    (12, 200, 299, "Federal Reserve Board"),
    (12, 300, 399, "FDIC"),
    (12, 700, 799, "NCUA"),
    (12, 1000, 1099, "CFPB"),
    (17, 1, 199, "CFTC"),
    (17, 200, 299, "SEC"),
    (31, 1000, 1099, "FinCEN"),
)


def regulator_for(title: int, part: str) -> str:
    num = re.match(r"\d+", part)
    if num:
        p = int(num.group())
        for t, lo, hi, name in _REGULATORS:
            if t == title and lo <= p <= hi:
                return name
    return f"US federal agency ({title} CFR)"


@dataclass(frozen=True)
class EcfrSelection:
    """What to fetch: a whole part, or one section of it."""

    title: int
    part: str
    section: str | None = None
    regulator: str | None = None

    @classmethod
    def parse(cls, spec: str) -> EcfrSelection:
        """Parse ``title=17,part=240,section=240.10b-5`` (part may be implied)."""
        fields: dict[str, str] = {}
        for item in spec.split(","):
            if not item.strip():
                continue
            key, sep, value = item.partition("=")
            if not sep or not value.strip():
                raise SourceError(f"bad eCFR selection item {item!r}; expected key=value")
            fields[key.strip().lower()] = value.strip()
        unknown = set(fields) - {"title", "part", "section", "regulator"}
        if unknown:
            raise SourceError(f"unknown eCFR selection key(s): {', '.join(sorted(unknown))}")
        if not fields.get("title", "").isdigit():
            raise SourceError(f"eCFR selection {spec!r} needs a numeric title=")
        section = fields.get("section")
        part = fields.get("part") or (section.split(".", 1)[0] if section else None)
        if not part:
            raise SourceError(
                f"eCFR selection {spec!r} needs part= or section= "
                "(whole titles are too large to fetch in one request)"
            )
        if section and not section.startswith(f"{part}."):
            raise SourceError(f"section {section!r} is not in part {part!r}")
        return cls(int(fields["title"]), part, section, fields.get("regulator"))


def parse_sections(
    xml: bytes,
    title: int | None,
    part: str | None,
    date: str,
    regulator: str | None,
    retrieved_at: str | None,
    where: str | None = None,
) -> list[Provision]:
    """Turn eCFR full-text XML (one section or a whole part) into provisions.

    ``title``, ``part`` and ``regulator`` may be ``None`` (for a saved file);
    they are then taken from each section's citation and number.
    """
    root = parse_xml(xml, where or f"eCFR title {title} part {part}")
    sections = [
        el for el in root.iter() if local_name(el.tag) == "DIV8" and el.get("TYPE") == "SECTION"
    ]
    out = []
    for div in sections:
        num = div.get("N", "")
        head = div.find("HEAD")
        head_text = clean("".join(head.itertext())) if head is not None else ""
        m = _HEAD_RE.match(head_text)
        section_title = (m.group("title") if m else head_text) or f"Section {num}"
        if m and not num:
            num = m.group("num")
        meta = div.get("hierarchy_metadata")
        citation = None
        if meta:
            try:
                citation = json.loads(meta).get("citation")
            except (ValueError, AttributeError):
                citation = None
        text = "\n\n".join(_paragraphs(div))
        if not text or section_title.strip("[] ").lower() == "reserved":
            continue
        sec_title = title
        if sec_title is None:
            tm = re.match(r"^(\d+) CFR ", citation or "")
            if not tm:
                raise SourceError(f"{where}: cannot tell the CFR title of section {num!r}")
            sec_title = int(tm.group(1))
        sec_part = part or num.split(".", 1)[0]
        citation = citation or f"{sec_title} CFR {num}"
        out.append(
            Provision(
                jurisdiction="US",
                regulator=regulator or regulator_for(sec_title, sec_part),
                instrument=f"{sec_title} CFR Part {sec_part}",
                provision_id=citation,
                title=section_title,
                source_url=f"{BASE_URL}/on/{date}/title-{sec_title}/section-{num}",
                source_licence=ATTRIBUTION.format(date=date),
                position=POSITION,
                text=text,
                retrieved_at=retrieved_at,
            )
        )
    return out


def _paragraphs(div: ET.Element) -> Iterator[str]:
    def walk(el: ET.Element) -> Iterator[str]:
        for child in el:
            tag = local_name(child.tag)
            if tag in _SKIP_TAGS:
                continue
            if tag in _TEXT_TAGS:
                text = clean(" ".join("".join(child.itertext()).split()))
                if text:
                    yield text
            else:
                yield from walk(child)

    yield from walk(div)


class EcfrAdapter:
    """Fetch sections or whole parts of the CFR from the eCFR API."""

    name = "ecfr"
    redistribution_warning = None

    def __init__(
        self,
        selections: Iterable[EcfrSelection | str] = (),
        *,
        date: str | None = None,
        path: str | Path | None = None,
        client: HttpClient | None = None,
        clock: Clock = utc_now,
    ) -> None:
        self.selections = [
            s if isinstance(s, EcfrSelection) else EcfrSelection.parse(s) for s in selections
        ]
        self.path = Path(path) if path else None
        if not self.selections and self.path is None:
            raise SourceError("eCFR: give at least one selection, e.g. title=17,part=240")
        if date is not None and not _DATE_RE.fullmatch(date):
            raise SourceError(f"eCFR date must be YYYY-MM-DD, got {date!r}")
        if self.path is not None and date is None:
            raise SourceError(
                "eCFR: reading saved files (--path) needs --date, the date the text is "
                "current as of, for the attribution and source URL"
            )
        self.date = date
        self.client = client or HttpClient(min_interval=MIN_INTERVAL)
        self.clock = clock
        self._title_dates: dict[int, str] | None = None

    def title_date(self, title: int) -> str:
        """The title's ``up_to_date_as_of`` date from ``titles.json``."""
        if self._title_dates is None:
            resp = self.client.get(
                f"{BASE_URL}/api/versioner/v1/titles.json",
                {"Accept": "application/json", "Accept-Encoding": "gzip"},
            )
            try:
                data = json.loads(resp.body)
                self._title_dates = {
                    int(t["number"]): t["up_to_date_as_of"]
                    for t in data["titles"]
                    if t.get("up_to_date_as_of")
                }
            except (ValueError, KeyError, TypeError) as exc:
                raise SourceError(f"eCFR titles.json was not in the expected form: {exc}") from exc
        if title not in self._title_dates:
            raise SourceError(f"eCFR has no current date for title {title}")
        return self._title_dates[title]

    def full_text_url(self, sel: EcfrSelection, date: str) -> str:
        url = f"{BASE_URL}/api/versioner/v1/full/{date}/title-{sel.title}.xml?part={sel.part}"
        if sel.section:
            url += f"&section={sel.section}"
        return url

    def _from_files(self) -> Iterator[Provision]:
        assert self.path is not None and self.date is not None
        wanted = {(s.title, s.section or s.part) for s in self.selections}
        found = False
        for file in user_files(self.path, (".xml",)):
            for prov in parse_sections(
                file.read_bytes(), None, None, self.date, None, None, where=str(file)
            ):
                if wanted and not self._selected(prov, wanted):
                    continue
                found = True
                yield prov
        if not found:
            raise SourceError(f"no eCFR sections found in {self.path}")

    @staticmethod
    def _selected(prov: Provision, wanted: set[tuple[int, str]]) -> bool:
        title = int(prov.provision_id.split(" ", 1)[0])
        section = prov.provision_id.rsplit(" ", 1)[-1]
        part = section.split(".", 1)[0]
        return (title, section) in wanted or (title, part) in wanted

    def provisions(self) -> Iterator[Provision]:
        if self.path is not None:
            yield from self._from_files()
            return
        retrieved = iso_date(self.clock)
        for sel in self.selections:
            date = self.date or self.title_date(sel.title)
            url = self.full_text_url(sel, date)
            try:
                resp = self.client.get(
                    url, {"Accept": "application/xml", "Accept-Encoding": "gzip"}
                )
            except SourceError as exc:
                if "HTTP 406" in str(exc):
                    raise SourceError(
                        f"{exc}: eCFR refuses full-text requests that do not accept gzip"
                    ) from exc
                raise
            regulator = sel.regulator or regulator_for(sel.title, sel.part)
            provs = parse_sections(resp.body, sel.title, sel.part, date, regulator, retrieved)
            if not provs:
                what = f"section {sel.section}" if sel.section else f"part {sel.part}"
                raise SourceError(f"eCFR returned no text for {sel.title} CFR {what}")
            yield from provs
