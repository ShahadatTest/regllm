"""eCFR, EUR-Lex (CELLAR), legislation.gov.uk and SSO adapters, fully offline."""

import gzip

import pytest

from regllm.errors import SourceError
from regllm.pipeline import build
from regllm.sources import (
    EcfrAdapter,
    EcfrSelection,
    EurLexAdapter,
    SgStatutesAdapter,
    SourceAdapter,
    UkLegislationAdapter,
    ecfr,
    eurlex,
    legislation_uk,
    sg_statutes,
)
from regllm.sources.http import HttpResponse
from tests.fakes import FakeFetch, FakeTime, client, fixed_clock

CLOCK = fixed_clock(2026, 12, 20, 21, 0)  # 05:00 in Singapore


# --------------------------------------------------------------------------- eCFR


def test_ecfr_rejects_trailing_newline_in_date():
    with pytest.raises(SourceError, match="eCFR date must be YYYY-MM-DD"):
        EcfrAdapter(["title=1,part=1"], date="2026-01-01\n")


def ecfr_fetch(fixtures_dir, strict_gzip=True):
    titles = (fixtures_dir / "ecfr_titles.json").read_bytes()
    section = (fixtures_dir / "ecfr_17_240.10b-5.xml").read_bytes()
    part = (fixtures_dir / "ecfr_31_1010_part.xml").read_bytes()

    def full(url, headers):
        if strict_gzip and "gzip" not in headers.get("Accept-Encoding", ""):
            return HttpResponse(406, b"Not Acceptable", {}, url)
        body = section if "title-17" in url else part
        return HttpResponse(200, gzip.compress(body), {"Content-Encoding": "gzip"}, url)

    return FakeFetch(
        {
            "https://www.ecfr.gov/api/versioner/v1/titles.json": HttpResponse(200, titles),
            "https://www.ecfr.gov/api/versioner/v1/full/": full,
        }
    )


def test_ecfr_section_parsing_and_attribution(fixtures_dir):
    fetch = ecfr_fetch(fixtures_dir)
    adapter = EcfrAdapter(
        ["title=17,part=240,section=240.10b-5"], client=client(fetch), clock=CLOCK
    )
    assert isinstance(adapter, SourceAdapter)
    (prov,) = adapter.provisions()
    assert prov.jurisdiction == "US"
    assert prov.regulator == "SEC"
    assert prov.instrument == "17 CFR Part 240"
    assert prov.provision_id == "17 CFR 240.10b-5"
    assert prov.title == "Employment of manipulative and deceptive devices"
    assert prov.source_url == "https://www.ecfr.gov/on/2026-12-17/title-17/section-240.10b-5"
    assert prov.retrieved_at == "2026-12-20"
    assert prov.source_licence == (
        "Source: Electronic Code of Federal Regulations (eCFR), ecfr.gov, current as of "
        "2026-12-17. US Government work, public domain; not the official legal edition."
    )
    assert prov.text.startswith("It shall be unlawful for any person")
    assert "(b) To make any untrue statement" in prov.text
    assert prov.text.endswith("in connection with the purchase or sale of any security.")
    # Authority and source citations are not provision text.
    assert "15 U.S.C." not in prov.text and "FR 8183" not in prov.text
    urls = [u for u, _ in fetch.calls]
    assert urls[0].endswith("/titles.json")
    assert urls[1] == (
        "https://www.ecfr.gov/api/versioner/v1/full/2026-12-17/title-17.xml"
        "?part=240&section=240.10b-5"
    )
    assert fetch.calls[1][1]["Accept-Encoding"] == "gzip"


def test_ecfr_whole_part_skips_reserved_sections(fixtures_dir):
    fetch = ecfr_fetch(fixtures_dir)
    adapter = EcfrAdapter(["title=31,part=1010"], client=client(fetch), clock=CLOCK)
    provs = list(adapter.provisions())
    assert [p.provision_id for p in provs] == ["31 CFR 1010.311", "31 CFR 1010.313"]
    assert {p.regulator for p in provs} == {"FinCEN"}
    assert provs[1].text.startswith("(a) Multiple branches. A financial institution")
    assert "?part=1010" in fetch.calls[-1][0] and "section=" not in fetch.calls[-1][0]


