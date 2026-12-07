# Changelog

Versionen nach [Semantic Versioning](https://semver.org/lang/de/): `MAJOR.MINOR.PATCH`.
Vor 1.0 kann auch eine MINOR-Version inkompatible Änderungen bringen; sie stehen hier
unter **Achtung beim Update**.

## [Unreleased]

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
