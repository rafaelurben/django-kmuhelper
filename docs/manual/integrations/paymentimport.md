---
permalink: /manual/integrations/paymentimport
---

# Zahlungsimport

Wenn Ihre Bank ihnen **detaillierte** Zahlungsdaten im XML-Format anbietet (camt.053d in Version `camt.053.001.04`
oder `camt.053.001.08` nach Swiss Payment Standards), können Sie diese im KMUHelper verarbeiten und entsprechende
Bestellungen als bezahlt markieren. Auf [Anfrage](<{{ site.kontakt_url }}>) füge ich gerne weitere Formate hinzu,
sofern diese die nötigen Kriterien erfüllen.

## Vorbereitung

1. Gehen Sie zu `/admin/kmuhelper/paymentimport/upload`
2. Wählen Sie Ihre Datei aus
3. Klicken Sie auf `Hochladen`
4. Sie sollten nun auf der Seite `Zahlungsimport - Verarbeitung` landen

## Verarbeitung

Beim Hochladen werden eindeutige Zahlungen, die exakt zu einer noch unbezahlten Bestellung passen und keine Duplikate
aufweisen, automatisch der Bestellung (und ggf. dem Kunden) zugeordnet und als bezahlt markiert. Der Zahlungsimport
selbst bleibt dabei unverarbeitet, bis Sie die Verarbeitung manuell abschliessen.

Auf der Verarbeitungsseite befinden sich alle Zahlungen, kategorisiert in folgende Kategorien. Ein Neuladen der Seite
ist jederzeit problemlos möglich.

### Kategorien

Kategorien, welche keine Zahlungen enthalten, werden nicht angezeigt.

#### Bereits verarbeitete Zahlungen

Zahlungen, die bereits automatisch beim Import oder manuell zugeordnet bzw. als ignoriert markiert wurden.

#### Unbekannte Zahlungen

Zahlungen, deren Referenznummer nicht dem Format einer KMUHelper-Bestellung entspricht und deshalb nicht verarbeitet
werden können. Diese können bei Bedarf als ignoriert markiert werden.

#### Zahlungen mit unbekannten Bestellungen

Zahlungen, deren Bestellnummer keinem Eintrag einer Bestellung entspricht.

#### Korrekte Zahlungen

Einer noch unbezahlten Bestellung zugeordnete Zahlungen, deren Betrag exakt übereinstimmt, die aber nicht automatisch
verarbeitet wurden (z. B. wegen möglichen doppelten Zahlungen oder dem Bestellstatus).

#### Zahlungen mit bereits als bezahlt markierten Bestellungen

Einer bereits bezahlten Bestellung zugeordnete Zahlungen, deren Betrag exakt übereinstimmt. Hierbei hat der Kunde
möglicherweise die alte Bestellnummer für eine identische Bestellung verwendet oder eine Rechnung doppelt bezahlt.

#### Unklare Zahlungen

Zahlungen, welche einer Bestellung zugeordnet werden konnten, deren Betrag jedoch nicht übereinstimmt. Hierbei ist
manuelle Überprüfung notwendig.

### Zusätzliche Infos & Notizen

Falls vorhanden, werden andere unbezahlte Bestellungen des gleichen Kunden sowie (fast) identische Zahlungen angezeigt
(welche entweder doppelt importiert oder doppelt bezahlt wurden).

Zu jedem Zahlungsimport können Notizen hinterlegt werden – sowohl direkt auf der Verarbeitungsseite als auch in der
Detailansicht des Zahlungsimports.

## Zurück

[Zurück zum Handbuch](../README.md#inhalt)
