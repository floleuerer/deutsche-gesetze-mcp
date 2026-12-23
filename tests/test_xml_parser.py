from pathlib import Path

from deutsche_gesetze_mcp.xml_parser import (
    build_section_url,
    extract_absatz,
    parse_law_xml,
    parse_law_zip,
    parse_toc_xml,
)
from tests.conftest import SAMPLE_BGB_XML, SAMPLE_GG_XML, SAMPLE_TOC_XML, make_zip


def test_parse_toc_xml_upgrades_https_and_extracts_slugs():
    entries = parse_toc_xml(SAMPLE_TOC_XML)
    assert len(entries) == 3
    assert entries[0].slug == "bgb"
    assert entries[0].xml_url == "https://www.gesetze-im-internet.de/bgb/xml.zip"
    assert entries[1].slug == "gg"
    assert entries[2].slug == "sgb_5"


def test_parse_bgb_xml_metadata_gliederung_lists_and_tables():
    law = parse_law_xml(SAMPLE_BGB_XML, slug="bgb")
    assert law.jurabk == "BGB"
    assert law.langue == "Bürgerliches Gesetzbuch"
    assert law.ausfertigung_datum == "1896-08-18"
    assert law.fundstelle == "BGBl I 2002, 42"
    assert "1.12.2026" in (law.stand or "")
    assert len(law.sections) == 3

    sec_823 = law.sections[0]
    assert sec_823.enbez == "§ 823"
    assert sec_823.norm_key == "823"
    assert sec_823.norm_type == "paragraph"
    assert sec_823.title == "Schadensersatzpflicht"
    assert sec_823.gliederung == "Buch 2 - Recht der Schuldverhältnisse > Abschnitt 8 - Einzelne Schuldverhältnisse"
    assert sec_823.url == "https://www.gesetze-im-internet.de/bgb/__823.html"

    sec_14a = law.sections[1]
    assert sec_14a.norm_key == "14a"
    assert "1. elektronische Übermittlung per E-Mail," in sec_14a.content
    assert "a) qualifizierte Signatur oder" in sec_14a.content
    assert sec_14a.url == "https://www.gesetze-im-internet.de/bgb/__14a.html"

    anlage = law.sections[2]
    assert anlage.norm_type == "anlage"
    assert anlage.url == "https://www.gesetze-im-internet.de/bgb/anlage_1.html"
    assert "| Stufe | Betrag |" in anlage.content
    assert "| 1 | 50 EUR |" in anlage.content


def test_parse_gg_xml_articles_and_praeambel():
    law = parse_law_xml(SAMPLE_GG_XML, slug="gg")
    assert law.jurabk == "GG"
    assert len(law.sections) == 2

    praeambel = law.sections[0]
    assert praeambel.enbez == "Präambel"
    assert praeambel.url == "https://www.gesetze-im-internet.de/gg/pr_ambel.html"

    art_1 = law.sections[1]
    assert art_1.enbez == "Art 1"
    assert art_1.norm_type == "article"
    assert art_1.norm_key == "1"
    assert art_1.gliederung == "I. - Die Grundrechte"
    assert art_1.url == "https://www.gesetze-im-internet.de/gg/art_1.html"


def test_parse_law_zip():
    zbytes = make_zip("BJNR001950896.xml", SAMPLE_BGB_XML)
    law = parse_law_zip(zbytes, slug="bgb")
    assert law.jurabk == "BGB"
    assert len(law.sections) == 3


def test_extract_absatz():
    law = parse_law_xml(SAMPLE_BGB_XML, slug="bgb")
    content_823 = law.sections[0].content

    abs1, avail = extract_absatz(content_823, "1")
    assert abs1 is not None
    assert "Leben, den Körper" in abs1
    assert "gleiche Verpflichtung" not in abs1

    abs2, _ = extract_absatz(content_823, "(2)")
    assert abs2 is not None
    assert "gleiche Verpflichtung" in abs2

    missing, avail = extract_absatz(content_823, "9")
    assert missing is None
    assert avail == ["1", "2"]