def test_ecfr_explicit_date_skips_titles_lookup(fixtures_dir):
    fetch = ecfr_fetch(fixtures_dir)
    adapter = EcfrAdapter(
        ["title=17,section=240.10b-5"], date="2026-07-01", client=client(fetch), clock=CLOCK
    )
    (prov,) = adapter.provisions()
    assert len(fetch.calls) == 1 and "/full/2026-07-01/" in fetch.calls[0][0]
    assert "current as of 2026-07-01" in prov.source_licence


def test_ecfr_406_without_gzip_is_explained(fixtures_dir, monkeypatch):
    fetch = ecfr_fetch(fixtures_dir)
    adapter = EcfrAdapter(["title=17,section=240.10b-5"], client=client(fetch), clock=CLOCK)
    real_get = adapter.client.get

    def get_without_gzip(url, headers=None):
        headers = {k: v for k, v in (headers or {}).items() if k != "Accept-Encoding"}
        return real_get(url, headers)

    monkeypatch.setattr(adapter.client, "get", get_without_gzip)
    with pytest.raises(SourceError, match="406.*gzip"):
        list(adapter.provisions())


def test_ecfr_backs_off_on_429(fixtures_dir):
    base = ecfr_fetch(fixtures_dir)
    real_full = base.routes["https://www.ecfr.gov/api/versioner/v1/full/"]
    first = [True]

    def flaky(url, headers):
        if first[0]:
            first[0] = False
            return HttpResponse(429, b"", {"Retry-After": "30"}, url)
        return real_full(url, headers)

    base.routes["https://www.ecfr.gov/api/versioner/v1/full/"] = flaky
    timer = FakeTime()
    adapter = EcfrAdapter(
        ["title=17,section=240.10b-5"], client=client(base, timer, min_interval=0), clock=CLOCK
    )
    assert len(list(adapter.provisions())) == 1
    assert 30.0 in timer.sleeps


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("title=17,section=240.10b-5", EcfrSelection(17, "240", "240.10b-5")),
        ("title=12, part=1005", EcfrSelection(12, "1005")),
        ("title=17,part=240,regulator=SEC", EcfrSelection(17, "240", None, "SEC")),
    ],
)
def test_ecfr_selection_parsing(spec, expected):
    assert EcfrSelection.parse(spec) == expected


@pytest.mark.parametrize(
    "spec", ["part=240", "title=17", "title=17,part=240,section=241.1", "title=17,colour=red"]
)
def test_ecfr_bad_selection(spec):
    with pytest.raises(SourceError):
        EcfrSelection.parse(spec)


def test_ecfr_regulator_mapping():
    assert ecfr.regulator_for(12, "1005") == "CFPB"
    assert ecfr.regulator_for(17, "1") == "CFTC"
    assert ecfr.regulator_for(40, "1") == "US federal agency (40 CFR)"


# ------------------------------------------------------------------------ EUR-Lex


def cellar_fetch(fixtures_dir):
    body = (fixtures_dir / "cellar_32022R2554.xhtml").read_bytes()
    return FakeFetch(
        {
            "http://publications.europa.eu/resource/celex/32022R2554": HttpResponse(
                200, body, {"Content-Type": "application/xhtml+xml;charset=UTF-8"}
            )
        }
    )


def test_eurlex_articles_and_paragraph_citations(fixtures_dir):
    fetch = cellar_fetch(fixtures_dir)
    adapter = EurLexAdapter(["DORA"], client=client(fetch), clock=CLOCK)
    provs = {p.provision_id: p for p in adapter.provisions()}
    assert list(provs) == [
        "Regulation (EU) 2022/2554, Article 6(1)",
        "Regulation (EU) 2022/2554, Article 6(2)",
        "Regulation (EU) 2022/2554, Article 6(8)",
        "Regulation (EU) 2022/2554, Article 7",
        "Regulation (EU) 2022/2554, Article 23",
    ]
    p61 = provs["Regulation (EU) 2022/2554, Article 6(1)"]
    assert p61.jurisdiction == "EU"
    assert p61.regulator == "European Parliament and Council"
    assert p61.instrument == "Regulation (EU) 2022/2554"
    assert p61.title == "ICT risk management framework"
    assert p61.text.startswith("Financial entities shall have a sound")  # "1." stripped
    assert p61.source_url.endswith("?uri=CELEX:32022R2554#art_6")
    assert p61.retrieved_at == "2026-12-20"
    assert p61.source_licence == (
        "© European Union, https://eur-lex.europa.eu. Re-used under Commission Decision "
        "2011/833/EU; excerpted and reformatted by regllm. Only the Official Journal is "
        "authentic."
    )
    assert "\n(a) explaining how the ICT risk management framework" in (
        provs["Regulation (EU) 2022/2554, Article 6(8)"].text
    )
    art7 = provs["Regulation (EU) 2022/2554, Article 7"].text
    assert art7.splitlines()[2] == "(b) reliable;"
    # Footnote markers are dropped, with no stray space before the full stop.
    assert provs["Regulation (EU) 2022/2554, Article 23"].text.endswith(
        "electronic money institutions."
    )
    url, headers = fetch.calls[0]
    assert headers["Accept"] == "application/xhtml+xml"
    assert headers["Accept-Language"] == "eng"


