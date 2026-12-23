import json
from datetime import date

import pytest

from regllm.errors import SchemaError
from regllm.schema import (
    Provision,
    Record,
    make_record_id,
    read_provisions,
    read_records,
    text_hash,
    write_jsonl,
)
from tests.conftest import make_provision


def make_record(provision: Provision, **overrides) -> Record:
    data = dict(
        id="qa-1",
        task="qa",
        messages=[
            {"role": "system", "content": "Be accurate."},
            {"role": "user", "content": "What does it require?"},
        ],
        reference="It requires a record of each transaction.",
        citations=[provision.citation],
        provenance={provision.citation: provision.content_hash},
    )
    data.update(overrides)
    return Record(**data)


def test_provision_round_trip(tmp_path, provision):
    path = tmp_path / "p.jsonl"
    assert write_jsonl(path, [provision]) == 1
    assert read_provisions(path) == [provision]


def test_read_provisions_rejects_duplicate_id(tmp_path, provision):
    path = tmp_path / "dup.jsonl"
    other = make_provision(provision_id="1 TEST 1.2")
    changed = make_provision(text="A covered firm must keep records for five years.")
    write_jsonl(path, [other, provision, changed])

    with pytest.raises(SchemaError) as exc:
        read_provisions(path)
    assert str(exc.value) == (
        f"{path}: provision 3: duplicate provision_id {provision.provision_id!r} "
        "(first seen at provision 2)"
    )


def test_record_round_trip(tmp_path, provision):
    record = make_record(provision, difficulty=2, metadata={"jurisdiction": "US"})
    path = tmp_path / "r.jsonl"
    write_jsonl(path, [record])
    loaded = read_records(path)
    assert loaded == [record]
    assert loaded[0].prompt == "What does it require?"


def test_hash_ignores_whitespace_layout():
    assert text_hash("a  shall\nb") == text_hash("a shall b")
    assert text_hash("a shall b").startswith("sha256:")
    assert text_hash("a shall b") != text_hash("a shall not b")


def test_record_requires_citation(provision):
    with pytest.raises(SchemaError, match="cite at least one"):
        make_record(provision, citations=[], provenance={}).validate()


def test_record_requires_provenance_for_each_citation(provision):
    with pytest.raises(SchemaError, match="provenance"):
        make_record(provision, provenance={}).validate()


@pytest.mark.parametrize(
    "field,value",
    [
        ("task", "essay"),
        ("split", "dev"),
        ("generator", "gpt"),
        ("generator", "llm:"),
        ("difficulty", 9),
        ("schema_version", True),
        ("schema_version", 1.0),
        ("schema_version", "1"),
        ("schema_version", 2),
        ("reference", "  "),
        ("citations", "17 CFR 240.10b-5"),
        ("messages", [{"role": "assistant", "content": "hi"}]),
    ],
)
def test_record_rejects_bad_fields(provision, field, value):
    with pytest.raises(SchemaError):
        make_record(provision, **{field: value}).validate()


@pytest.mark.parametrize("value", [True, 1.0, "1", None, 2])
def test_record_rejects_invalid_schema_version_from_dict(provision, value):
    data = make_record(provision).to_dict() | {"schema_version": value}
    with pytest.raises(SchemaError) as excinfo:
        Record.from_dict(data)
    assert f"schema_version must be the integer 1, got {value!r}" in str(excinfo.value)


def test_record_accepts_integer_schema_version_from_dict(provision):
    data = make_record(provision).to_dict() | {"schema_version": 1}
    assert Record.from_dict(data).schema_version == 1


@pytest.mark.parametrize("content", [123, None])
def test_record_rejects_non_string_content(provision, content):
    with pytest.raises(SchemaError, match="message content must be a string"):
        make_record(provision, messages=[{"role": "user", "content": content}]).validate()


def test_record_rejects_non_string_role(provision):
    with pytest.raises(SchemaError, match="message role must be a string"):
        make_record(provision, messages=[{"role": ["user"], "content": "Hi"}]).validate()


def test_record_rejects_string_citation_even_when_it_matches_provenance(provision):
    with pytest.raises(SchemaError, match="citations must be a list of provision ids"):
        make_record(provision, citations="X", provenance={"X": provision.content_hash}).validate()


