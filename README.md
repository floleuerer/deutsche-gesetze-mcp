# Deutsche Gesetze MCP Server

Ein [Model Context Protocol (MCP)](https://modelcontextprotocol.io) Server für deutsche Bundesgesetze und Rechtsverordnungen — **direkt geparst aus den offiziellen XML-Daten von [gesetze-im-internet.de](https://www.gesetze-im-internet.de)** ohne externe Zwischenprojekte.

## Features

* **Direktes XML-Parsing ohne Fremdprojekte**: Lädt `gii-toc.xml` und die offiziellen `xml.zip`-Pakete direkt vom Bundesministerium der Justiz / Bundesamt für Justiz — kein veraltetes `bundestag/gesetze` und kein `gesetze-tools` mehr nötig.
* **Schnelle, inkrementelle Updates**: Nutzt parallele HTTP/2-Requests mit `If-None-Match` (`ETag`) und `If-Modified-Since` (`304 Not Modified`). Unveränderte Gesetze werden übersprungen, entfernte Gesetze automatisch bereinigt.
* **Persistente SQLite + FTS5 Datenbank**: Sofortiger Serverstart (< 10 ms), geringer RAM-Verbrauch und BM25-gerankte Volltextsuche (inkl. sauberer Umlaut-Unterstützung und SQL-Filterung nach Gesetzen).
* **Vollständige Norm-Unterstützung**: Paragraphen (`§ 823`, `§ 14a`), Artikel (`Art 1` im Grundgesetz/EGBGB), Anlagen (`Anlage 1`), Absätze (`absatz="1"`), Gliederungspfade, Tabellen als Markdown und exakte `gesetze-im-internet.de`-URLs.
* **Flexible Transports**: Unterstützt sowohl `streamable-http` (Port 8001, z.B. für Docker / Google ADK) als auch `stdio` (z.B. für Claude Desktop, Cursor, CLI-Agenten).

## Schnellstart (Lokal mit `uv`)

1. **Abhängigkeiten installieren:**
   ```bash
   uv sync
   ```

2. **Gesetze synchronisieren:**

   *Mit der kuratierten Standardauswahl aus `.env.example` (empfohlen, 114 wichtigste Bundesgesetze):*
   ```bash
   cp .env.example .env
   uv run deutsche-gesetze-sync
   ```

   *Oder gezielt einzelne Gesetze synchronisieren (~1–2 Sekunden):*
   ```bash
   uv run deutsche-gesetze-sync --laws bgb stgb hgb gg estg sgb_5 ao_1977
   ```

   > **Hinweis:** Ein vollständiger Download aller ~6.800 Bundesgesetze (`SYNC_LAWS` leer) sollte vermieden werden, da `gesetze-im-internet.de` bei vielen Requests in kurzer Zeit Rate-Limits bzw. temporäre IP-Sperren auslösen kann. Details siehe [Standard-Gesetzesauswahl & Rate Limits](#standard-gesetzesauswahl--rate-limits).

   *Datenbank-Status prüfen:*
   ```bash
   uv run deutsche-gesetze-sync --status
   ```

3. **MCP Server starten:**

   *HTTP (Standard, `http://localhost:8001/mcp`, Health-Check unter `GET http://localhost:8001/health`):*
   ```bash
   uv run deutsche-gesetze-mcp
   ```

   *Stdio (für lokale MCP-Clients):*
   ```bash
   uv run deutsche-gesetze-mcp --transport stdio
   ```

## Docker

Das Docker-Image klont kein veraltetes GitHub-Repository mehr, sondern synchronisiert die Daten bei leerer Datenbank automatisch beim Start und hält sie optional täglich inkrementell aktuell (mit persistentem Volume unter `/app/data`).

### Mit Docker Compose (empfohlen)

1. `.env` aus der Vorlage anlegen (aktiviert die kuratierte Auswahl der 114 wichtigsten Gesetze sowie `MAX_CONCURRENCY=4` und erlaubt die Port-Konfiguration):
   ```bash
   cp .env.example .env
   # Optional in .env z.B. PORT=8080 oder SYNC_LAWS anpassen
   ```

2. Container starten:
   ```bash
   docker compose up -d --build
   ```

Der Server ist dann unter `http://localhost:<PORT>/mcp` erreichbar (Standard: `8001`).

### Direkt mit `docker`

```bash
docker build -t deutsche-gesetze-mcp .

# Mit persistentem Volume starten (synchronisiert automatisch beim ersten Start):
docker run -p 8001:8001 -v "$(pwd)/data:/app/data" deutsche-gesetze-mcp

# Optional nur bestimmte Gesetze synchronisieren:
docker run -p 8001:8001 -v "$(pwd)/data:/app/data" \
  -e 'SYNC_LAWS=["bgb","stgb","hgb","gg"]' \
  deutsche-gesetze-mcp

# Manuelles inkrementelles Update ausführen:
docker run --rm -v "$(pwd)/data:/app/data" deutsche-gesetze-mcp uv run --no-sync deutsche-gesetze-sync
```

## Konfiguration

Alle Einstellungen können über Umgebungsvariablen oder eine `.env`-Datei gesetzt werden (siehe `src/deutsche_gesetze_mcp/config.py`):

| Variable | Beschreibung | Standardwert |
| :--- | :--- | :--- |
| `DB_PATH` | Pfad zur SQLite-Datenbankdatei. | `data/laws.db` |
| `TRANSPORT` | MCP-Transport (`streamable-http` oder `stdio`). | `streamable-http` |
| `HOST` | Bind-Host für HTTP-Transport. | `0.0.0.0` |
| `PORT` | Port für HTTP-Transport. | `8001` |
| `MCP_PATH` | HTTP-Endpunktpfad für Streamable HTTP MCP. | `/mcp` |
| `MCP_STATELESS` | Zustandsloser HTTP-Betrieb (`true` empfohlen für Docker/Proxies). | `true` |
| `SYNC_LAWS` | Optionale JSON-Liste von Slugs (z.B. `["bgb","gg"]`). Leer = alle Gesetze. | `None` |
| `SYNC_ON_STARTUP` | Synchronisiert beim Start automatisch, falls die DB leer ist. | `false` (`true` in Docker) |
| `AUTO_UPDATE_INTERVAL_HOURS` | Intervall in Stunden für automatische Hintergrund-Updates (`0` = aus). | `0` (`24` in Docker) |
| `MAX_CONCURRENCY` | Maximale parallele HTTP/2-Requests beim Sync. | `4` |

## Standard-Gesetzesauswahl & Rate Limits

> **Wichtig:** Vermeide nach Möglichkeit einen vollständigen Download aller ~6.800 Bundesgesetze (leeres `SYNC_LAWS`). Die Server von `gesetze-im-internet.de` (`juris.de`) können bei tausenden parallelen oder schnell aufeinanderfolgenden Requests Rate-Limits bzw. temporäre IP-Sperren (`ConnectTimeout`) verhängen. Nutze daher die kuratierte Auswahl in [`.env.example`](./.env.example) und halte `MAX_CONCURRENCY` moderat (Standard: `4`).

Die Vorlage [`.env.example`](./.env.example) konfiguriert über `SYNC_LAWS` standardmäßig die **114 wichtigsten deutschen Bundesgesetze** (in wenigen Sekunden synchronisiert und problemlos erweiterbar):

* **Verfassungs- & Öffentliches Recht (15):** GG, BVerfGG, VwVfG, VwGO, BauGB (`bbaug`), BImSchG, AufenthG, AsylG, StAG, BMG, IFG, BDSG, TDDDG (`ttdsg`), DDG, GewO
* **Zivilrecht, Prozess & Verkehr (19):** BGB, EGBGB (`bgbeg`), ZPO, FamFG, ZVG, GBO, WEG (`woeigg`), BeurkG, ProdHaftG, VVG, RVG, GKG, GNotKG, JVEG, RPflG, StVG, StVO, FeV, BKatV
* **Insolvenz- & Restrukturierungsrecht (10):** InsO, EGInsO, InsVV, StaRUG, AnfG, InsoBekV, VbrInsVV, COVInsAG/SanInsKG, InsStatG, SchVG
* **Handels-, Gesellschafts-, Wirtschafts- & Energierecht (20):** HGB, GmbHG, AktG, UmwG, GenG, PartGG, PublG, GWB, UWG, PAngV, UrhG, PatG, MarkenG, KWG (`kredwg`), WpHG, GwG, TKG, EnWG, EEG, GEG
* **Arbeitsrecht (14):** KSchG, TzBfG, ArbZG, BUrlG, EntgFG, BetrVG, BetrAVG, AGG, MuSchG, BEEG, MiLoG, AÜG (`a_g`), ArbGG, NachwG
* **Straf- & Ordnungswidrigkeitenrecht (8):** StGB, StPO, OWiG, GVG, JGG, BtMG, KCanG, WaffG
* **Steuerrecht (10):** AO, EStG, UStG, KStG, GewStG, ErbStG, GrEStG, BewG, FGO, AStG
* **Sozialrecht (14):** SGB I–XII & XIV (`sgb_1`–`sgb_12`, `sgb_14`), SGG
* **Gesundheit & Gebührenordnungen (4):** GOÄ (`go__1982`), GOZ (`goz_1987`), AMG, IfSG

Weitere Gesetze können jederzeit über ihren Slug von `gesetze-im-internet.de` in `SYNC_LAWS` ergänzt oder gezielt per `deutsche-gesetze-sync --laws <slug>` nachgeladen werden.

## Verfügbare MCP-Tools

1. **`get_lawlibrary(law: str | None = None, limit: int = 25)`**
   * Durchsucht verfügbare Gesetze nach Abkürzung (`BGB`, `GG`, `SGB V`) **und** Titel (`Grundgesetz`, `Mietrecht`, `Handelsgesetzbuch`).
2. **`get_paragraph(law: str, paragraph: str, absatz: str | None = None, query: str | None = None, offset: int = 0, max_chars: int = 20000)`**
   * Ruft einen Paragraphen (`823`, `§ 823`, `14a`), Artikel (`Art 1`, `1`), zusammengesetzte Normen (`Art 229 § 1` im EGBGB) oder Anlagen (`Anlage 1`) ab — optional gefiltert auf einen Absatz (`absatz="1"`).
   * Für sehr große tabellarische Anlagen (z.B. GOZ `Anlage 1`, GOÄ `Anlage`, RVG `Anlage 1`, BKatV `Anlage`, EStG `§ 3`) filtert `query` gezielt nach Zeilen/Einträgen inkl. Abschnittsüberschriften und Tabellenkopf (z.B. `law="GOZ", paragraph="Anlage 1", query="1040"`), während `offset`/`max_chars` sauber paginieren.
   * Liefert Volltext, Titel, Gliederungspfad, Aktualitätsstand (`Stand`) und die exakte URL auf `gesetze-im-internet.de`.
3. **`get_law_toc(law: str)`**
   * Liefert Metadaten (`Ausfertigungsdatum`, `Fundstelle`, `Stand`) sowie das vollständige Inhaltsverzeichnis (Gliederung + alle Paragraphen/Artikel/Anlagen) eines Gesetzes.
4. **`search_laws(query: str, laws: list[str] | None = None, limit: int = 20)`**
   * BM25-gerankte Volltextsuche über alle oder ausgewählte Gesetze (`laws=["BGB", "HGB"]`) mit Textausschnitten und exakten URLs.
5. **`get_database_status()`**
   * Zeigt Anzahl der geladenen Gesetze/Normen, Datenbankgröße und Zeitpunkt der letzten Synchronisation.

## Integration mit MCP-Clients

### Google ADK Agent
Ein Beispiel-Agent liegt im Ordner [google-adk-agent](./google-adk-agent) und verbindet sich standardmäßig mit `http://localhost:8001/mcp`.

### Lokale Stdio-Clients (z.B. Claude Desktop / Cursor)
```json
{
  "mcpServers": {
    "deutsche-gesetze": {
      "command": "uv",
      "args": ["--directory", "/pfad/zu/deutsche-gesetze-mcp", "run", "deutsche-gesetze-mcp", "--transport", "stdio"]
    }
  }
}
```

## Tests

```bash
uv run pytest
```

## Lizenz

Siehe [LICENSE](LICENSE).
