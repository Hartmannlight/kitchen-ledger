# Kitchen Ledger Beta

[![CI](https://github.com/Hartmannlight/kitchen-ledger/actions/workflows/ci.yml/badge.svg)](https://github.com/Hartmannlight/kitchen-ledger/actions/workflows/ci.yml)
[![CodeQL](https://github.com/Hartmannlight/kitchen-ledger/actions/workflows/codeql.yml/badge.svg)](https://github.com/Hartmannlight/kitchen-ledger/actions/workflows/codeql.yml)

Kitchen Ledger verbindet gemeinschaftliches Lebensmittellager, Kochen, Nährwerte und eine einfache
Kostenabrechnung in einer touchfreundlichen Webanwendung. Ein Raspberry Pi kann als unpersönliches
Küchenterminal dienen; Einkäufe, private Entnahmen und Portionen werden über kurzlebige QR-Codes auf
dem persönlichen Handy bestätigt.

Das Projekt ist eine selbst hostbare Beta. Es ist für kleine Haushalte, Büros oder Vereine gedacht,
die reale Grammwerte statt grober Portionsschätzungen erfassen möchten.

Eine Installation entspricht einem physischen Lagerort. Der Raspberry Pi ist dessen Terminal, aber
kein Benutzer; Personen übernehmen Einkauf, Entnahme und Portionen über kurzlebige QR-Codes auf dem
eigenen, mit Authentik angemeldeten Handy.

Die vollständigen Abläufe, Annahmen und Systemgrenzen stehen in
[docs/user-stories.md](docs/user-stories.md).

Eine eigenständige, touch-optimierte Küchenanwendung für Tandoor-Rezepte, eine ESP32-Waage, Vorräte, Kosten, Nährwerte und QR-basierte Personenabrechnung. Die Oberfläche benötigt keinen Frontend-Build und bleibt deshalb auf einem Raspberry Pi Zero 2W leichtgewichtig.

## Was die Beta bereits kann

- touchfreundliches Standortmenü mit getrennten Flows für Kochen, Einkauf, Entnahme und Lager
- Tandoor-Suche nach Text sowie Direktaufruf per Rezeptnummer
- frei konfigurierbare Gefäßempfehlungen mit Name, Symbol und einzeln erfasstem Leergewicht
- mobiler Einkaufs-QR mit Bonkamera, Review, Lagerzugang und positiver Kontogutschrift
- privater Lager-Warenkorb mit einmaliger QR-Abbuchung
- Open Food Facts on demand; Produktidentität wird gespeichert, Nährwerte nur als Kochsnapshot
- verschlüsselt gespeicherter, vorab validierter persönlicher Sparky-Schlüssel

- Tandoor-Rezeptliste und -Import, mit vollständig nutzbarem Demo-Rezept als Fallback
- KI-Transformation zu validierten Wiege-/Koch-/Transfer-Schritten über die OpenAI Responses API; deterministischer Fallback ohne API-Key
- beliebig benannte Töpfe, Pfannen, Schüsseln und Bleche mit eigener Tara
- echte gewogene statt geplante Zutatenmengen, Barcode-Scanner als USB-Tastatur
- proportionale Transfers zwischen Gefäßen
- Endverwiegung nach dem Kochen; Verdunstung verändert kcal/100 g, aber nicht die Gesamtkalorien
- portionsweise Entnahme, einmaliger QR-Code, Authentik-/Demo-Anmeldung und Kontobelastung
- Bonfoto-Upload, KI-Vorerkennung oder manuelle Bestätigung, gewichteter Einkaufspreis und Lagerbestand
- MQTT-Waage und eingebauter Waagensimulator mit demselben Datenvertrag
- optionaler SparkyFitness-Export über dessen MCP-Endpunkt

## Sofort starten

```bash
cp .env.example .env
# POSTGRES_PASSWORD und SESSION_SECRET in .env durch zufällige Werte ersetzen
docker compose up --build -d
```

Danach `http://localhost:8000` öffnen. Im Demo-Modus existieren Alex und Sam mit je 25 € Guthaben. Ein Klick auf die Waagenanzeige öffnet den Simulator.

`SITE_NAME` und `SITE_SLUG` benennen die Installation. Für Büro und Zuhause werden getrennte
Compose-Stacks mit eigenen Datenbank-Volumes betrieben. Wenn `KIOSK_TOKEN` gesetzt ist, wird der Pi
einmalig über `http://HOST/terminal/activate?token=TOKEN` aktiviert.

Für lokale Python-Entwicklung:

```bash
uv sync --locked --all-extras
uv run uvicorn app.main:app --reload
```

## Architektur in Kürze

- FastAPI und SQLAlchemy bilden API, Buchungslogik und Inventar ab.
- PostgreSQL speichert Produktiondaten; Tests und einfache lokale Läufe können SQLite verwenden.
- Der Browser-Client wird ohne separaten Frontend-Build direkt ausgeliefert.
- MQTT verbindet eine optionale ESP32-Waage; der eingebaute Simulator nutzt denselben Datenvertrag.
- Tandoor, Open Food Facts, OpenAI und SparkyFitness sind optionale Integrationen mit sicheren
  Fallbacks, wenn sie nicht konfiguriert oder vorübergehend nicht erreichbar sind.

Container werden nach Tests, Health-Smoke-Test und Trivy-Scan nach GHCR veröffentlicht. Details zu
Update-Automation, unveränderlichen Tags, SBOM/Provenance und Grenzen stehen in
[der Security-Release-Policy](docs/SECURITY_RELEASE_POLICY.md). Veröffentlichung bedeutet keine
automatische Produktionsbereitstellung.

## Raspberry Pi Kiosk

Auf dem Pi genügt Chromium; die Anwendung selbst sollte auf dem vorhandenen Server laufen. Beispiel für einen 10-Zoll-Kiosk:

```bash
chromium --kiosk --noerrdialogs --disable-infobars http://SERVER-IP:8000
```

Die UI hat mindestens 58 px große Touch-Ziele, keine Hover-Abhängigkeit, feste Hauptaktionen, hohen Kontrast und einen auf Handybreite reduzierten QR-Claim.

## Integrationen

### ESP32-Waage

Die Waage veröffentlicht QoS 1 JSON auf `kitchen/scales/main/state`:

```json
{"grams": 238.4, "stable": true, "sequence": 1042}
```

`sequence` muss monoton steigen; alte oder doppelte Messungen werden ignoriert. Empfohlen sind 5–10 Messungen/s, aber nur stabile Werte werden gebucht. Für die spätere Hardware sind WLAN/MQTT, ein lokaler Tara-Taster und eine sichtbare Stabilitätsanzeige die robusteste Variante. UART kann später durch einen kleinen Gateway-Prozess auf dasselbe MQTT-Format abgebildet werden.

### Authentik

In Authentik eine OAuth2/OIDC-Anwendung mit Authorization Code Flow anlegen. Redirect URI: `https://KITCHEN/auth/callback`. Den per-Provider Issuer inklusive `/application/o/<slug>` als `AUTHENTIK_ISSUER` eintragen und `AUTH_MODE=authentik` setzen.

Für lokale Tests liegt ein eigener, auf Authentik 2026.2.6 fixierter Stack in
`compose.authentik.yaml`. Beide Stacks gemeinsam starten:

```bash
docker compose -f compose.yaml -f compose.authentik.yaml up -d --build
```

Die Testoberfläche ist unter `http://SERVER-IP:9000` erreichbar. Der lokale Test-Login steht gut
sichtbar als `AUTHENTIK_ADMIN_USERNAME` und `AUTHENTIK_ADMIN_PASSWORD` in der ignorierten `.env`.
Die bereits eingerichtete Anwendung heißt `Kitchen Ledger`, ihr Slug ist `kitchen-ledger` und die
Gruppe `Kitchen Ledger Admins` vergibt die Adminrechte innerhalb der App. Vor einer echten Nutzung
müssen Bootstrap-Zugangsdaten, Client-Secret und Session-Secret rotiert sowie HTTPS aktiviert werden.

### QR-Codes im lokalen Netz

`PUBLIC_BASE_URL` muss eine Adresse enthalten, die das Handy erreichen kann, beispielsweise
`http://192.168.0.121:8000`. `localhost` funktioniert nur auf dem Gerät, auf dem der Browser läuft,
und führt beim Scan mit dem Handy deshalb zu „Connection refused“. Bei einer anderen DHCP-Adresse
muss dieser Wert angepasst, dieselbe Callback-Adresse im Authentik-Provider aktualisiert und der
App-Container neu gestartet werden. Für den Dauerbetrieb empfiehlt sich deshalb eine DHCP-Reservierung
oder ein lokaler DNS-Name.

### Tandoor

`TANDOOR_URL` und einen lesenden API-Token als `TANDOOR_TOKEN` setzen. Die Beta liest `/api/recipe/` und `/api/recipe/{id}/`. Externe Fehler führen bewusst zurück zum Demo-Rezept, statt den Küchenbildschirm zu blockieren.

### OpenAI

`OPENAI_API_KEY` aktivert sowohl Rezeptstrukturierung als auch Bonerkennung. Das Modell liefert strukturierte Pydantic-Ausgaben. Anschließend prüft die Anwendung Gefäßreferenzen und Pflichtschritte deterministisch; bei Fehlern wird nie blind weitergekocht, sondern ein markierter Fallback-Plan gezeigt.
Die Vorgabe dieser Testinstallation ist `gpt-5.6-luna` mit `OPENAI_REASONING_EFFORT=medium`.

### SparkyFitness

`SPARKY_URL` verweist auf die Instanz. Ein globaler `SPARKY_API_KEY` ist möglich; besser wird pro Nutzer nach Anmeldung `PUT /api/users/{id}/sparky` verwendet. Nach einem QR-Claim legt die App über SparkyFitness' `/mcp` und das `manage_food`-Tool eine exakt gewogene Mahlzeit an. Exportfehler beeinflussen die lokale Kostenbuchung nicht und werden als Jobstatus gespeichert.

## Tests

```bash
pytest
```

Der normale Testlauf misst Branch-Coverage und schlägt unter 80 Prozent fehl. Abgedeckt sind
Massen-/Kosten-/Makroerhaltung, Transfers, Verdunstung, Entnahme, Barcode-Suche,
Bonbestätigung, externe Integrationen, Waagenereignisse und der vollständige einmalige QR-Claim.

Mutationstests laufen wegen der von `mutmut` benötigten `fork`-Unterstützung unter Windows im
Linux-Testcontainer:

```bash
docker build --target test -t kitchen-ledger-test .
docker run --rm -v kitchen-ledger-mutants:/app/mutants kitchen-ledger-test mutmut run
docker run --rm -v kitchen-ledger-mutants:/app/mutants kitchen-ledger-test mutmut results
```

Mutiert wird bewusst nur die Service-Schicht. Bereits inkrementell geprüfte Mutanten werden von
`mutmut` im benannten Docker-Volume zwischengespeichert.

Sicherheitsmeldungen bitte nicht als öffentliches Issue einstellen. Der private Meldeweg und der
Unterstützungsumfang stehen in [SECURITY.md](SECURITY.md). Betreiber sollten vor dem Einsatz zudem
die [manuellen GitHub-Schritte](docs/MANUAL_GITHUB_SETUP.md) und den
[Rollback-Ablauf](docs/ROLLBACK.md) lesen.

Die Architektur- und Ausbauplanung steht in [docs/implementation-plan.md](docs/implementation-plan.md).