def test_llm_generator_name_accepted(provision):
    make_record(provision, generator="llm:some-model").validate()


def test_provision_needs_text_or_ref():
    with pytest.raises(SchemaError, match="text or text_ref"):
        make_provision(text=None).validate()
    make_provision(text=None, text_ref="body.txt").validate()


@pytest.mark.parametrize(
    "field,value",
    [
        ("text", 123),
        ("text", False),
        ("text", ["paragraph"]),
        ("text_ref", 5),
        ("text_ref", []),
        ("text_ref", ["body.txt"]),
        ("retrieved_at", [1]),
    ],
)
def test_provision_rejects_non_string_optional_fields(field, value):
    with pytest.raises(SchemaError, match=rf"{field} must be a string or null"):
        make_provision(**{field: value}).validate()


@pytest.mark.parametrize(
    ("field", "value", "shown"),
    [
        ("provision_id", 1.1, "the number 1.1"),
        ("title", 2024, "the number 2024"),
        ("regulator", False, "the true/false value False"),
        ("title", date(2024, 1, 31), "the date 2024-01-31"),
    ],
)
def test_unquoted_provision_field_error_says_to_quote_it(field, value, shown):
    with pytest.raises(SchemaError, match=f"{field!r} must be text, got {shown}; .* in quotes"):
        make_provision(**{field: value}).validate()


@pytest.mark.parametrize("value", ["", "  ", None])
def test_empty_provision_field_error_is_unchanged(value):
    with pytest.raises(SchemaError, match="'title' must be a non-empty string"):
        make_provision(title=value).validate()


def test_provision_rejects_bad_jurisdiction():
    with pytest.raises(SchemaError, match="jurisdiction"):
        make_provision(jurisdiction="us").validate()


@pytest.mark.parametrize(("field", "value"), [("jurisdiction", "US"), ("language", "en")])
def test_provision_rejects_trailing_newline_in_code(field, value):
    make_provision(**{field: value}).validate()
    with pytest.raises(SchemaError, match=rf"{field} must be"):
        make_provision(**{field: f"{value}\n"}).validate()


def test_unknown_fields_rejected(provision):
    data = provision.to_dict() | {"extra": 1}
    with pytest.raises(SchemaError, match="unknown field"):
        Provision.from_dict(data)


def test_invalid_jsonl_reports_line(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"id": 1}\nnot json\n')
    with pytest.raises(SchemaError):
        read_records(path)
    path.write_text(json.dumps({"x": 1}) + "\n")
    with pytest.raises(SchemaError, match="record 1"):
        read_records(path)


def test_missing_fields_error_names_fields(provision):
    data = provision.to_dict()
    data.pop("title", None)
    data.pop("source_url", None)

    with pytest.raises(SchemaError) as excinfo:
        Provision.from_dict(data)

    message = str(excinfo.value)
    assert message.endswith("missing required field(s): title, source_url")
    assert "__init__" not in message


def test_missing_record_field_error_names_field(provision):
    data = make_record(provision).to_dict()
    data.pop("reference")

    with pytest.raises(SchemaError) as excinfo:
        Record.from_dict(data)

    message = str(excinfo.value)
    assert message.endswith("missing required field(s): reference")
    assert "__init__" not in message


def test_duplicate_record_id_rejected(tmp_path, provision):
    path = tmp_path / "dup.jsonl"
    record = make_record(provision).to_dict()
    path.write_text(json.dumps(record) + "\n" + json.dumps(record) + "\n")

    with pytest.raises(SchemaError, match="duplicate") as excinfo:
        read_records(path)

    message = str(excinfo.value)
    assert "record 2" in message
    assert "record 1" in message


def test_record_id_is_deterministic():
    a = make_record_id("qa", ["B", "A"], "prompt")
    assert a == make_record_id("qa", ["A", "B"], "prompt")
    assert a != make_record_id("qa", ["A"], "prompt")
    assert a.startswith("qa-")


@pytest.mark.parametrize("metadata", [None, [], "US", 1])
def test_record_rejects_non_object_metadata(provision, metadata):
    with pytest.raises(SchemaError, match="metadata must be a JSON object"):
        make_record(provision, metadata=metadata).validate()