def test_eurlex_article_filter(fixtures_dir):
    adapter = EurLexAdapter(
        ["32022R2554"], articles=["7"], client=client(cellar_fetch(fixtures_dir)), clock=CLOCK
    )
    assert [p.provision_id for p in adapter.provisions()] == [
        "Regulation (EU) 2022/2554, Article 7"
    ]


def test_eurlex_shortcuts_and_names():
    assert eurlex.resolve_celex("dora") == "32022R2554"
    assert eurlex.resolve_celex("MiFID2") == "32014L0065"
    assert eurlex.resolve_celex("MIFIR") == "32014R0600"
    assert eurlex.resolve_celex("AIACT") == "32024R1689"
    assert eurlex.name_from_celex("32014L0065") == "Directive 2014/65/EU"
    assert eurlex.name_from_celex("32014R0600") == "Regulation (EU) No 600/2014"
    with pytest.raises(SourceError, match="CELEX"):
        eurlex.resolve_celex("not-an-act")


# --------------------------------------------------------------- legislation.gov.uk


def test_uk_legislation_section(fixtures_dir):
    body = (fixtures_dir / "legislation_ukpga_2000_8_section_19.xml").read_bytes()
    fetch = FakeFetch({"https://www.legislation.gov.uk/": HttpResponse(200, body)})
    timer = FakeTime()
    adapter = UkLegislationAdapter(
        ["https://www.legislation.gov.uk/ukpga/2000/8/section/19"],
        client=client(fetch, timer),
        clock=CLOCK,
    )
    (prov,) = adapter.provisions()
    assert fetch.calls[0][0] == "https://www.legislation.gov.uk/ukpga/2000/8/section/19/data.xml"
    assert prov.jurisdiction == "UK"
    assert prov.regulator == "UK Parliament"
    assert prov.instrument == "Financial Services and Markets Act 2000"
    assert prov.provision_id == "Financial Services and Markets Act 2000, section 19"
    assert prov.title == "The general prohibition"
    assert prov.source_url == "https://www.legislation.gov.uk/ukpga/2000/8/section/19"
    assert prov.source_licence == (
        "Contains public sector information licensed under the Open Government Licence v3.0."
    )
    assert prov.text.splitlines() == [
        "(1) No person may carry on a regulated activity in the United Kingdom, or purport "
        "to do so, unless he is—",
        "(a) an authorised person; or",
        "(b) an exempt person.",
        "(2) The prohibition is referred to in this Act as the general prohibition.",
    ]
    assert "S.I." not in prov.text  # editorial commentary is not provision text


def test_uk_legislation_crawl_delay_and_rate_floor(fixtures_dir):
    body = (fixtures_dir / "legislation_ukpga_2000_8_section_19.xml").read_bytes()
    fetch = FakeFetch({"https://www.legislation.gov.uk/": HttpResponse(200, body)})
    timer = FakeTime()
    urls = [
        "https://www.legislation.gov.uk/ukpga/2000/8/section/19",
        "https://www.legislation.gov.uk/ukpga/2000/8/section/19/data.xml",
    ]
    adapter = UkLegislationAdapter(urls, client=client(fetch, timer, min_interval=0), clock=CLOCK)
    assert len(list(adapter.provisions())) == 1  # same section twice is yielded once
    assert timer.sleeps == [legislation_uk.CRAWL_DELAY]
    fast = UkLegislationAdapter(urls, crawl_delay=0, client=client(fetch, min_interval=0))
    assert fast.client.min_interval == pytest.approx(300 / 1500)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/ukpga/2000/8",
        "ftp://www.legislation.gov.uk/ukpga/2000/8",
        "https://www.legislation.gov.uk/",
    ],
)
def test_uk_legislation_rejects_other_urls(url):
    with pytest.raises(SourceError):
        UkLegislationAdapter([url])


