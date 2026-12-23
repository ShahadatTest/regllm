"""Canonical record schema: the single source of truth for every exporter.

Two record kinds exist:

* :class:`Provision` is one citable unit of regulation (a section, rule or
  paragraph) with enough metadata to trace it back to its official source.
* :class:`Record` is one training or evaluation item. Every record cites at
  least one provision and carries a hash of the exact source text it was
  generated from, so a record can always be traced and re-verified.

Both serialise to plain JSON objects, one per line (JSONL).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import MISSING, asdict, dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Any

from regllm.errors import SchemaError

SCHEMA_VERSION = 1

#: Jurisdiction codes the project targets. Other upper-case codes are accepted
#: so that new adapters do not need a schema change.
KNOWN_JURISDICTIONS = ("US", "EU", "UK", "SG", "IN", "BR", "JP", "AE", "SA")

#: Redistribution positions, from least to most restrictive. See
#: docs/legal-positions.md: ``ships`` text may be redistributed with its
#: attribution; ``fetch-for-user`` text is fetched for the user's own use;
#: ``user-files`` text comes from copies the user obtained themselves.
POSITIONS = ("ships", "fetch-for-user", "user-files")
#: Position assumed when a provision does not state one. The most restrictive,
#: so that text of unknown origin is never treated as redistributable.
DEFAULT_POSITION = "user-files"
POSITION_WARNING = "for use inside your firm only, see docs/legal-positions.md"

TASK_TYPES = ("qa", "compliance_check", "scenario", "definition", "comparison")
SPLITS = ("train", "eval")
MESSAGE_ROLES = ("system", "user", "assistant")

_JURISDICTION_RE = re.compile(r"[A-Z]{2,8}")
_LANGUAGE_RE = re.compile(r"[a-z]{2}")
_WS_RE = re.compile(r"\s+")


def normalise_text(text: str) -> str:
    """NFC-normalise and collapse whitespace, so hashes ignore layout and encoding form.

    NFC matters for Arabic, Portuguese and Japanese text: the same words can
    arrive precomposed or decomposed depending on the source.
    """
    return _WS_RE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def text_hash(text: str) -> str:
    """Return the provenance hash (``sha256:<hex>``) of a piece of source text."""
    digest = hashlib.sha256(normalise_text(text).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _from_dict(cls: type, data: dict[str, Any], kind: str) -> Any:
    if not isinstance(data, dict):
        raise SchemaError(f"{kind} must be a JSON object, got {type(data).__name__}")
    known = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise SchemaError(f"{kind} has unknown field(s): {', '.join(unknown)}")
    missing = [
        f.name
        for f in fields(cls)
        if f.default is MISSING and f.default_factory is MISSING and f.name not in data
    ]
    if missing:
        raise SchemaError(f"{kind} is missing required field(s): {', '.join(missing)}")
    try:
        obj = cls(**data)
    except TypeError as exc:
        raise SchemaError(f"{kind} is missing required field(s): {exc}") from exc
    obj.validate()
    return obj


@dataclass
class Provision:
    """One citable unit of regulation.

    ``provision_id`` is the citation used everywhere else, for example
    ``"17 CFR 240.10b-5"``. Either ``text`` or ``text_ref`` (a path relative to
    the source, resolved by the adapter) must be present.
    """

    jurisdiction: str
    regulator: str
    instrument: str
    provision_id: str
    title: str
    source_url: str
    source_licence: str
    text: str | None = None
    text_ref: str | None = None
    retrieved_at: str | None = None
    #: Redistribution position, one of :data:`POSITIONS`.
    position: str = DEFAULT_POSITION
    #: Language of ``text`` as an ISO 639-1 code (``en``, ``ar``, ``pt``, ``ja``).
    #: ``None`` means not recorded; regllm's English templates assume English.
    language: str | None = None
    #: ``True`` if ``text`` is a translation and another language version is the
    #: authoritative one (English versions of UAE and Saudi laws, Japanese Law
    #: Translation); ``False`` if it is the authoritative text; ``None`` if unknown.
    translation: bool | None = None

    @property
    def citation(self) -> str:
        return self.provision_id

    @property
    def content_hash(self) -> str:
        if self.text is None:
            raise SchemaError(f"provision {self.provision_id!r} has no loaded text to hash")
        return text_hash(self.text)

    def validate(self) -> None:
        for name in (
            "regulator",
            "instrument",
            "provision_id",
            "title",
            "source_url",
            "source_licence",
        ):
            value = getattr(self, name)
            if isinstance(value, (bool, int, float, date)):
                # Unquoted YAML: 1.10 has already become 1.1, so ask for the original.
                kind = {bool: "true/false value", int: "number", float: "number"}
                raise SchemaError(
                    f"provision field {name!r} must be text, got the "
                    f"{kind.get(type(value), 'date')} {value}; "
                    "put the value in quotes, exactly as you want it stored"
                )
            if not isinstance(value, str) or not value.strip():
                raise SchemaError(f"provision field {name!r} must be a non-empty string")
        if not isinstance(self.jurisdiction, str) or not _JURISDICTION_RE.fullmatch(
            self.jurisdiction
        ):
            raise SchemaError(
                f"provision {self.provision_id!r}: jurisdiction must be an upper-case code "
                f"such as {', '.join(KNOWN_JURISDICTIONS)}; got {self.jurisdiction!r}"
            )
        if self.position not in POSITIONS:
            raise SchemaError(
                f"provision {self.provision_id!r}: position must be one of {POSITIONS}, "
                f"got {self.position!r}"
            )
        if self.language is not None and (
            not isinstance(self.language, str) or not _LANGUAGE_RE.fullmatch(self.language)
        ):
            raise SchemaError(
                f"provision {self.provision_id!r}: language must be a lower-case ISO 639-1 "
                f"code such as en, ar, pt or ja; got {self.language!r}"
            )
        if self.translation is not None and not isinstance(self.translation, bool):
            raise SchemaError(
                f"provision {self.provision_id!r}: translation must be true, false or null"
            )
        for name in ("text", "text_ref", "retrieved_at"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise SchemaError(
                    f"provision {self.provision_id!r}: {name} must be a string or null"
                )
        if not (self.text and self.text.strip()) and not (self.text_ref and self.text_ref.strip()):
            raise SchemaError(f"provision {self.provision_id!r} needs either text or text_ref")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Provision:
        return _from_dict(cls, data, "provision")


@dataclass
class Record:
    """One training or evaluation item, always cited back to provisions.

    ``messages`` is the prompt in chat format (``system`` and ``user`` turns);
    ``reference`` is the reference answer a grader compares against.
    ``provenance`` maps every cited provision id to the hash of the source text
    the record was generated from.
    """

    id: str
    task: str
    messages: list[dict[str, str]]
    reference: str
    citations: list[str]
    provenance: dict[str, str]
    split: str = "train"
    generator: str = "template"
    difficulty: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def validate(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise SchemaError("record id must be a non-empty string")
        where = f"record {self.id!r}"
        if self.task not in TASK_TYPES:
            raise SchemaError(f"{where}: task must be one of {TASK_TYPES}, got {self.task!r}")
        if self.split not in SPLITS:
            raise SchemaError(f"{where}: split must be one of {SPLITS}, got {self.split!r}")
        if not (
            self.generator == "template"
            or (self.generator.startswith("llm:") and len(self.generator) > 4)
        ):
            raise SchemaError(f"{where}: generator must be 'template' or 'llm:<model>'")
        if not isinstance(self.messages, list) or not self.messages:
            raise SchemaError(f"{where}: messages must be a non-empty list")
        for msg in self.messages:
            if not isinstance(msg, dict) or set(msg) != {"role", "content"}:
                raise SchemaError(f"{where}: each message needs exactly 'role' and 'content'")
            if not isinstance(msg["role"], str):
                raise SchemaError(f"{where}: message role must be a string")
            if not isinstance(msg["content"], str):
                raise SchemaError(f"{where}: message content must be a string")
            if msg["role"] not in MESSAGE_ROLES or not msg["content"].strip():
                raise SchemaError(f"{where}: invalid message {msg!r}")
        if self.messages[-1]["role"] != "user":
            raise SchemaError(f"{where}: the last prompt message must be from the user")
        if not isinstance(self.reference, str) or not self.reference.strip():
            raise SchemaError(f"{where}: reference answer must be non-empty")
        if not isinstance(self.citations, list):
            raise SchemaError(f"{where}: citations must be a list of provision ids")
        if not self.citations or not all(isinstance(c, str) and c.strip() for c in self.citations):
            raise SchemaError(f"{where}: must cite at least one provision")
        if not isinstance(self.metadata, dict):
            raise SchemaError(f"{where}: metadata must be a JSON object")
        missing = [c for c in self.citations if c not in self.provenance]
        if missing:
            raise SchemaError(f"{where}: no provenance hash for citation(s) {missing}")
        if self.difficulty is not None and not (
            isinstance(self.difficulty, int) and 1 <= self.difficulty <= 5
        ):
            raise SchemaError(f"{where}: difficulty must be an integer from 1 to 5")
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise SchemaError(
                f"{where}: schema_version must be the integer {SCHEMA_VERSION}, "
                f"got {self.schema_version!r}"
            )

    @property
    def prompt(self) -> str:
        """The final user turn, which is the question being asked."""
        return self.messages[-1]["content"]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Record:
        return _from_dict(cls, data, "record")


def strictest_position(positions: Iterable[str]) -> str:
    """The most restrictive of ``positions`` (unknown values count as most restrictive)."""
    rank = {p: i for i, p in enumerate(POSITIONS)}
    worst = 0
    for p in positions:
        worst = max(worst, rank.get(p, len(POSITIONS) - 1))
    return POSITIONS[worst]


def record_position(record: Record) -> str:
    """A record's redistribution position; records without one count as ``user-files``."""
    value = record.metadata.get("position")
    return value if value in POSITIONS else DEFAULT_POSITION


