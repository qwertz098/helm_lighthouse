# Helm

Intranet-Dashboard für Industrie- und OT-Umgebungen. Kombiniert einen Issue-Tracker, einen Dokumentenspeicher und ein Gerätedashboard in einer selbst gehosteten Web-App.

## Features

| Bereich | Funktionen |
|---|---|
| **Dashboard** | Geräte-Kacheln mit Link-Vorschau (OG-Image), MJPEG-Kamera-Streams, MP4-Video-Tiles, eingebettete Charts (z. B. OPC2InfluxDB) mit Ansichts-Umschalter, VNC- (noVNC) und RDP-Zugang (Guacamole) im Vollbild-Overlay, Gruppierung, Zugangsdaten |
| **Issues** | WYSIWYG-Editor (Tiptap), Statusverwaltung, Prioritäten, Tags, Fälligkeitsdatum, Anhänge, Archiv |
| **Dokumente** | Datei-Browser, Upload, ZIP-Extraktion, Vorschau (PDF, Bilder, Markdown) |
| **PlanQ** | Optional: die Anlagendoku aus PlanQ (HTML oder ZIP mit Artikelunterlagen) als eigener Menüpunkt, eingebettet |
| **Verträge** | Vertrag zur Auftragsverarbeitung (Art. 28 DSGVO) ein- oder zweisprachig (DE/EN/IT ab Werk), Dienste und Unterauftragsverarbeiter je Vertrag wählbar, Unterschrift des Betreibers im Helm, Gegenzeichnung auf der Lighthouse (ohne Lighthouse im Helm), Hash und Siegel, zweispaltiges PDF, neue Versionen bei geändertem Umfang |
| **E-Mail** | Fälligkeitsalarme, tägliche/wöchentliche/monatliche/jährliche Digest-Mails |
| **Settings** | Grafische Konfiguration, SMTP-Test, manueller Index-Sync, Issue-De-Archivierung |

## Schnellstart (lokal)

```bat
start_helm.bat          :: Helm (Port 8081)
start_lighthouse.bat    :: Lighthouse
```

Öffnet automatisch `http://localhost:8081`.

**Voraussetzungen:** Python 3.12+

## Docker

```bash
docker compose up -d
```

Startet Helm auf Port `8001` und Lighthouse auf Port `8002` (im Container jeweils `8080`). Config und Daten liegen in den Volumes `helm-data` bzw. `lighthouse-data` (Pfad `/data` im Container).