# --------------------------------------------------------------------------- SSO


def sso_fetch(fixtures_dir):
    body = (fixtures_dir / "sso_SFA2001.html").read_bytes()
    return FakeFetch({"https://sso.agc.gov.sg/Act/SFA2001": HttpResponse(200, body)})


def test_sso_parsing_from_local_file(fixtures_dir):
    adapter = SgStatutesAdapter("SFA2001", path=fixtures_dir / "sso_SFA2001.html")
    provs = {p.provision_id: p for p in adapter.provisions()}
    assert list(provs) == [
        "Securities and Futures Act 2001, section 1",
        "Securities and Futures Act 2001, section 2",
        "Securities and Futures Act 2001, section 3A",
    ]
    s2 = provs["Securities and Futures Act 2001, section 2"]
    assert s2.jurisdiction == "SG"
    assert s2.title == "Interpretation"
    assert s2.text.splitlines()[0] == "(1) In this Act, unless the context otherwise requires —"
    assert "Amendment note" not in s2.text and "PART 2" not in s2.text
    assert s2.source_url == "https://sso.agc.gov.sg/Act/SFA2001#pr2-"
    assert s2.source_licence == (
        "© Government of Singapore, reproduced with the permission of the Attorney-General's "
        "Chambers. Unofficial text from Singapore Statutes Online; check "
        "https://sso.agc.gov.sg for the latest version."
    )
    assert s2.retrieved_at is None  # unknown for a user-supplied copy


@pytest.mark.parametrize(
    "utc, allowed",
    [
        ((2026, 12, 20, 18, 59), False),  # 02:59 SGT
        ((2026, 12, 20, 19, 0), True),  # 03:00 SGT
        ((2026, 12, 20, 22, 59), True),  # 06:59 SGT
        ((2026, 12, 20, 23, 0), False),  # 07:00 SGT
        ((2026, 12, 21, 4, 0), False),  # 12:00 SGT
    ],
)
def test_sso_extraction_window(fixtures_dir, utc, allowed):
    fetch = sso_fetch(fixtures_dir)
    adapter = SgStatutesAdapter("SFA2001", client=client(fetch), clock=fixed_clock(*utc))
    if allowed:
        provs = list(adapter.provisions())
        assert len(provs) == 3
        assert provs[0].retrieved_at == fixed_clock(*utc)().date().isoformat()
        assert fetch.calls[0][0] == "https://sso.agc.gov.sg/Act/SFA2001?WholeDoc=1"
    else:
        with pytest.raises(SourceError, match="03:00 and 07:00 Singapore Time"):
            list(adapter.provisions())
        assert fetch.calls == []


def test_sso_local_file_ignores_window(fixtures_dir):
    fetch = sso_fetch(fixtures_dir)
    adapter = SgStatutesAdapter(
        "SFA2001",
        path=fixtures_dir / "sso_SFA2001.html",
        client=client(fetch),
        clock=fixed_clock(2026, 12, 21, 4, 0),
    )
    assert len(list(adapter.provisions())) == 3
    assert fetch.calls == []


def test_sso_window_needs_aware_clock():
    from datetime import datetime

    with pytest.raises(ValueError):
        sg_statutes.in_extraction_window(datetime(2026, 12, 20, 4, 0))


@pytest.mark.parametrize("act", ["../etc", "TEST2026\n"])
def test_sso_bad_act_code(act):
    with pytest.raises(SourceError):
        SgStatutesAdapter(act)


# ----------------------------------------------------------------------- pipeline


def test_fetched_provisions_build_end_to_end(fixtures_dir, tmp_path):
    adapters = [
        EcfrAdapter(["title=31,part=1010"], client=client(ecfr_fetch(fixtures_dir)), clock=CLOCK),
        EurLexAdapter(["DORA"], client=client(cellar_fetch(fixtures_dir)), clock=CLOCK),
        SgStatutesAdapter("SFA2001", path=fixtures_dir / "sso_SFA2001.html"),
    ]
    result = build(adapters, out_dir=tmp_path)
    assert result.records
    assert {r.metadata.get("jurisdiction") for r in result.records} >= {"US", "EU"}
