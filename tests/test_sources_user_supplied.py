"""FCA and MAS adapters read user-supplied files only, plus the source CLI.

The FCA and MAS texts below are illustrative test wording, not regulator
material.
"""

import json

import pytest

import regllm.sources.http as http
from regllm.cli import main
from regllm.errors import SourceError
from regllm.sources import FcaHandbookAdapter, MasAdapter, SourceOptions, create_adapter
from regllm.sources._util import read_user_text
from regllm.sources.http import HttpResponse
from tests.fakes import FakeFetch, client

FCA_TEXT = """\
# SYSC 6.1 Compliance (illustrative test text)

SYSC 6.1.1R
A firm must establish, implement and maintain adequate policies and procedures
for the purposes described in this test.

SYSC 6.1.2 G
A firm should consider the guidance in this test fixture.

COBS 4.2.1R A firm must ensure that a communication is fair, clear and not misleading
in this illustrative example.
Further text that belongs to COBS 4.2.1R.
"""

FCA_HTML = """<html><head><title>x</title><script>var a = 1;</script></head><body>
<h2>SYSC 10A.1.6 R</h2><p>A firm must record the calls described in this test.</p>
<p>SYSC 10A.1.7 E</p><p>Keeping such records may be relied on as tending to show compliance.</p>
</body></html>"""

MAS_TEXT = """\
MAS Notice 999 (illustrative test text)

1 Introduction
1.1 This Notice applies to every example institution in this test fixture.
1.2 An example institution shall keep records for the period set out in this test.
2 Definitions
2.1 In this Notice, "example" means an illustration used only in tests.
"""


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("suffix", ["md", "markdown"])
def test_markdown_emphasis_preserves_text_and_literal_marks(tmp_path, suffix):
    path = write(
        tmp_path,
        f"example.{suffix}",
        "# **Article 1** Keep _sample records_ and __notes__ in *this fixture*.\n"
        "Compare _snake_case_, another_identifier and a * b.\n",
    )
    assert read_user_text(path) == (
        "Article 1 Keep sample records and notes in this fixture.\n"
        "Compare snake_case, another_identifier and a * b."
    )


def test_text_file_keeps_literal_markdown_delimiters(tmp_path):
    example = "**Article 1** contains a * literal marker."
    assert read_user_text(write(tmp_path, "example.txt", example)) == example


