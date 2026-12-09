# Changelog

Versionen nach [Semantic Versioning](https://semver.org/lang/de/): `MAJOR.MINOR.PATCH`.
Vor 1.0 kann auch eine MINOR-Version inkompatible Änderungen bringen; sie stehen hier
unter **Achtung beim Update**.

## [Unreleased]

### Neu
- **Files als Dateimanager mit zwei Fenstern**, jedes mit Ordnerbaum: auf der Lighthouse links
  ihre eigenen Dateien, rechts der Ordner eines Helms (Auswahl oben, mit online/zuletzt
  gesehen); auf einem Helm zweimal seine Dateien. Mehrfachauswahl; Kopieren und Verschieben
  ins andere Fenster (ein vergebener Name bekommt „ (2)“, nichts wird überschrieben);
  Herunterladen von Dateien, Ordnern und Auswahl als ZIP; Hochladen mehrerer Dateien, auch
  per Drag & Drop. Löschen verschiebt nach `docs-deleted/<Datum>/` statt endgültig; der
  Ordner eines Helms selbst lässt sich nicht löschen.
- Helm-Settings: **Verbindung zu jeder Lighthouse** – letzter Erfolg, letzter Fehler in Worten
  (nicht erreichbar, TLS, HTTP 401/403/404/413 …) und die Version der Lighthouse; „Check now“
  fragt sofort nach. Aktualisiert sich alle 30 s.
- Lighthouse: Die **Overview lädt sich jede Minute selbst neu**, solange der Tab sichtbar ist.
- **Login-Bremse**: Nach fünf falschen Admin-Passwörtern von einer Adresse wird diese
  für eine wachsende Zeit gesperrt (30 s bis 15 min).
- **Zugangslink** (`HELM_ACCESS_TOKEN` / `access_token`, optional): Ohne das Cookie, das
  einmaliges Öffnen von `/?access=<token>` setzt, antwortet die Oberfläche mit 404. Die
  Sync-API der Helms ist ausgenommen.
- README: Lighthouse hinter einem Reverse Proxy (Caddy, Nginx Proxy Manager mit
  Advanced-Feld oder Access List).
- Ein Backup, das ein Helm schickt, wird abgelehnt, wenn sein Manifest größer als 1 MB ist
  (schützt den Arbeitsspeicher der Lighthouse).
- Lighthouse: Seite **Overview** (Startseite) über alle Helms – Summen, eine Kachel je Helm
  mit online/zuletzt gesehen, Version und Zählern, fällige und zuletzt geänderte Einträge.
- Lighthouse: Die Issue-Liste zeigt in jeder Zeile den Helm, von dem das Issue stammt.
- Settings zeigen neben der Version, mit welchen Versionen der Gegenseite sie
  zusammenarbeitet (mindestens / empfohlen). Ein Helm meldet seine Version an die Lighthouse.
- **Verträge zur Auftragsverarbeitung** (Menü Contracts): ein- oder zweisprachig, Texte ab
  Werk in Deutsch, Englisch und Italienisch, eigene Texte und Blöcke je Sprache, die Updates
  nicht überschreiben; AI-hint-Button für Übersetzungen. Dienste und Unterauftragsverarbeiter
  (u. a. externe InfluxDB für OPC2Influx, IXON, Hosting der Lighthouse, SMTP) je Vertrag
  wählbar und ergänzbar. Unterschrift des Betreibers im Helm, Gegenzeichnung auf der
  Lighthouse (ohne Lighthouse im Helm), Hash und Siegel, zweispaltiges PDF, neue Versionen.
- **Unterschriebene Reports mit Hash**: Beim Unterschreiben wird ein sha256 über Inhalt,
  Felder, Bilder, Anhänge und Unterschrift gebildet und ins report.pdf gedruckt. Helm und
  Lighthouse zeigen, ob ein Report seither unverändert ist.
- **Backup und Wiederherstellung** (Settings › Backup & restore): Sicherung aller Daten als
  ZIP auf dem Server (täglich, die letzten N bleiben), als Download und vom Helm an die
  Lighthouse, die je Helm die letzten N aufbewahrt. Wiederherstellen aus der Liste oder einer
  hochgeladenen Datei; vorher wird der aktuelle Stand gesichert. Optional mit der
  Konfiguration von OPC2Influx (Standard: derselbe Host, Port 8000).
- **Dateien je Helm auf der Lighthouse**: Ordner `Helms/<Name>` unter Files, in beide
  Richtungen abgeglichen; Senden und Übernehmen sind im Helm getrennt einschaltbar. Vom
  Abgleich gelöschte Dateien landen in `docs-deleted`.
- Settings › Parties: Anbieter und Betreiber. Die Lighthouse kann jedem Helm Betreiberdaten,
  E-Mail-Einstellungen und Vertragstexte vorgeben.

### Behoben
- Empfohlene Version für Helm und Lighthouse war 0.2.0, eine Version, die es nicht gibt;
  jeder Helm zeigte „update recommended“. Jetzt 0.1.1.
- Ein Helm schickt einer neu eingetragenen Lighthouse (oder nach neuem Token) seinen ganzen
  Bestand: alle Issues und Reports, die archivierten ins Archiv der Lighthouse. Bisher kamen
  nur Issues an, die nach dem Verbinden gespeichert wurden.

### Achtung beim Update
- Die archivierte Historie geht nur an eine Lighthouse ab dieser Version; eine ältere
  bekommt sie, sobald sie aktualisiert ist. Alles andere funktioniert auch gemischt.

## [0.1.0] – 2026-12-07

Erste Version mit Versionsnummer. Enthält den bisherigen Stand von Helm und Lighthouse:
Dashboard, Issues, Dokumente, E-Mail-Benachrichtigungen, Sync zwischen Helm und Lighthouse.

### Neu
- PlanQ-Anlagendoku (optional) als Menüpunkt, Upload unter Settings.
- Dialoge und Darstellung wie in OPC2Influx, Layout für Handy und Tablet.
- `HELM_TILE_REDIRECTS_ANY_HOST`: Kachelbilder dürfen Weiterleitungen auf andere Hosts folgen.
- Docker-Images mit Versions-Tags (`0.1.0`, `0.1`) auf `ghcr.io/qwertz098/helm_lighthouse`.
- Die Compose-Dateien laden das Image von GHCR statt es lokal zu bauen; `HELM_IMAGE` legt eine Version fest.

### Behoben
- Datenverlust und Lücken beim Sync, verlustfreie Rundreise im Issue-Editor.
- Kachel-Icons und -Vorschauen laden zuverlässig und werden nicht abgeschnitten.

### Sicherheit
- Upload-Limits, Schutz gegen Cross-Site-Requests, Basic Auth über `RequestGuard`.
- Der Container läuft als Benutzer `app` (uid 1000) statt als root.

### Leistung
- Starlette statt FastAPI und pydantic (60 → 42 MB RAM), Streaming und Kompression.

### Achtung beim Update
- Helm und Lighthouse gemeinsam aktualisieren (geändertes Sync-Protokoll).
- Bei Versionen vor November 2026: Berichtsvorlagen vorher ins Volume kopieren (siehe README).
- Mit `user: "1000:1000"` in Compose: ein Volume einer älteren Version einmal als root
  übergeben (`docker compose run --rm --user root helm true`).

[Unreleased]: https://github.com/qwertz098/helm_lighthouse/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/qwertz098/helm_lighthouse/releases/tag/v0.1.0