def test_build_section_url_special_cases():
    assert build_section_url("bgb", "§ 1") == "https://www.gesetze-im-internet.de/bgb/__1.html"
    assert build_section_url("gg", "Art 20a") == "https://www.gesetze-im-internet.de/gg/art_20a.html"
    assert (
        build_section_url("bgb", "(XXXX) §§ 2354 bis 2359", "BJNR001950896", "BJNE230700000")
        == "https://www.gesetze-im-internet.de/bgb/BJNR001950896.html#BJNE230700000"
    )


def test_parse_local_real_xml_samples_if_present():
    sample_dir = Path("prepare_data/gesetze-tools/laws")
    if not sample_dir.exists():
        return
    xml_files = list(sample_dir.rglob("*.xml"))[:25]
    assert len(xml_files) > 0
    for xml_path in xml_files:
        parsed = parse_law_xml(xml_path.read_bytes(), slug=xml_path.parent.name)
        assert parsed.jurabk
        assert parsed.langue


def test_cals_table_colspan_and_rowspan_alignment():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <dokumente doknr="BJNR999999">
      <norm doknr="BJNR999999">
        <metadaten>
          <jurabk>GOZ 1987</jurabk>
          <langue>Gebührenordnung für Zahnärzte</langue>
        </metadaten>
      </norm>
      <norm doknr="BJNR999999BJNE0001">
        <metadaten>
          <jurabk>GOZ 1987</jurabk>
          <enbez>Anlage 1</enbez>
          <titel>(zu § 4)<BR/>Gebührenverzeichnis</titel>
        </metadaten>
        <textdaten>
          <text format="XML">
            <Content>
              <Title><SP><B>B.</B></SP></Title>
              <Title><SP><B>Prophylaktische Leistungen</B></SP></Title>
              <table>
                <tgroup cols="3">
                  <colspec colname="col1" colnum="1"/>
                  <colspec colname="col2" colnum="2"/>
                  <colspec colname="col3" colnum="3"/>
                  <thead>
                    <row>
                      <entry colname="col1">Nummer</entry>
                      <entry colname="col2">Leistung</entry>
                      <entry colname="col3">Punktzahl</entry>
                    </row>
                  </thead>
                  <tbody>
                    <row>
                      <entry namest="col1" nameend="col3"><B>Zwischenüberschrift</B></entry>
                    </row>
                    <row>
                      <entry colname="col1" morerows="1">1040</entry>
                      <entry colname="col2">Professionelle Zahnreinigung <F>•</F> Grundleistung</entry>
                      <entry colname="col3">28</entry>
                    </row>
                    <row>
                      <entry colname="col2">Zusatzhinweis zur Ziffer 1040</entry>
                      <entry colname="col3">je Zahn</entry>
                    </row>
                  </tbody>
                </tgroup>
              </table>
            </Content>
          </text>
        </textdaten>
      </norm>
    </dokumente>
    """.encode("utf-8")

    law = parse_law_xml(xml, slug="goz_1987")
    assert "goz" in law.aliases  # year-stripped alias!
    sec = law.sections[0]
    assert sec.title == "(zu § 4) Gebührenverzeichnis"  # <BR/> turned into space!
    assert "### B." in sec.content
    assert "****" not in sec.content  # no quadruple-asterisk bug!
    assert "| **Zwischenüberschrift** |  |  |" in sec.content
    assert "| 1040 | Professionelle Zahnreinigung • Grundleistung | 28 |" in sec.content
    # Rowspan in col1 keeps 'Zusatzhinweis' in col2 and 'je Zahn' in col3!
    assert "|  | Zusatzhinweis zur Ziffer 1040 | je Zahn |" in sec.content


def test_multi_article_egbgb_and_duplicate_anhang_urls():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <dokumente doknr="BJNR006049896">
      <norm doknr="BJNR006049896">
        <metadaten>
          <jurabk>BGBEG</jurabk>
          <amtabk>EGBGB</amtabk>
          <langue>Einführungsgesetz zum Bürgerlichen Gesetzbuche</langue>
        </metadaten>
      </norm>
      <norm doknr="BJNR006049896BJNE031301377">
        <metadaten>
          <jurabk>BGBEG</jurabk>
          <gliederungseinheit>
            <gliederungskennzahl>050002290</gliederungskennzahl>
            <gliederungsbez>Art 229</gliederungsbez>
          </gliederungseinheit>
          <enbez>§ 1</enbez>
          <titel>Überleitung 229</titel>
        </metadaten>
        <textdaten><text><Content><P>Inhalt 229 § 1.</P></Content></text></textdaten>
      </norm>
      <norm doknr="BJNR006049896BJNE040000000">
        <metadaten>
          <jurabk>BGBEG</jurabk>
          <gliederungseinheit>
            <gliederungskennzahl>050002400</gliederungskennzahl>
            <gliederungsbez>Art 240</gliederungsbez>
          </gliederungseinheit>
          <enbez>§ 1</enbez>
          <titel>Moratorium 240</titel>
        </metadaten>
        <textdaten><text><Content><P>Inhalt 240 § 1.</P></Content></text></textdaten>
      </norm>
      <norm doknr="BJNR006049896BJNE9001">
        <metadaten><jurabk>BGBEG</jurabk><enbez>Anhang</enbez><titel>Tabelle 1</titel></metadaten>
        <textdaten><text><Content><P>Tab 1</P></Content></text></textdaten>
      </norm>
      <norm doknr="BJNR006049896BJNE9002">
        <metadaten><jurabk>BGBEG</jurabk><enbez>Anhang</enbez><titel>Tabelle 2</titel></metadaten>
        <textdaten><text><Content><P>Tab 2</P></Content></text></textdaten>
      </norm>
    </dokumente>
    """.encode("utf-8")

    law = parse_law_xml(xml, slug="bgbeg")
    assert law.sections[0].enbez == "Art 229 § 1"
    assert law.sections[0].url == "https://www.gesetze-im-internet.de/bgbeg/art_229__1.html"
    assert law.sections[1].enbez == "Art 240 § 1"
    assert law.sections[1].url == "https://www.gesetze-im-internet.de/bgbeg/art_240__1.html"
    assert law.sections[2].url == "https://www.gesetze-im-internet.de/bgbeg/anhang.html"
    assert law.sections[3].url == "https://www.gesetze-im-internet.de/bgbeg/anhang_1.html"


