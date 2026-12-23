import pytest

from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.xml_parser import ParsedLaw, ParsedSection


def test_resolve_law_by_code_amtabk_slug_and_title(populated_db: LawDatabase):
    assert populated_db.resolve_law("BGB")["slug"] == "bgb"
    assert populated_db.resolve_law("bgb")["slug"] == "bgb"
    assert populated_db.resolve_law("SGB 5")["slug"] == "sgb_5"
    assert populated_db.resolve_law("SGB V")["slug"] == "sgb_5"
    assert populated_db.resolve_law("sgb_5")["slug"] == "sgb_5"
    assert populated_db.resolve_law("Grundgesetz")["slug"] == "gg"


def test_find_laws_matches_both_abbreviations_and_titles(populated_db: LawDatabase):
    # Match by abbreviation
    res_code = populated_db.find_laws("BGB")
    assert res_code[0]["slug"] == "bgb"

    # Match by German title (was completely broken in original codebase!)
    res_title = populated_db.find_laws("Krankenversicherung")
    assert any(r["slug"] == "sgb_5" for r in res_title)

    res_gg = populated_db.find_laws("Grundgesetz")
    assert res_gg[0]["slug"] == "gg"


def test_get_section_supports_paragraphs_articles_annexes_and_absatz(populated_db: LawDatabase):
    p = populated_db.get_section("BGB", "823")
    assert p["paragraph"] == "§ 823"
    assert p["url"] == "https://www.gesetze-im-internet.de/bgb/__823.html"
    assert "Buch 2" in p["gliederung"]

    p_sym = populated_db.get_section("BGB", "§ 823", absatz="1")
    assert p_sym["absatz"] == "1"
    assert "Eigentum" in p_sym["text"]
    assert "gleiche Verpflichtung" not in p_sym["text"]

    art = populated_db.get_section("GG", "1")
    assert art["paragraph"] == "Art 1"
    assert art["url"] == "https://www.gesetze-im-internet.de/gg/art_1.html"

    art_explicit = populated_db.get_section("GG", "Art. 1", absatz="3")
    assert "binden Gesetzgebung" in art_explicit["text"]

    anlage = populated_db.get_section("BGB", "Anlage 1")
    assert "| Stufe | Betrag |" in anlage["text"]

    sgb = populated_db.get_section("SGB V", "1")
    assert sgb["url"] == "https://www.gesetze-im-internet.de/sgb_5/__1.html"


def test_get_law_toc(populated_db: LawDatabase):
    toc = populated_db.get_law_toc("BGB")
    assert toc["law"] == "BGB"
    assert toc["section_count"] == 3
    assert [s["enbez"] for s in toc["sections"]] == ["§ 823", "§ 14a", "Anlage 1"]


def test_search_filters_in_sql_before_limit_and_handles_special_chars(tmp_path):
    db = LawDatabase(tmp_path / "sql_filter.db")
    try:
        # Insert 30 paragraphs in Law A containing "Schadensersatz" and 1 in Law B
        sections_a = [
            ParsedSection(
                position=i,
                enbez=f"§ {i}",
                norm_key=str(i),
                norm_type="paragraph",
                title="Schadensersatz",
                gliederung=None,
                doknr=None,
                url=f"https://www.gesetze-im-internet.de/lawa/__{i}.html",
                content="Schadensersatz Schadensersatz bei E-Mail-Versand.",
            )
            for i in range(1, 31)
        ]
        db.upsert_law(
            ParsedLaw(
                slug="lawa",
                jurabk="LawA",
                amtabk=None,
                kurzue=None,
                langue="Gesetz A",
                toc_title="Gesetz A",
                doknr=None,
                builddate=None,
                ausfertigung_datum=None,
                fundstelle=None,
                stand=None,
                xml_url="https://www.gesetze-im-internet.de/lawa/xml.zip",
                aliases=["lawa"],
                sections=sections_a,
            )
        )
        db.upsert_law(
            ParsedLaw(
                slug="lawb",
                jurabk="LawB",
                amtabk=None,
                kurzue=None,
                langue="Gesetz B",
                toc_title="Gesetz B",
                doknr=None,
                builddate=None,
                ausfertigung_datum=None,
                fundstelle=None,
                stand=None,
                xml_url="https://www.gesetze-im-internet.de/lawb/xml.zip",
                aliases=["lawb"],
                sections=[
                    ParsedSection(
                        position=1,
                        enbez="§ 1",
                        norm_key="1",
                        norm_type="paragraph",
                        title="Haftung",
                        gliederung=None,
                        doknr=None,
                        url="https://www.gesetze-im-internet.de/lawb/__1.html",
                        content="Einmaliges Vorkommen von Schadensersatz.",
                    )
                ],
            )
        )

        # Even though LawA has 30 higher-ranked hits (> limit=20), filtering to LawB MUST return LawB!
        res = db.search("Schadensersatz", laws=["LawB"], limit=5)
        assert len(res) == 1
        assert res[0]["slug"] == "lawb"

        # Special punctuation (hyphens, §) must not raise sqlite3.OperationalError
        res_punct = db.search("E-Mail-Versand")
        assert len(res_punct) > 0
        res_para = db.search("§ 1")
        assert isinstance(res_para, list)
    finally:
        db.close()