Das Image kommt von GitHub: `ghcr.io/qwertz098/helm_lighthouse` (öffentlich, für amd64
und arm64). Es wird bei jedem Push auf `main` gebaut; `latest` ist der Stand von `main`,
`0.1.0` eine feste Version (siehe [Versionen](#versionen)). Aktualisieren: `docker compose pull && docker compose up -d`.
Eine bestimmte Version: `HELM_IMAGE=ghcr.io/qwertz098/helm_lighthouse:0.1.0 docker compose up -d`.
Selbst gebaut statt geladen: `docker build -t helm-lighthouse .` und `HELM_IMAGE=helm-lighthouse`.

Die App läuft im Container als Benutzer `app` (uid 1000), nicht als root. Beim Start
übergibt `docker-entrypoint.sh` die Datenordner (`/data` und den Ordner von
`APP_CONFIG`) an diesen Benutzer, falls dort noch etwas root gehört – Volumes älterer
Versionen laufen also ohne Handgriff weiter. Danach gibt der Container root ab.
Eingebundene Host-Ordner werden dabei ebenfalls auf uid 1000 umgestellt. Für
Fehlersuche mit root-Rechten: `docker exec -u root …`.

Die Compose-Dateien setzen `user: "1000:1000"`: der Container ist dann nie root, und
die Übergabe entfällt. Ein Volume einer Version vor Dezember 2026 gehört aber noch
root – dafür den Container einmal ohne diese Zeile starten (oder einmal
`docker compose run --rm --user root helm true`), danach mit ihr.

SMTP-Passwort über Umgebungsvariable übergeben:

```bash
SMTP_PASSWORD=geheim docker compose up -d
```

## Konfiguration

`config.yaml` (wird beim ersten Start automatisch angelegt):

```yaml
issues_dir: ./data/issues
docs_dir:   ./data/docs
db_path:    ./data/helm.db
host:       0.0.0.0
port:       8081

smtp:
  enabled:      false
  host:         mail.example.com
  port:         587
  tls:          true
  username:     user@example.com
  password:     ""          # oder SMTP_PASSWORD env var
  from_address: user@example.com
  to_addresses:
    - empfaenger@example.com

notifications:
  base_url:     http://192.168.1.20:8081   # Adresse des Helms im Anlagennetz, für Links in E-Mails
  trigger_hour: 7           # Uhrzeit für Alarme und Digests
  due_tomorrow: true
  digest_daily: false
  digest_weekly: false
  digest_monthly: false
  digest_yearly: false
```

Pfad zur Config-Datei über Umgebungsvariable `APP_CONFIG` änderbar (Standard: `./config.yaml`).

`HELM_TILE_REDIRECTS_ANY_HOST=1` erlaubt beim Abruf von Kachelbildern (Icon, Vorschau,
Hintergrund) Weiterleitungen auf einen anderen Host. Standard: aus – Weiterleitungen
werden nur auf demselben Host verfolgt (z. B. http → https oder `/` → `/index.html`),
damit ein Gerät Helm nicht an beliebige Adressen im Anlagennetz schicken kann.

## Lighthouse hinter einem Reverse Proxy (Caddy, Nginx Proxy Manager)

Nur die Lighthouse muss von außen erreichbar sein. Jeder Helm baut seine Verbindungen
selbst auf (ausgehend, per HTTPS zur Lighthouse); die Lighthouse verbindet sich nie zu
einem Helm. Am Helm muss also kein Port geöffnet werden.

Die Lighthouse hat zwei getrennte Zugänge:

| Pfad | Wer | Schutz |
|---|---|---|
| `/api/sync/*` | die Helms | Token je Helm (`Authorization: Bearer …`). Ändernde Anfragen ohne bekanntes Token werden abgewiesen, bevor Daten angenommen werden. Das Admin-Login gilt hier nicht. |
| alles andere | Menschen im Browser | Admin-Login (`HELM_ADMIN_USER` / `HELM_ADMIN_PASSWORD`, HTTP Basic). Ohne diese beiden Werte ist die Oberfläche offen. |

Daraus folgt für jeden Proxy:

1. **Nur der Proxy ist erreichbar.** Den Port der Lighthouse nicht veröffentlichen
   (`ports:` entfernen oder an `127.0.0.1:8002:8080` binden) und den Proxy im selben
   Docker-Netz auf `lighthouse:8080` zeigen lassen.
2. **TLS am Proxy**, im Helm die Lighthouse als `https://…` eintragen. Ohne TLS gehen
   Token und Admin-Passwort im Klartext über die Leitung.
3. **Admin-Login setzen**, mit einem eigenen, langen Passwort (das Beispiel aus der
   `docker-compose.yml` ersetzen).
4. **Kein Login des Proxys vor `/api/sync/*`.** Die Helms schicken nur ihr Token; ein
   Login am Proxy (Basic-Auth, Authelia, …) sperrt sie aus. Ein Basic-Login des Proxys
   verträgt sich auch mit dem Admin-Login der App nicht: beide benutzen denselben Header.
5. **Oberfläche zusätzlich einschränken** (empfohlen): alles außer `/api/sync/*` nur aus
   dem eigenen Netz oder VPN zulassen. Muss sie von überall erreichbar sein, den
   [Zugangslink](#zugangslink-und-login-bremse) setzen.
6. **Große Uploads durchlassen.** Backups der Helms kommen über `/api/sync/backup` und
   dürfen bis `max_backup_mb` groß sein (Standard 10 000 MB), andere Uploads bis
   `max_upload_mb` (Standard 200 MB).
7. **Host-Header unverändert weitergeben** (Standard bei Caddy und NPM). Scheitert das
   Speichern in der Oberfläche mit 403 „cross-site request“, die öffentliche Adresse
   unter `trusted_origins` in der `config.yaml` eintragen.

Ein verlorenes Token sperrt oder ersetzt man unter Settings › Lighthouse („Revoke“,
„Regenerate“).

### Zugangslink und Login-Bremse

**Login-Bremse** (immer aktiv, sobald ein Admin-Login gesetzt ist): Fünf falsche
Passwörter von einer Adresse kosten nichts. Jedes weitere sperrt diese Adresse für eine
Zeit, die sich verdoppelt (30 s bis 15 min); in dieser Zeit wird auch das richtige
Passwort mit 429 abgewiesen. Ein richtiges Login oder eine Stunde Ruhe setzt den Zähler
zurück, ein Neustart ebenfalls. Hinter einem Proxy im Docker-Netz zählt die Adresse, die
der Proxy in `X-Forwarded-For` einträgt.

**Zugangslink** (`HELM_ACCESS_TOKEN` oder `access_token` in der `config.yaml`, leer = aus):
Ist er gesetzt, antwortet die Oberfläche jedem ohne Zugangs-Cookie mit 404 – auch die
Login-Abfrage erscheint nicht, ein Scanner sieht also nicht, dass hier eine Lighthouse
läuft. Das Cookie bekommt ein Browser, indem er einmal eine beliebige Seite mit dem Token
öffnet:

```
https://lighthouse.example.com/?access=<token>
```

Die App setzt das Cookie (90 Tage, `HttpOnly`, bei HTTPS `Secure`) und leitet auf die
Adresse ohne Token um; danach kommt wie gewohnt das Admin-Login. Der Link ersetzt das
Login nicht, er steht davor. `/api/sync/*` ist ausgenommen – die Helms brauchen ihn nicht.
Falsche Token zählen für die Login-Bremse. Ein langes Zufallstoken wählen, z. B.
`openssl rand -hex 24`; ein neues Token macht alle ausgegebenen Cookies ungültig.

### Caddy

```
lighthouse.example.com {
    @ui_von_aussen {
        not path /api/sync/*
        not remote_ip 192.168.0.0/16 10.8.0.0/24
    }
    respond @ui_von_aussen 403
    reverse_proxy lighthouse:8080
}
```

Caddy holt das Zertifikat selbst und begrenzt die Größe von Uploads nicht. Ohne
Einschränkung der Oberfläche genügt die Zeile `reverse_proxy`.

### Nginx Proxy Manager

**Proxy Host anlegen** (Hosts › Proxy Hosts › Add Proxy Host):

- *Details*: Domain Names `lighthouse.example.com`, Scheme `http`, Forward Hostname
  `lighthouse` (Name des Containers; NPM und Lighthouse im selben Docker-Netz, sonst
  die IP des Hosts und der veröffentlichte Port), Forward Port `8080`,
  „Block Common Exploits“ an. Websockets werden nicht gebraucht.
- *Access List*: **Publicly Accessible** lassen und die Einschränkung im Advanced-Feld
  setzen (unten), oder eine Access List wählen (siehe
  [Oberfläche per Access List freigeben](#oberfläche-per-access-list-freigeben)).
- *SSL*: „Request a new SSL Certificate“, „Force SSL“, „HTTP/2 Support“ und
  „HSTS Enabled“ an.
- *Advanced* (Custom Nginx Configuration):

```nginx
# Oberfläche nur aus dem eigenen Netz / VPN (Bereiche anpassen; weglassen = von überall)
allow 192.168.0.0/16;
allow 10.8.0.0/24;
deny all;

# Die Helms: von überall, geschützt durch ihr Token; große Backups, direkt durchgereicht
location /api/sync/ {
    allow all;
    client_max_body_size 10000m;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    include conf.d/include/proxy.conf;
}
```

`allow`/`deny` oben gelten für den ganzen Host, der Block `location /api/sync/` hebt
sie für die Helms auf. `include conf.d/include/proxy.conf` leitet wie der Proxy Host
selbst an `lighthouse:8080` weiter. `client_max_body_size` passend zu `max_backup_mb`
wählen; ohne diese Zeile nimmt NPM nur Uploads bis zu seiner eigenen Grenze an, große
Backups scheitern dann mit 413.

Steht NPM selbst hinter einem weiteren Proxy oder einer Cloud-Firewall, sieht es als
Absender nur dessen Adresse. Dann die Einschränkung dort vornehmen oder weglassen.

#### Oberfläche per Access List freigeben

Statt `allow`/`deny` im Advanced-Feld lässt sich die Oberfläche über eine Access List
von NPM freigeben (Access Lists › Add Access List, dann im Proxy Host auswählen). Die
Zeilen `allow … deny all;` oben entfallen dann; der Block `location /api/sync/` bleibt
und bekommt eine Zeile mehr, damit die Helms an der Access List vorbeikommen:

```nginx
location /api/sync/ {
    auth_basic off;
    allow all;
    client_max_body_size 10000m;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    include conf.d/include/proxy.conf;
}
```

Was die Access List leistet, hängt davon ab, welchen Teil man ausfüllt:

- **Access (IP-Adressen)**: `allow` für die eigenen Netze, danach `deny all`. Das genügt
  als Schutz der Oberfläche: Von außen ist sie nicht erreichbar, es gibt nichts zu
  erraten. Voraussetzung sind eine feste Adresse oder ein VPN und dass NPM die echte
  Absenderadresse sieht.
- **Authorization (Benutzer und Passwort)**: dieselbe Art Schutz wie das Admin-Login der
  App, eine Stufe davor. NPM bremst falsche Passwörter nicht und sperrt nichts; sicher ist
  das nur mit einem langen Zufallspasswort. NPM und die App benutzen denselben Header, der
  Browser schickt nur ein Paar Zugangsdaten: Entweder haben beide denselben Benutzer und
  dasselbe Passwort, oder das Admin-Login der App bleibt leer. Zwei verschiedene
  Passwörter hintereinander gehen nicht.
- „Satisfy Any“ lässt durch, wer eine der beiden Bedingungen erfüllt (im eigenen Netz
  ohne Passwort, von außen mit Passwort).

Muss die Oberfläche von überall erreichbar sein, ist der
[Zugangslink](#zugangslink-und-login-bremse) der App mit dem Admin-Login der passendere
Schutz als ein Passwort in der Access List: Er bremst Rateversuche und verbirgt die
Lighthouse.

**Prüfen** (von außerhalb des eigenen Netzes):

```bash
curl -i https://lighthouse.example.com/api/sync/version   # 401 (kein Token): die Helms kommen durch
curl -i https://lighthouse.example.com/                   # 403: Oberfläche gesperrt (mit Zugangslink: 404)
```

Aus dem eigenen Netz fragt der Browser beim Öffnen nach dem Admin-Login. Ob ein Helm
durchkommt, zeigt „Last seen“ in der Instanzenliste der Lighthouse (Settings ›
Lighthouse); im Fehlerfall steht der HTTP-Status im Log des Helms.

## Verträge zur Auftragsverarbeitung

Menü **Contracts**. Ein Vertrag ist ein Issue vom Typ `contract` und wird wie alle Issues
synchronisiert.

- **Parteien**: Anbieter (Auftragsverarbeiter) und Betreiber (Verantwortlicher) unter
  Settings › Parties. Ein Helm kann sie, die E-Mail-Einstellungen und die Vertragstexte von
  der Lighthouse übernehmen (Settings › Lighthouse › Helm › Settings).
- **Texte**: ab Werk in `app/contract/avv_<sprache>.yaml` (DE, EN, IT; gleiche Block-IDs).
  Eigene Änderungen und Blöcke stehen in `contract_texts.yaml` neben `dashboard.yaml` und
  bleiben bei Updates erhalten; neue Blöcke ab Werk kommen dazu, ein überarbeiteter Werkstext
  wird markiert. Weitere Sprachen: eine Datei `avv_<code>.yaml` mit denselben IDs, der
  Button **AI hint** kopiert eine Anleitung samt Texten für ein LLM.
- **Zweisprachig (optional)**: führende Sprache links und maßgeblich, gleiche Abschnitte und
  Absätze beginnen nebeneinander auf gleicher Höhe.
- **Unterschrift**: Der Betreiber unterschreibt im Helm; der Inhalt wird gehasht (sha256) und
  mit der Unterschrift versiegelt. Der Anbieter zeichnet auf der Lighthouse gegen – ein Helm
  ohne Lighthouse zeigt die Gegenzeichnung selbst. Ein Helm übernimmt von der Lighthouse nur
  die Gegenzeichnung desselben Inhalts.
- **Umfang ändern**: „New version“ legt einen Entwurf mit Version+1 an, der auf den alten verweist.

Die Vertragstexte sind eine Vorlage und vor der Verwendung rechtlich zu prüfen.

## Backup und Wiederherstellung

Settings › **Backup & restore**. Ein Backup ist ein ZIP mit Einstellungen, Datenbank (auf
der Lighthouse auch die Tokens der Helms), allen Issues/Reports/Verträgen inkl. Archiv, der
PlanQ-Doku und optional Files. Abgelegt in `backup_dir` (Standard: `backups` neben der
Datenbank).

- **Täglich** zur eingestellten Stunde; die letzten *keep* automatischen bleiben.
- **Download**: „Back up and download“ oder jede Zeile der Liste.
- **An die Lighthouse** (Helm): automatisch oder per Knopf; die Lighthouse behält je Helm
  die letzten *keep* und bietet sie zum Download an.
- **Wiederherstellen** aus der Liste oder nach Upload einer Datei (z. B. von der
  Lighthouse auf einen neuen Helm). Vorher wird der aktuelle Stand gesichert
  („before restore“). Die Datenpfade der Installation bleiben, Helm-Backups lassen sich nur
  auf einem Helm einspielen. Grenze für Uploads: `max_backup_mb` (Standard 10000).
- **OPC2Influx** (optional): Die Konfiguration von OPC2Influx (`GET /config/backup`) kommt
  mit ins Backup und wird beim Wiederherstellen zurückgegeben (`POST /config/restore`).
  Standard ist derselbe Host, Port 8000; in Docker braucht der Helm dafür
  `extra_hosts: ["host.docker.internal:host-gateway"]` (in `docker-compose.yml` enthalten).
  Die Messdaten in der InfluxDB sind nicht Teil des Backups.

## Dateien je Helm auf der Lighthouse

Settings › Lighthouse › Files: **Send** legt die Files des Helms im Ordner
`Helms/<Name>` der Lighthouse ab, **Receive** übernimmt, was dort hineinkopiert wird.
Abgeglichen wird in jeder Sync-Runde, mit Änderungen und Löschungen; ist nur eine Richtung
an, bleibt die andere Seite eine Kopie. Von der Synchronisation gelöschte Dateien landen in
`docs-deleted/<Datum>` neben den Daten. Ein Helm mit Nur-Lese-Token empfängt nichts.

**Files** ist ein Dateimanager mit zwei Fenstern, jedes mit Ordnerbaum. Auf der Lighthouse
zeigt das linke Fenster ihre eigenen Dateien (ohne `Helms`), das rechte den Ordner eines
Helms, oben auszuwählen. Was man nach rechts kopiert, erreicht den Helm beim nächsten Sync
(wenn er *Receive* an hat); was er schickt, lässt sich nach links kopieren. Auf einem Helm
zeigen beide Fenster seine Dateien, zum Kopieren und Verschieben zwischen Ordnern.

- Dateien und Ordner anhaken, dann **Copy →** / **Move →** ins andere Fenster, **⬇ ZIP** zum
  Herunterladen oder **Delete**. Ein Name, den es am Ziel schon gibt, bekommt „ (2)“.
- **Delete** verschiebt nach `docs-deleted/<Datum>/` neben den Daten; von dort lässt sich
  von Hand zurückholen. Der Ordner eines Helms selbst lässt sich nicht löschen.
- Hochladen mehrerer Dateien auf einmal, auch durch Hineinziehen ins Fenster.

## Datenformat Issues

Issues werden als ZIP-Dateien gespeichert:

```
data/issues/
├── issue-<uuid>.zip
│   ├── issue.md          ← YAML-Frontmatter + Markdown-Body
│   ├── images/           ← Eingebettete Bilder
│   └── attachments/      ← Dateianhänge
└── archive/              ← Archivierte Issues
```

Die ZIP-Dateien sind plain-text-lesbar und können direkt bearbeitet werden. Über **Settings → Maintenance → Sync** wird der SQLite-Index neu aufgebaut.

## Dashboard-Kacheln

| Typ | URL | Anzeige |
|---|---|---|
| `link` | Web-UI eines Geräts | Vorschaubild, öffnet in neuem Tab |
| `camera` | MJPEG-/Snapshot-URL | Live-Bild, Klick vergrößert |
| `video` | MP4-URL | Stummes Loop-Video, Klick vergrößert |
| `chart` | Embed-URL (iframe) | Eingebettet; optional mehrere Ansichten als `Label\|URL` pro Zeile (Umschalter auf der Kachel, Vollbild zeigt die gewählte Ansicht) |
| `vnc` | noVNC-Client-URL, z. B. `http://host:6080/vnc.html?autoconnect=1` | Button „Verbinden“ öffnet Vollbild-Overlay |
| `rdp` | Guacamole-Client-URL | Button „Verbinden“ öffnet Vollbild-Overlay |

Die Vorschau einer `link`-Kachel holt der Helm-Server selbst und speichert sie lokal (24 h): das `og:image`/`twitter:image` der Seite oder ein großes Icon (ab 120 px). Logos werden vollständig eingepasst, nur Screenshot-artige Bilder füllen die Kachel. Das Icon im Kachelkopf ist das, das die Seite ankündigt (auch SVG), sonst `/favicon.ico`. Selbstsignierte Zertifikate werden dafür akzeptiert. Liefert das Gerät nichts davon, zeigt die Kachel das Symbol ihres **Bereichs** (Network, Services, Controllers, Clients, Field devices, Meters). Den Bereich erkennt Helm am Gruppennamen; welche Gruppennamen zu welchem Bereich gehören, steht unter **Settings → Device areas**, und im Kachel-Detail lässt er sich fest setzen; ein eigenes Bild lässt sich im Kachel-Detail per URL oder mit „Bild hochladen…“ vom Rechner bzw. mit „Aus Zwischenablage“ setzen (wird auf 800 px verkleinert und neben `dashboard.yaml` in `tile_uploads/` gespeichert).

Kacheln lassen sich am Griff ⠿ per Drag & Drop umsortieren, auch in eine andere Gruppe. Ganze Gruppen verschiebt man an ihrer Überschrift. Die Reihenfolge wird in `dashboard.yaml` gespeichert (Reihenfolge der `entries`).

Overlays schließen über „✕ Schließen“ oder `Esc` (Bild/Video auch per Klick daneben). Eingebettete Seiten vom selben Host wie Helm laufen in einer strikten Sandbox ohne Zugriff auf Helm. Das Ziel muss das Einbetten erlauben (kein `X-Frame-Options: DENY` bzw. passende `frame-ancestors`).

## PlanQ-Anlagendoku (optional)

PlanQ schreibt unter *Ausgabe › Anlagendoku* das ganze Projekt als eine HTML-Datei, mit
den Artikelunterlagen als ZIP (die Seite als Startseite, daneben Datenblätter und
Anleitungen in Ordnern). Unter **Settings → PlanQ plant documentation** lädt man diese
Datei hoch; danach erscheint im Menü **PlanQ** und zeigt sie eingebettet. Ohne
hochgeladene Anlagendoku gibt es den Menüpunkt nicht.

- Es gibt immer genau eine; ein neuer Upload ersetzt sie erst, wenn er vollständig
  entpackt ist. Sie liegt in `plantdoc_dir` (Standard: `plantdoc/` neben `dashboard.yaml`).
- Größe: wie alle Uploads begrenzt durch `max_upload_mb` (ein ZIP darf entpackt das
  Vierfache haben). Für Anlagendokus mit vielen Unterlagen ggf. erhöhen.
- Sicherheit: Die Anlagendoku ist PlanQs eigene App und führt Skripte aus. Helm liefert
  sie deshalb mit `Content-Security-Policy: sandbox` aus: Sie läuft mit eigenem Ursprung,
  kann Helms Seiten nicht lesen und keine Anfragen in Helms Namen stellen – auch wenn
  man sie über „Open in new tab“ direkt öffnet. Einstellungen der Ansicht (z. B.
  ausgeblendete 3D-Ebenen) merkt sie sich dadurch nicht über das Neuladen hinaus.

## Aussehen

Unter **Settings → Appearance** lassen sich Look (Studio, Monochrome, Contrast) und Farbschema (System, Light, Medium, Dark, Solarized light/dark) wählen, wie in OPC2Influx. Die Wahl gilt pro Browser, so kann z. B. die Leitwarte dunkel und das Büro hell arbeiten.

Chart-Kacheln mit einem OPC2Influx-Embed (`…/chart/embed/<id>`) übernehmen Look und Farbschema automatisch. In der Kachel-URL wird nur noch `shaded` angegeben, falls die Fläche unter den Kurven gefüllt sein soll, z. B. `http://opc2influx:8000/chart/embed/<id>/shaded`. Andere Angaben zu Schema oder Look in der URL ersetzt Helm.

## Update (Docker)

Issues, Dokumente, Datenbank, `dashboard.yaml`, `config.yaml` und hochgeladene Kachelbilder liegen im Volume `/data` und überstehen ein Update. Das Datenformat ist seit der ersten Version kompatibel.

### Update von einer Version vor November 2026

Ältere Versionen haben zwei Dateien **im Container** statt im Volume abgelegt (`/app/data`). Beim Update wird der Container neu angelegt, und diese Dateien wären weg:

| Datei | Folge ohne Vorbereitung |
|---|---|
| `report_templates.yaml` (Berichtsvorlagen) | **Vorlagen gehen verloren** |
| `.lighthouse_state.json` (Sync-Merker) | kein Datenverlust; der erste Sync zieht einmal alle Issues neu, ohne Duplikate |

Neue Versionen speichern beides im Volume. Die Berichtsvorlagen deshalb **vor** dem Update ins Volume kopieren, solange der alte Container noch läuft:

```bash
docker compose exec helm sh -c 'test -f /app/data/report_templates.yaml && cp /app/data/report_templates.yaml /data/'
docker compose exec lighthouse sh -c 'test -f /app/data/report_templates.yaml && cp /app/data/report_templates.yaml /data/'
```

Ohne Shell-Zugang zum Container (z. B. auf dem IXON SecureEdge Pro) die Vorlagen nach dem Update unter **Settings → Report Templates** neu anlegen.

Empfohlen vor jedem Update: das Volume sichern. Den Namen zeigt `docker volume ls`, meist mit Projektpräfix:

```bash
docker run --rm -v helm_lighthouse_helm-data:/data -v "$PWD":/backup alpine tar czf /backup/helm-data.tgz -C /data .
```

Danach aktualisieren: `docker compose pull && docker compose up -d`.

### Helm und Lighthouse gemeinsam aktualisieren

Das Sync-Protokoll wurde geändert (die offenen Endpunkte `/api/sync/register` und `/api/sync/list` sind entfernt, der Helm baut die ZIP-URL selbst). **Helm- und Lighthouse-Instanzen müssen gemeinsam aktualisiert werden**, sonst schlägt der Sync fehl. Daten gehen dabei nicht verloren.

## Versionen

Versionsnummern nach Semantic Versioning (`MAJOR.MINOR.PATCH`), Änderungen stehen im
[CHANGELOG.md](CHANGELOG.md). Die laufende Version steht oben auf der Seite **Settings**
(`v0.1.0`, oder `v0.1.0-3-gabc1234` für einen Stand nach dem Release).

Docker-Images auf `ghcr.io/qwertz098/helm_lighthouse`:

| Tag | Inhalt |
|---|---|
| `0.1.0` | genau diese Version |
| `0.1` | neueste Version 0.1.x |
| `latest`, `main` | aktueller Stand von `main` (auch unveröffentlichte Änderungen) |
| `sha-<commit>` | ein einzelner Commit |

Für den Betrieb eine Version festlegen (`…:0.1.0`) statt `latest`.

Helm und Lighthouse dürfen verschiedene Versionen haben. Neben der Version steht unter
**Settings**, mit welchen Versionen der Gegenseite der Sync funktioniert (*≥ mindestens*)
und ab welcher alles Neue läuft (*empfohlen*); die Lighthouse zeigt unter **Overview** die
Version jedes Helms und ob ein Update empfohlen ist. Festgelegt in `app/compat.py`.

Neue Version veröffentlichen:

1. In `CHANGELOG.md` die Einträge unter *Unreleased* in einen Abschnitt mit der neuen
   Version und dem Datum verschieben, auf `main` bringen.
2. Tag setzen und pushen – der Workflow baut daraus die Images:
   ```bash
   git tag -a v0.2.0 -m "v0.2.0"
   git push origin v0.2.0
   ```

## IXON SecureEdge Pro

Siehe [IXON_DEPLOYMENT.md](IXON_DEPLOYMENT.md) für Cross-Compile und Deployment auf `linux/arm64`.

## Tech Stack

Starlette · Uvicorn · HTMX · Jinja2 · Tiptap · SQLite (aiosqlite) · PyYAML · aiosmtplib
