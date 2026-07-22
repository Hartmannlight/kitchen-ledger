# Kitchen Ledger – User-Stories und Systemgrenzen

## Leitbild

Eine Installation entspricht genau einem physischen Lagerort, etwa `Büro` oder `Zuhause`. Der
Raspberry Pi ist ein registriertes Küchenterminal dieses Standorts, aber kein Benutzer. Menschen
melden sich ausschließlich auf ihrem Handy über Authentik an. Kurzlebige QR-Übergaben verbinden
eine am Terminal vorbereitete Aktion mit der authentifizierten Person.

## 1. Terminalstart

1. Debian startet Docker Compose und Chromium im Kioskmodus.
2. Das Terminal lädt Standort, Waage, Integrationen, Lager und einen offenen Kochvorgang.
3. Falls `KIOSK_TOKEN` gesetzt ist, wird es einmalig über `/terminal/activate?token=...` aktiviert.
4. Das Startmenü bietet Kochen, Einkauf einlagern, private Entnahme und Lagerverwaltung.
5. Auf dem Terminal gibt es absichtlich keinen Personenlogin und keine Kontoauswahl.

Akzeptanz: Ein neu gestartetes Terminal kann einen unterbrochenen Kochvorgang fortsetzen. Eine
Installation zeigt niemals Bestand eines anderen Standorts.

## 2. Rezept kochen

1. Der Kochende sucht Tandoor-Rezepte nach Text oder öffnet eine bekannte Rezeptnummer.
2. Der Server holt das vollständige Rezept und lässt es optional von OpenAI in ein validiertes
   `RecipePlan`-Schema übersetzen. Bei Fehlern entsteht ein deterministischer Basisplan.
3. Der Plan schlägt Gefäße und deren Zuordnung vor. Man darf hinzufügen, löschen, umbenennen und
   einen Typ mit Symbol wählen.
4. Jedes leere Gefäß wird einzeln gewogen und sein Tara gespeichert.
5. Jeder Schritt zeigt Anweisung, Zielgefäß und Waage. Die Gefäßvorauswahl kann geändert werden.
6. Zutaten werden im Lager gesucht, mit dem USB-Scanner als Tastatureingabe gescannt oder manuell
   angelegt. Das tatsächlich gemessene Gewicht ist verbindlich, nicht die Rezeptmenge.
7. Transfers zwischen Gefäßen erhalten Kosten und Nährwerte proportional.
8. Nach dem Kochen wird jedes volle Gefäß gewogen. Netto-Endgewicht = Brutto minus Tara. Kalorien
   bleiben erhalten; dadurch bildet kcal/100 g auch Wasserverlust korrekt ab.

KI-Validierung: JSON-Schema, eindeutige Gefäßschlüssel, nur bekannte Gefäßreferenzen, eigener
Wiegeschritt pro Zutat, keine erfundenen Nährwerte. Bei einem Verstoß wird der KI-Plan verworfen.
Tandoor-Mengen in `original_text`/`note` werden berücksichtigt, auch wenn `amount=0` ist.

## 3. Portion ausgeben

1. Das Terminal zeigt alle Gefäße mit Restgewicht, kcal und Preis pro 100 g.
2. Der Kochende gibt die entnommene Menge je Gefäß an; Gefäße können übersprungen werden.
3. Die Portion wird kurz reserviert und als einmaliger QR-Code angezeigt.
4. Eine Person scannt, authentifiziert sich am Handy und sieht Gramm, Preis und kcal.
5. Erst ihre Bestätigung belastet ihr lokales Geldkonto. Ein zweiter Scan kann nicht erneut buchen.
6. Ist Sparky verknüpft, werden anteilige Makros als Mahlzeit angelegt und protokolliert. Ein
   Exportfehler macht die Geldbuchung nicht rückgängig und bleibt als fehlgeschlagener Job sichtbar.

## 4. Einkauf einlagern

1. Das Terminal erstellt eine leere Bon-Übergabe für genau diesen Standort.
2. Die einkaufende Person scannt den QR-Code und meldet sich am Handy an.
3. Die Handykamera fotografiert den Bon. OpenAI extrahiert Produkt, Menge und Gesamtpreis je Zeile;
   ohne KI ist dieselbe Maske vollständig manuell nutzbar.
4. Die Person korrigiert jede Zeile vor der verbindlichen Buchung.
5. Die Bestätigung erhöht Lagerbestände zum gewichteten Durchschnittspreis und schreibt den
   bezahlten Gesamtbetrag positiv auf ihr Konto.
6. Der QR-Code ist danach verbraucht.

Eine Erstattung basiert auf der bestätigten Bon-Summe. Eine spätere Stornierung braucht einen
Admin-Korrekturbeleg und soll nie durch Löschen von Ledgerzeilen erfolgen.

## 5. Produktdaten vervollständigen

1. Ein Bon kann zunächst einen generischen Lagerartikel erzeugen.
2. Später wird dieser geöffnet und der Packungsbarcode gescannt.
3. Open Food Facts liefert Name, Marke, Bild und Nährwerte.
4. Gespeichert werden Barcode und Identität, aber keine Open-Food-Facts-Nährwerte.
5. Beim Kochen werden Nährwerte on demand geladen, fünf Minuten gecacht und mit dem Wiegeereignis
   als unveränderlicher Snapshot abgelegt. Historische Mahlzeiten ändern sich dadurch nicht.

## 6. Private Lagerentnahme

1. Am Terminal entsteht ein Warenkorb mit Lagerartikel und Grammmenge.
   Mit **Max** wird der vollständige aktuell verfügbare Bestand eines Artikels übernommen.
2. Der Preis wird aus dem aktuellen Durchschnittspreis anteilig berechnet.
3. Ein QR-Code übergibt den unveränderlichen Warenkorb ans Handy.
4. Nach Authentifizierung bestätigt die Person die Abbuchung.
5. Der Server prüft den Bestand erneut und ändert Bestand und Geldkonto gemeinsam. Bei inzwischen
   zu niedrigem Bestand wird nichts gebucht.

## 7. Konto und Integrationen

1. Die mobile Kontoseite zeigt lokalen Saldo und Buchungshistorie.
2. Die Person kann ihren persönlichen Sparky-API-Schlüssel eingeben oder ersetzen.
3. Vor dem Speichern wird er live validiert und danach verschlüsselt gespeichert. Er wird nie wieder
   an den Browser zurückgegeben.
4. Guthaben ist pro Standort getrennt. Zentrales Clearing wäre ein eigenes späteres Merkmal.

## Hardwarevertrag für die ESP32-Waage

Für die Beta gilt MQTT als Primärschnittstelle: Topic `kitchen/scales/main/state`, JSON beispielsweise
`{"grams": 423.7, "stable": true}`. Updates von 5–10 Hz reichen. `stable` soll erst nach mehreren
nahezu gleichen Messungen wahr sein. WLAN/MQTT vermeidet Browser-BLE-Berechtigungen und funktioniert
mit Pi, Laptop und Handy gleich. Der HTTP-Simulator bleibt für Entwicklung.

## Noch bewusst offen

- Migrationen mit Alembic vor dem ersten produktiven Upgrade
- Admin-Korrekturbelege, Rollen und Inventur
- konfigurierbare Zahlungsanbieter statt manueller Admin-Aufladung
- Offline-Warteschlange bei Ausfall von Tandoor/Open Food Facts/Sparky
- automatische Erkennung von Transfers nur über Gewichtsverlauf
- zentrale Auswertung über mehrere getrennte Standortdatenbanken