def test_delete_laws_not_in(populated_db: LawDatabase):
    removed = populated_db.delete_laws_not_in({"bgb", "gg"})
    assert removed == 1
    assert populated_db.resolve_law("sgb_5") is None
    assert populated_db.count_laws() == 2
    # FTS entries for deleted law must also be gone
    assert populated_db.search("Solidargemeinschaft") == []


def test_in_section_filtering_and_pagination_for_huge_annexes(tmp_path):
    db = LawDatabase(tmp_path / "huge.db")
    try:
        rows = "\n".join(
            f"| {1000 + i} | Leistung Nummer {i} Beschreibung | {i} |"
            for i in range(1, 300)
        )
        big_table = (
            "### B.\n\n"
            "### Prophylaktische Leistungen\n\n"
            "| Nummer | Leistung | Punktzahl |\n"
            "| --- | --- | --- |\n"
            + rows
            + "\n| 1040 | Professionelle Zahnreinigung | 28 |"
        )
        db.upsert_law(
            ParsedLaw(
                slug="goz_1987",
                jurabk="GOZ 1987",
                amtabk=None,
                kurzue=None,
                langue="Gebührenordnung für Zahnärzte",
                toc_title="Gebührenordnung für Zahnärzte",
                doknr="BJNR023160987",
                builddate=None,
                ausfertigung_datum="1987-10-22",
                fundstelle=None,
                stand=None,
                xml_url="https://www.gesetze-im-internet.de/goz_1987/xml.zip",
                aliases=["goz_1987", "goz 1987", "goz"],
                sections=[
                    ParsedSection(
                        position=1,
                        enbez="Anlage 1",
                        norm_key="anlage 1",
                        norm_type="anlage",
                        title="Gebührenverzeichnis",
                        gliederung=None,
                        doknr="BJNE0015",
                        url="https://www.gesetze-im-internet.de/goz_1987/anlage_1.html",
                        content=big_table,
                    )
                ],
            )
        )

        # 1. Default pagination truncates cleanly when max_chars exceeded
        page1 = db.get_section("GOZ", "Anlage 1", max_chars=2000)
        assert page1["truncated"] is True
        assert page1["next_offset"] > 0
        assert len(page1["text"]) <= 2000

        # 2. Filtering inside huge section returns heading + table header + matching row only!
        filtered = db.get_section("GOZ", "Anlage 1", query="Zahnreinigung")
        assert filtered["filter_matches"] == 1
        assert "### Prophylaktische Leistungen" in filtered["text"]
        assert "| Nummer | Leistung | Punktzahl |" in filtered["text"]
        assert "| 1040 | Professionelle Zahnreinigung | 28 |" in filtered["text"]
        assert "Leistung Nummer 1 " not in filtered["text"]
        assert "truncated" not in filtered
    finally:
        db.close()