def make_record_id(task: str, citations: Iterable[str], prompt: str) -> str:
    """Deterministic record id derived from what the record asks about."""
    payload = json.dumps([task, sorted(citations), prompt], ensure_ascii=False)
    return f"{task}-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


# --------------------------------------------------------------------------- JSONL


def write_jsonl(path: str | Path, items: Iterable[Provision | Record | dict[str, Any]]) -> int:
    """Write items as JSON Lines; returns the number of lines written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            data = item if isinstance(item, dict) else item.to_dict()
            fh.write(json.dumps(data, ensure_ascii=False, sort_keys=True))
            fh.write("\n")
            count += 1
    return count


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    path = Path(path)
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise SchemaError(f"{path}:{lineno}: invalid JSON ({exc.msg})") from exc


def read_records(path: str | Path) -> list[Record]:
    out = []
    seen: dict[str, int] = {}
    for lineno, data in enumerate(iter_jsonl(path), start=1):
        try:
            record = Record.from_dict(data)
        except SchemaError as exc:
            raise SchemaError(f"{path}: record {lineno}: {exc}") from exc
        if record.id in seen:
            raise SchemaError(
                f"{path}: record {lineno}: duplicate record id {record.id!r} "
                f"(first seen at record {seen[record.id]})"
            )
        seen[record.id] = lineno
        out.append(record)
    return out


def read_provisions(path: str | Path) -> list[Provision]:
    out = []
    seen: dict[str, int] = {}
    for lineno, data in enumerate(iter_jsonl(path), start=1):
        try:
            provision = Provision.from_dict(data)
        except SchemaError as exc:
            raise SchemaError(f"{path}: provision {lineno}: {exc}") from exc
        if provision.provision_id in seen:
            raise SchemaError(
                f"{path}: provision {lineno}: duplicate provision_id {provision.provision_id!r} "
                f"(first seen at provision {seen[provision.provision_id]})"
            )
        seen[provision.provision_id] = lineno
        out.append(provision)
    return out
