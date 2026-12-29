# Changelog

## 0.1.3-rc.1 – experimenteller Release-Kandidat, 2026-12-29

- Versionsmetadaten und Dokumentation auf `0.1.3-rc.1` angehoben; der Stand bleibt als `experimental` gekennzeichnet.
- Backup-Code und Backup-Verhalten bleiben gegenüber `0.1.2` unverändert.
- GitHub-Actions-Workflows auf Node24 aktualisiert; der Image-Tag ist ausschließlich `0.1.3-rc.1`, ohne `latest`.

## 0.1.2 – experimenteller Stand, 2026-12-28

- GHCR-Image `ghcr.io/susertux/ha-mariadb-backup` und Installationsdoku für den Update-Bezug ergänzt.
- Der Standard für `retention_days` wurde von 14 auf 3 Tage geändert; `0` deaktiviert weiterhin das Löschen.
- `AGENTS.md`, `SECURITY.md` und die Dokumentation der Secret-Scans ergänzt.
- Regressionstest für die Versions- und Image-Metadaten ergänzt.
- App- und Projekt-Dokumentation auf eine nutzerorientierte Einrichtung und eine separate technische Referenz umgestellt.
- Eigenen CI-Workflow für die Projektchecks bei Pushes und Pull Requests ergänzt.
- Manuellen GitHub-Actions-Build für künftige GHCR-Images mit Schutz vor überschriebenen Tags ergänzt.

## 0.1.1 – Teststand, 2026-12-28

- Gültiger initialer `idle`-Status löst beim ersten Dump keine falsche Warnung mehr aus.
- Die Sekret-Redaktion beschränkt sich auf freie Status-Texte; technische Felder und Alert-Codes bleiben unverändert.
- Regressionstests ergänzt; 142 lokale Tests erfolgreich.

## 0.1.0 – unveröffentlichter Arbeitsstand, 2026-12-28

- Experimenteller Supervisor-Stand für zeitgesteuerte MariaDB-SQL-Dumps mit genau einem Datenbankkonto.
- `split-v2` mit Daten, Ausschlussvermerk und Manifest; Tabellen, Views und HA-Historie sind enthalten, SQL-Trigger, Routinen und SQL-Event-Scheduler-Objekte ausgeschlossen.
- Atomare Veröffentlichung, gzip-/SHA-256-Prüfung, Statusdatei, Lock, Retry, Scheduler und Retention.
- Lokale Alarmübergänge mit festen Detail-Codes, Deduplikation und manueller Post-Publish-Behandlung.
- Synthetische Core-Nachweise für HA-Transitionen, fehlende Statusdatei und terminbezogene externe Alarmgrenzfälle.
- Explizites OCI-Versionslabel, eigenes App-Logo und App-Icon ergänzt.
- Lizenz auf Apache-2.0 festgelegt; Copyright-Hinweis und Lizenztext ergänzt.
- Deutsche und englische Labels und Hilfetexte für alle Konfigurationsoptionen ergänzt.

### Aktuelle Grenzen

Experimenteller Stand; Nutzung auf eigene Gefahr. Die App bietet keine TLS-Optionen und setzt ein vertrauenswürdiges internes Netz voraus. Manueller UI-Dump, sichtbarer DB-Verbindungsstatus und externe Speicheranbindung sind nicht enthalten. Externe Alarmierung, Heartbeat und verschlüsselte Kopien bleiben Betriebsaufgaben des Nutzers. Externe Speicheranbindung mit Export, Verschlüsselung und Restore ist **Roadmap/Nice-to-have**. Die Lizenz ist Apache-2.0.
