import io
import zipfile

import pytest

from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.xml_parser import parse_law_xml


SAMPLE_TOC_XML = b"""<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE items SYSTEM "http://www.gesetze-im-internet.de/dtd/1.0/gii-toc.dtd">
<items>
  <item>
    <title>B\xc3\xbcrgerliches Gesetzbuch</title>
    <link>http://www.gesetze-im-internet.de/bgb/xml.zip</link>
  </item>
  <item>
    <title>Grundgesetz f\xc3\xbcr die Bundesrepublik Deutschland</title>
    <link>http://www.gesetze-im-internet.de/gg/xml.zip</link>
  </item>
  <item>
    <title>Sozialgesetzbuch (SGB) F\xc3\xbcnftes Buch (V)</title>
    <link>http://www.gesetze-im-internet.de/sgb_5/xml.zip</link>
  </item>
</items>
"""


SAMPLE_BGB_XML = """<?xml version="1.0" encoding="utf-8"?>
<dokumente builddate="20261202205512" doknr="BJNR001950896">
  <norm builddate="20261202205512" doknr="BJNR001950896">
    <metadaten>
      <jurabk>BGB</jurabk>
      <amtabk>BGB</amtabk>
      <ausfertigung-datum>1896-08-18</ausfertigung-datum>
      <fundstelle typ="amtlich">
        <periodikum>BGBl I</periodikum>
        <zitstelle>2002, 42</zitstelle>
      </fundstelle>
      <kurzue>Bürgerliches Gesetzbuch</kurzue>
      <langue>Bürgerliches Gesetzbuch</langue>
      <standangabe>
        <standtyp>Stand</standtyp>
        <standkommentar>Zuletzt geändert durch Art. 1 G v. 1.12.2026 I Nr. 100</standkommentar>
      </standangabe>
    </metadaten>
  </norm>

  <norm builddate="20261202205512" doknr="BJNR001950896BJNG000100000">
    <metadaten>
      <jurabk>BGB</jurabk>
      <gliederungseinheit>
        <gliederungskennzahl>020</gliederungskennzahl>
        <gliederungsbez>Buch 2</gliederungsbez>
        <gliederungstitel>Recht der Schuldverhältnisse</gliederungstitel>
      </gliederungseinheit>
    </metadaten>
  </norm>

  <norm builddate="20261202205512" doknr="BJNR001950896BJNG000200000">
    <metadaten>
      <jurabk>BGB</jurabk>
      <gliederungseinheit>
        <gliederungskennzahl>020080</gliederungskennzahl>
        <gliederungsbez>Abschnitt 8</gliederungsbez>
        <gliederungstitel>Einzelne Schuldverhältnisse</gliederungstitel>
      </gliederungseinheit>
    </metadaten>
  </norm>

  <norm builddate="20261202205512" doknr="BJNR001950896BJNE082300000">
    <metadaten>
      <jurabk>BGB</jurabk>
      <enbez>§ 823</enbez>
      <titel format="XML">Schadensersatzpflicht</titel>
    </metadaten>
    <textdaten>
      <text format="XML">
        <Content>
          <P>(1) Wer vorsätzlich oder fahrlässig das Leben, den Körper, die Gesundheit, die Freiheit, das Eigentum oder ein sonstiges Recht eines anderen widerrechtlich verletzt, ist dem anderen zum Ersatz des daraus entstehenden Schadens verpflichtet.</P>
          <P>(2) Die gleiche Verpflichtung trifft denjenigen, welcher gegen ein den Schutz eines anderen bezweckendes Gesetz verstößt.</P>
        </Content>
      </text>
    </textdaten>
  </norm>

  <norm builddate="20261202205512" doknr="BJNR001950896BJNE0014A0000">
    <metadaten>
      <jurabk>BGB</jurabk>
      <enbez>§ 14a</enbez>
      <titel format="XML">Sonderregelungen für E-Mail-Zustellung</titel>
    </metadaten>
    <textdaten>
      <text format="XML">
        <Content>
          <P>
            (1) Folgende Voraussetzungen gelten:
            <DL Type="arabic">
              <DT>1.</DT>
              <DD><LA>elektronische Übermittlung per E-Mail,</LA></DD>
              <DT>2.</DT>
              <DD>
                <LA>
                  Nachweis durch
                  <DL Type="alpha">
                    <DT>a)</DT>
                    <DD><LA>qualifizierte Signatur oder</LA></DD>
                    <DT>b)</DT>
                    <DD><LA>Bestätigung.</LA></DD>
                  </DL>
                </LA>
              </DD>
            </DL>
          </P>
          <P>(2) Weitere Details ergeben sich aus Anlage 1.</P>
        </Content>
      </text>
    </textdaten>
  </norm>

  <norm builddate="20261202205512" doknr="BJNR001950896BJNE900100000">
    <metadaten>
      <jurabk>BGB</jurabk>
      <enbez>Anlage 1</enbez>
      <titel format="XML">Gebührentabelle</titel>
    </metadaten>
    <textdaten>
      <text format="XML">
        <Content>
          <table frame="all">
            <tgroup cols="2">
              <thead>
                <row>
                  <entry>Stufe</entry>
                  <entry>Betrag</entry>
                </row>
              </thead>
              <tbody>
                <row>
                  <entry>1</entry>
                  <entry>50 EUR</entry>
                </row>
                <row>
                  <entry>2</entry>
                  <entry>100 EUR</entry>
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


SAMPLE_GG_XML = """<?xml version="1.0" encoding="utf-8"?>
<dokumente builddate="20261201100000" doknr="BJNR000010949">
  <norm builddate="20261201100000" doknr="BJNR000010949">
    <metadaten>
      <jurabk>GG</jurabk>
      <amtabk>GG</amtabk>
      <ausfertigung-datum>1949-05-23</ausfertigung-datum>
      <kurzue>Grundgesetz</kurzue>
      <langue>Grundgesetz für die Bundesrepublik Deutschland</langue>
    </metadaten>
  </norm>

  <norm builddate="20261201100000" doknr="BJNR000010949BJNE001601305">
    <metadaten>
      <jurabk>GG</jurabk>
      <enbez>Präambel</enbez>
    </metadaten>
    <textdaten>
      <text format="XML">
        <Content>
          <P>Im Bewußtsein seiner Verantwortung vor Gott und den Menschen...</P>
        </Content>
      </text>
    </textdaten>
  </norm>

  <norm builddate="20261201100000" doknr="BJNR000010949BJNG000100314">
    <metadaten>
      <jurabk>GG</jurabk>
      <gliederungseinheit>
        <gliederungskennzahl>010</gliederungskennzahl>
        <gliederungsbez>I.</gliederungsbez>
        <gliederungstitel>Die Grundrechte</gliederungstitel>
      </gliederungseinheit>
    </metadaten>
  </norm>

  <norm builddate="20261201100000" doknr="BJNR000010949BJNE001700314">
    <metadaten>
      <jurabk>GG</jurabk>
      <enbez>Art 1</enbez>
    </metadaten>
    <textdaten>
      <text format="XML">
        <Content>
          <P>(1) Die Würde des Menschen ist unantastbar. Sie zu achten und zu schützen ist Verpflichtung aller staatlichen Gewalt.</P>
          <P>(2) Das Deutsche Volk bekennt sich darum zu unverletzlichen und unveräußerlichen Menschenrechten.</P>
          <P>(3) Die nachfolgenden Grundrechte binden Gesetzgebung, vollziehende Gewalt und Rechtsprechung als unmittelbar geltendes Recht.</P>
        </Content>
      </text>
    </textdaten>
  </norm>
