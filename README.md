# MariaDB Backup

Experimentelle Home-Assistant-Supervisor-App für zeitgesteuerte, komprimierte Backups einer MariaDB-Datenbank. Version `0.1.3-rc.1`, ausschließlich `amd64`/`x86_64`.

<p align="center">
  <a href="addons/ha-mariadb-backup/config.yaml"><img src="assets/badge-version.svg" alt="Version: 0.1.3-rc.1" height="80"></a>&nbsp;&nbsp;
  <a href="addons/ha-mariadb-backup/config.yaml"><img src="assets/badge-platform.svg" alt="Plattform: amd64/x86_64" height="80"></a>&nbsp;&nbsp;
  <a href="LICENSE"><img src="assets/badge-license.svg" alt="Lizenz: Apache-2.0" height="80"></a>&nbsp;&nbsp;
  <a href="https://github.com/users/susertux/packages/container/package/ha-mariadb-backup"><img src="assets/badge-ghcr.svg" alt="Container-Image auf GHCR" height="80"></a>
</p>

> **Experimentell – Nutzung auf eigene Gefahr.** Lege vor dem produktiven Einsatz eigene Sicherungen an und teste einen Restore in einer isolierten MariaDB-Instanz. Für Datenverlust wird keine Haftung übernommen.

## Was wird gesichert?

Die App verwendet ein dediziertes Datenbankkonto und sichert Tabellendefinitionen, Views und Tabelleninhalte einschließlich der Home-Assistant-Historie (`states` und `events`). Ausgeschlossen sind SQL-Trigger, SQL-Prozeduren/-Funktionen und SQL-Event-Scheduler-Objekte.

## Einrichtung in Kürze

1. Lege ein Datenbankkonto mit ausschließlich `SELECT` und `SHOW VIEW` auf der zu sichernden Datenbank an. Die [SQL-Vorlage](examples/create-backup-user.sql.example) enthält Platzhalter für Host und Passwort.
2. Lege das Passwort in einer regulären Datei mit Modus `0600` ab; das Elternverzeichnis benötigt genau `0700`. Standardpfad: `/share/ha-mariadb-backup/secrets/data.password`.
3. Füge `https://github.com/susertux/ha-mariadb-backup` unter **Einstellungen → Apps → App-Store** als eigene Repository-URL hinzu und installiere **MariaDB Backup**.
4. Passe die [Optionen](examples/options.json) an deine Installation an, insbesondere Datenbank-Host, Datenbankname, Benutzer, Passwortdatei, Zielverzeichnis, Zeitplan und Zeitzone.
5. Starte die App zunächst manuell und kontrolliere Log und `status.json`. Teste den Dump vor dem Regelbetrieb in einer isolierten MariaDB-Instanz.

Die ausführliche Anleitung mit allen Optionen, dem ersten Testlauf, Restore und Grenzen steht in der [App-Dokumentation](addons/ha-mariadb-backup/DOCS.md).

## Wichtige Grenzen

- Keine TLS-Optionen: Nur ein vertrauenswürdiges internes Netz verwenden.
- `gzip` komprimiert, verschlüsselt aber nicht. `/share` und `/media` sind keine unabhängige Katastrophenkopie.
- Keine ARM64-Unterstützung, kein manueller UI-Dump und kein sichtbarer DB-Verbindungsstatus.
- Externe Alarmierung und Heartbeat bleiben Betriebsaufgaben des Nutzers.
- Externe Speicheranbindung mit Export, Verschlüsselung und Restore ist **Roadmap/Nice-to-have**; bis dahin liegt der manuelle Export beim Nutzer.

## Entwickler

App-Code, Tests und lokale Prüfskripte liegen in [`addons/`](addons/), [`tests/`](tests/) und [`scripts/`](scripts/). Technische Details stehen in der [App-Dokumentation](addons/ha-mariadb-backup/DOCS.md); verbindliche Prüf- und Commit-Regeln stehen in [AGENTS.md](AGENTS.md).

Bei Pushes und Pull Requests auf `main` führt der [Check-Workflow](.github/workflows/check.yml) die Projektchecks aus.

Der [Image-Workflow](.github/workflows/image.yml) wird manuell gestartet. `publish=false` prüft nur den Build; `publish=true` pusht eine neue Version nach GHCR und verwendet dafür das Actions-Secret `GHCR_TOKEN` mit einem Personal Access Token (classic) und ausschließlich dem Scope `write:packages`. Vorhandene Version-Tags werden abgelehnt und nicht überschrieben; es wird kein `latest`-Tag erzeugt.

Vor jedem Push werden Working Tree und Git-History des Kandidaten mit **gitleaks** und **Trufflehog** geprüft. Trufflehog läuft ohne Online-Verifikation und Update-Check; Berichte und mögliche Fundwerte bleiben privat. Die Prüfung wird für jeden neuen Kandidaten wiederholt.

## Lizenz

Copyright 2026 susertux. Der Code steht unter [Apache License 2.0](LICENSE). Base-Image und installierte Pakete behalten ihre eigenen Lizenzen.

## KI-Transparenz

Die Entwicklung dieser App wurde mit einem KI-Coding-Agenten unterstützt. Änderungen werden vor einer Veröffentlichung durch den Maintainer geprüft; es werden keine autonomen Pull Requests, Issues oder Review-Kommentare erstellt.