def test_single_norm_footnote_only_law():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <dokumente doknr="BJNR508400003">
      <norm doknr="BJNR508400003">
        <metadaten>
          <jurabk>ElbeLotsV 2003</jurabk>
          <langue>Elbe-Lotsverordnung</langue>
        </metadaten>
        <textdaten>
          <fussnoten><Content><P>Kein Textnachweis im BGBl. Teil III.</P></Content></fussnoten>
        </textdaten>
      </norm>
    </dokumente>
    """.encode("utf-8")
    law = parse_law_xml(xml, slug="elbelotsv_2003")
    assert len(law.sections) == 1
    assert "BGBl. Teil III" in law.sections[0].content


def test_file_pdf_attachment_tag():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <dokumente doknr="BJNR404310013">
      <norm doknr="BJNR404310013">
        <metadaten><jurabk>AbfAEV</jurabk><langue>Anzeige- und Erlaubnisverordnung</langue></metadaten>
      </norm>
      <norm doknr="BJNR404310013BJNE0020">
        <metadaten><jurabk>AbfAEV</jurabk><enbez>Anlage 1</enbez></metadaten>
        <textdaten>
          <text><Content>
            <P>Formular: <FILE SRC="bgbl1_2013_j4043-1_0010.pdf" Type="pdf" /></P>
          </Content></text>
        </textdaten>
      </norm>
    </dokumente>
    """.encode("utf-8")
    law = parse_law_xml(xml, slug="abfaev")
    assert "[PDF-Anlage: https://www.gesetze-im-internet.de/abfaev/bgbl1_2013_j4043-1_0010.pdf]" in law.sections[0].content