def test_offline_document_source_splits_bold_article_headings(tmp_path):
    sample = write(
        tmp_path,
        "example.md",
        "**Article 1** This sentence describes a test fixture.\n"
        "**Article 2** This sentence describes a second fixture.\n",
    )
    out = tmp_path / "out"
    assert (
        main(["fetch", "--source", "jp-jlt", "--path", str(sample), "--offline", "-o", str(out)])
        == 0
    )
    provisions = [
        json.loads(line) for line in (out / "jp-jlt.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(provisions) == 2
    assert provisions[0]["provision_id"].endswith("Article 1")
    assert provisions[1]["provision_id"].endswith("Article 2")


def test_fca_parses_rule_references(tmp_path):
    write(tmp_path, "sysc.md", FCA_TEXT)
    write(tmp_path, "sysc10a.html", FCA_HTML)
    provs = {p.provision_id: p for p in FcaHandbookAdapter(tmp_path).provisions()}
    assert set(provs) == {
        "SYSC 6.1.1R",
        "SYSC 6.1.2G",
        "COBS 4.2.1R",
        "SYSC 10A.1.6R",
        "SYSC 10A.1.7E",
    }
    rule = provs["SYSC 6.1.1R"]
    assert rule.jurisdiction == "UK" and rule.regulator == "FCA"
    assert rule.instrument == "FCA Handbook, SYSC"
    assert rule.title == "SYSC 6.1.1R (rule)"
    assert rule.text.startswith("A firm must establish")
    assert rule.text_ref == "sysc.md"
    assert rule.source_licence == (
        "FCA Handbook material © Financial Conduct Authority; supplied by the user. "
        "Check the FCA Handbook terms before redistributing."
    )
    assert provs["SYSC 6.1.2G"].title.endswith("(guidance)")
    assert provs["SYSC 10A.1.7E"].title.endswith("(evidential provision)")
    assert "Further text that belongs to COBS 4.2.1R." in provs["COBS 4.2.1R"].text
    assert "var a" not in provs["SYSC 10A.1.6R"].text


def test_fca_duplicate_and_empty(tmp_path):
    write(tmp_path, "a.txt", "SYSC 6.1.1R A firm must do one thing.\n")
    write(tmp_path, "b.txt", "SYSC 6.1.1R A firm must do another thing.\n")
    with pytest.raises(SourceError, match="already read"):
        list(FcaHandbookAdapter(tmp_path).provisions())
    empty = tmp_path / "empty"
    empty.mkdir()
    write(empty, "notes.txt", "Nothing that looks like a rule reference.\n")
    with pytest.raises(SourceError, match="no FCA Handbook references"):
        list(FcaHandbookAdapter(empty).provisions())


def test_mas_parses_numbered_paragraphs(tmp_path):
    write(tmp_path, "notice.txt", MAS_TEXT)
    provs = list(MasAdapter(tmp_path).provisions())
    assert [p.provision_id for p in provs] == [
        "MAS Notice 999, paragraph 1.1",
        "MAS Notice 999, paragraph 1.2",
        "MAS Notice 999, paragraph 2.1",
    ]
    p = provs[1]
    assert p.jurisdiction == "SG" and p.regulator == "MAS"
    assert p.text.startswith("An example institution shall keep records")
    assert p.source_licence == (
        "MAS material © Monetary Authority of Singapore; supplied by the user. "
        "Do not redistribute without MAS permission."
    )
    named = list(MasAdapter(tmp_path / "notice.txt", instrument="MAS Notice 1").provisions())
    assert named[0].provision_id == "MAS Notice 1, paragraph 1.1"


@pytest.mark.parametrize("name", ["fca", "mas"])
def test_user_supplied_sources_never_fetch(tmp_path, name, monkeypatch):
    write(tmp_path, "a.md", FCA_TEXT if name == "fca" else MAS_TEXT)
    fetch = FakeFetch()

    def no_default_fetch(*args, **kwargs):
        raise AssertionError("default network fetcher called")

    monkeypatch.setattr(http, "urllib_fetch", no_default_fetch)
    adapter = create_adapter(name, SourceOptions(path=str(tmp_path)), client=client(fetch))
    assert list(adapter.provisions())
    assert fetch.calls == []
    assert adapter.redistribution_warning


# ---------------------------------------------------------------------------- CLI


@pytest.mark.parametrize(
    "name, warning",
    [("fca", "FCA Handbook terms"), ("mas", "without MAS permission")],
)
def test_cli_warns_about_redistribution(tmp_path, capsys, name, warning):
    src = tmp_path / "src"
    src.mkdir()
    write(src, "a.md", FCA_TEXT if name == "fca" else MAS_TEXT)
    assert main(["fetch", "--source", name, "--path", str(src), "-o", str(tmp_path / "o")]) == 0
    err = capsys.readouterr().err
    assert "warning" in err and warning in err
    rows = [json.loads(x) for x in (tmp_path / "o" / f"{name}.jsonl").read_text().splitlines()]
    assert rows and all(r["source_licence"] for r in rows)
    assert main(["build", "--source", name, "--path", str(src), "-o", str(tmp_path / "b")]) == 0
    err = capsys.readouterr().err
    assert err.count("warning") == 1
    assert "for use inside your firm only, see docs/legal-positions.md" in err


def test_cli_fetch_ecfr_offline(fixtures_dir, tmp_path, monkeypatch, capsys):
    import gzip

    titles = (fixtures_dir / "ecfr_titles.json").read_bytes()
    section = gzip.compress((fixtures_dir / "ecfr_17_240.10b-5.xml").read_bytes())
    fetch = FakeFetch(
        {
            "https://www.ecfr.gov/api/versioner/v1/titles.json": HttpResponse(200, titles),
            "https://www.ecfr.gov/api/versioner/v1/full/": HttpResponse(
                200, section, {"Content-Encoding": "gzip"}
            ),
        }
    )
    monkeypatch.setattr(http, "urllib_fetch", fetch)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    out = tmp_path / "corpus"
    args = ["fetch", "--source", "ecfr", "--select", "title=17,section=240.10b-5", "-o", str(out)]
    assert main(args) == 0
    (row,) = [json.loads(x) for x in (out / "ecfr.jsonl").read_text().splitlines()]
    assert row["provision_id"] == "17 CFR 240.10b-5"
    assert "warning" not in capsys.readouterr().err
    assert main(["build", str(out), "-o", str(tmp_path / "out")]) == 0


def test_cli_source_needs_its_options(tmp_path, capsys):
    assert main(["fetch", "--source", "ecfr", "-o", str(tmp_path)]) == 1
    assert "--select" in capsys.readouterr().err
    assert main(["build", "-o", str(tmp_path)]) == 1
    assert "--source" in capsys.readouterr().err


def test_cli_help_documents_sources(capsys):
    with pytest.raises(SystemExit):
        main(["fetch", "--help"])
    out = capsys.readouterr().out
    for name in ("ecfr", "eurlex", "uk-legislation", "fca", "sg-statutes", "mas"):
        assert name in out
    assert "03:00 and 07:00 Singapore Time" in out