def test_german_stemming_umlauts_compounds_and_untouched_text(tmp_path):
    db = LawDatabase(tmp_path / "german_search.db")
    try:
        db.upsert_law(
            ParsedLaw(
                slug="bgb",
                jurabk="BGB",
                amtabk="BGB",
                kurzue="Bürgerliches Gesetzbuch",
                langue="Bürgerliches Gesetzbuch",
                toc_title="Bürgerliches Gesetzbuch",
                doknr="BJNR001950896",
                builddate=None,
                ausfertigung_datum="1896-08-18",
                fundstelle=None,
                stand=None,
                xml_url="https://www.gesetze-im-internet.de/bgb/xml.zip",
                aliases=["bgb"],
                sections=[
                    ParsedSection(
                        position=1,
                        enbez="§ 543",
                        norm_key="543",
                        norm_type="paragraph",
                        title="Außerordentliche fristlose Kündigung aus wichtigem Grund",
                        gliederung="Buch 2",
                        doknr="BJNE0543",
                        url="https://www.gesetze-im-internet.de/bgb/__543.html",
                        content=(
                            "(1) Jede Vertragspartei kann das Mietverhältnis aus wichtigem Grund "
                            "außerordentlich fristlos kündigen. Die Straße vor dem Haus bleibt unberührt."
                        ),
                    ),
                    ParsedSection(
                        position=2,
                        enbez="§ 823",
                        norm_key="823",
                        norm_type="paragraph",
                        title="Schadensersatzpflicht",
                        gliederung="Buch 2",
                        doknr="BJNE0823",
                        url="https://www.gesetze-im-internet.de/bgb/__823.html",
                        content=(
                            "(1) Wer vorsätzlich oder fahrlässig das Eigentum eines anderen verletzt, "
                            "ist zum Ersatz des daraus entstehenden Schadens verpflichtet."
                        ),
                    ),
                ],
            )
        )

        # 1. Umlaut & ß variants match untouched German text
        for q in ("Kündigung", "Kuendigung", "Kundigung", "kündigen"):
            res = db.search(q)
            assert any(r["paragraph"] == "§ 543" for r in res), f"Failed for {q}"

        res_strasse = db.search("Strasse")
        assert len(res_strasse) == 1
        assert res_strasse[0]["paragraph"] == "§ 543"
        # Snippet preserves original German ß and highlights it
        assert "**Straße**" in res_strasse[0]["match"]

        res_aussen = db.search("ausserordentlich")
        assert any(r["paragraph"] == "§ 543" for r in res_aussen)
        assert "**außerordentlich**" in res_aussen[0]["match"]

        # 2. German inflection stemming (Eigentümer -> Eigentum, Schäden -> Schaden, Verträge -> Vertrag)
        res_eig = db.search("Eigentümer")
        assert any(r["paragraph"] == "§ 823" for r in res_eig)
        assert "**Eigentum**" in res_eig[0]["match"]

        res_schaeden = db.search("Schaeden")
        assert any(r["paragraph"] == "§ 823" for r in res_schaeden)

        # 3. Compound-prefix expansion (Schadensersatz -> Schadensersatzpflicht in title)
        res_comp = db.search("Schadensersatz")
        assert any(r["paragraph"] == "§ 823" for r in res_comp)

        # 4. Quoted phrase with stemming ("wichtiger Grund" matches "wichtigem Grund")
        res_phrase = db.search('"wichtiger Grund"')
        assert len(res_phrase) == 1
        assert res_phrase[0]["paragraph"] == "§ 543"

        # 5. Multi-term OR fallback when strict AND returns zero results
        res_fallback = db.search("Mietverhältnis Phantombegriff")
        assert len(res_fallback) == 1
        assert res_fallback[0]["paragraph"] == "§ 543"

        # 6. Explicit NOT must be respected (no relaxation violating NOT)
        res_not = db.search("Mietverhältnis NOT Straße")
        assert res_not == []

        # 7. Stored official text in `sections` is completely untouched
        sec = db.get_section("BGB", "543")
        assert "außerordentlich fristlos kündigen. Die Straße" in sec["text"]
    finally:
        db.close()