</dokumente>
""".encode("utf-8")


SAMPLE_SGB5_XML = """<?xml version="1.0" encoding="utf-8"?>
<dokumente builddate="20261201100000" doknr="BJNR024820988">
  <norm builddate="20261201100000" doknr="BJNR024820988">
    <metadaten>
      <jurabk>SGB 5</jurabk>
      <langue>Sozialgesetzbuch (SGB) Fünftes Buch (V) - Gesetzliche Krankenversicherung -</langue>
    </metadaten>
  </norm>
  <norm builddate="20261201100000" doknr="BJNR024820988BJNE000100000">
    <metadaten>
      <jurabk>SGB 5</jurabk>
      <enbez>§ 1</enbez>
      <titel>Solidarität und Eigenverantwortung</titel>
    </metadaten>
    <textdaten>
      <text format="XML">
        <Content>
          <P>Die Krankenversicherung als Solidargemeinschaft hat die Aufgabe, die Gesundheit der Versicherten zu erhalten. Schadensersatz wird hier nur am Rande erwähnt.</P>
        </Content>
      </text>
    </textdaten>
  </norm>
</dokumente>
""".encode("utf-8")


def make_zip(filename: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, content)
    return buf.getvalue()


@pytest.fixture
def populated_db(tmp_path):
    db = LawDatabase(tmp_path / "test_laws.db")
    db.upsert_law(parse_law_xml(SAMPLE_BGB_XML, slug="bgb"), etag='"bgb-1"')
    db.upsert_law(parse_law_xml(SAMPLE_GG_XML, slug="gg"), etag='"gg-1"')
    db.upsert_law(parse_law_xml(SAMPLE_SGB5_XML, slug="sgb_5"), etag='"sgb5-1"')
    yield db
    db.close()
