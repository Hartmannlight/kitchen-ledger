# Umsetzungsplan

## Zielbild

Der Server ist die zentrale Wahrheit. Raspberry Pi, Laptop und Handys sind Browser-Clients. Die ESP32-Waage liefert Messwerte per MQTT; sie kennt keine Rezepte oder Benutzer. So bleibt die Hardware austauschbar und der Pi Zero 2W muss weder KI noch Datenbank betreiben.

```text
ESP32-Waage ─MQTT─┐
USB-Scanner ─HID──┤                         ┌─ Tandoor
Pi-Touch ─HTTPS───┼─ Kitchen Ledger API/DB ├─ OpenAI
Handy/QR ─HTTPS───┤                         ├─ Authentik
Laptop ─HTTPS─────┘                         └─ SparkyFitness MCP
```

## Bereits als Beta umgesetzt

1. FastAPI-Monolith mit portabler SQLAlchemy-Datenbank, SQLite für lokale Entwicklung und PostgreSQL in Docker.
2. Build-freie responsive Oberfläche für 10 Zoll, große Touchziele, persistente Waagenanzeige und USB-HID-Barcodes.
3. Vorrat mit Gramm, Einkaufskosten und Makros; Bonfoto plus verpflichtende menschliche Bestätigung.
4. Kochsession mit planbasierten Gefäßen, frei änderbaren Namen/Typen/Taren und Eventprotokoll.
5. Tatsächliche Zutatengewichte, proportionale Transfers und Massenbilanz pro Gefäß.
6. Endverwiegung: `netto = brutto - tara`; kcal und Kosten bleiben erhalten, Dichte pro 100 g wird neu berechnet.
7. Portionierung mit reservierter Masse, zufälligem gehashtem QR-Token, Ablaufzeit, atomarem Einmal-Claim und Kontobuchung.
8. Demo-Login sowie Authentik OIDC; SparkyFitness-Export nach erfolgreichem Claim.

## Rezept-KI: Prompt und Verifikation

Der Systemprompt verlangt einen Wiegeschritt pro Zutat, explizite Gefäßschlüssel und Transfers, verbietet erfundene Zutaten/Mengen und zwingt Unsicherheit in `warnings`. Das Ergebnis wird als `RecipePlan` strukturiert ausgegeben.

Deterministische Prüfungen danach:

- mindestens ein Gefäß und ein Schritt;
- jeder referenzierte Gefäßschlüssel existiert;
- jede Wiegezutat gehört zu genau einem Gefäß;
- unbekannte oder leere Pläne werden verworfen;
- bei API-, Schema- oder Inhaltsfehlern greift ein markierter Fallback statt eines stillen KI-Ergebnisses.

Vor einem produktiven Ausbau folgen zusätzlich Mengenabgleich gegen alle Tandoor-Zutaten, Allergenhinweise, Temperatur-/Zeit-Plausibilität und eine einmalige Freigabemaske je neuem Rezept. Die KI bleibt Planungshelfer, nie alleinige Sicherheitsinstanz.

## Usability-Regeln für 10 Zoll

- Primäraktionen liegen unten und bleiben sichtbar; keine Aktion hängt von Hover oder Rechtsklick ab.
- Bedienelemente sind mindestens 58 px hoch, wichtige Werte werden aus normalem Betrachtungsabstand lesbar dargestellt.
- Pro Bildschirm gibt es genau eine Hauptentscheidung: Gefäß tarieren, Zutat buchen, umfüllen, final wiegen oder Portion bestätigen.
- Gefäße kombinieren Icon, Typ, frei gewählten Namen und aktuelle Masse; die KI-Vorauswahl kann mit einem Tipp überschrieben werden.
- Scanner funktionieren ohne fokussiertes Textfeld. Unbekannte Barcodes werden sichtbar gemeldet und nicht automatisch geraten.
- Verbindliche Kosten entstehen erst auf dem persönlichen Handy; der Küchenbildschirm zeigt unmittelbar die erfolgreiche Personenzuordnung.

## Nächste Ausbaustufen

### Produktionshärtung

- Alembic-Migrationen statt automatischem Tabellenerstellen, verschlüsselte Nutzer-Integrationstokens und rollenbasierte Admin-Oberfläche.
- Reverse Proxy mit TLS, MQTT-Benutzer/Zertifikate, tägliche PostgreSQL-Backups und Monitoring.
- Abgelaufene/abgebrochene Portionsreservierungen automatisch in das jeweilige Gefäß zurückbuchen.
- Idempotency Keys für Waagenbuchungen und belastbare Offline-Warteschlange auf dem Pi.

### Kochkomfort

- Rezeptfreigabe-Editor, Timer, Temperaturfühler, parallele Schrittgruppen und akustisches Feedback.
- Expliziter Transferdialog für Teilmengen und mehrere gleichartige Quellgefäße.
- OpenFoodFacts-Nachschlagen für unbekannte Barcodes und Nährwertetikett-OCR.
- PWA-Cache für kurzzeitige Netzunterbrechungen.

### Buchhaltung und Fitness

- Zahlungsanbieter oder Admin-Kassenabschluss statt manueller Aufladung.
- Rückerstattung/Fehlbuchung als Gegenbuchung, Haushaltsbudgets und Kostenberichte.
- SparkyFitness-Adapter gegen jede unterstützte Serverversion als Contract-Test; Exportstatus und Wiederholen in der UI.

## Abnahmekriterien für Version 1.0

- Ein kompletter Kochablauf mit mindestens drei Gefäßen und zwei Transfers verliert weder Masse, kcal noch Cent außerhalb dokumentierter Rundung.
- Zwei gleichzeitige QR-Scans können dieselbe Portion nur einmal belasten.
- Neustarts von Pi, Browser, App oder MQTT unterbrechen keine bestätigten Buchungen.
- Ein ungeübter Nutzer kann ohne Erklärung Rezept, Tara, Zutaten, Endgewichte und Portion in einem Usability-Test abschließen.
- Alle Integrationen haben Zeitlimits, verständliche Fehler und lokale Fallbacks; keine externe Störung blockiert die Essensausgabe.
