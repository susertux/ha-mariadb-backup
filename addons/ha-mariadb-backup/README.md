# MariaDB Backup

![MariaDB Backup Logo](logo.png)

![MariaDB Backup Icon](icon.png)

Experimentelle Home-Assistant-Supervisor-App für zeitgesteuerte, komprimierte SQL-Dumps einer externen MariaDB-Datenbank. Version `0.1.2`, ausschließlich `amd64`/`x86_64`.

> **Experimentell – Nutzung auf eigene Gefahr.** Vor einem produktiven Einsatz eigene Sicherungen und einen isolierten Restore testen. Für Datenverlust wird keine Haftung übernommen.

## Sicherungsumfang

Genau ein Datenbankkonto sichert Tabellendefinitionen, Views und Tabelleninhalte einschließlich der Home-Assistant-Historie. Ausgeschlossen sind nur SQL-Trigger, SQL-Prozeduren/-Funktionen und SQL-Event-Scheduler-Objekte; die HA-Tabellen `states` und `events` sind davon nicht betroffen.

Das Format `split-v2` enthält Daten, Ausschlussvermerk und Manifest als drei gzip-Member. `gzip` komprimiert, verschlüsselt aber nicht.

## Dokumentation

- [Vollständige App-Dokumentation](DOCS.md)
- [Optionen und Beispiele](../../examples/options.json)
- [Repository-Übersicht und lokale Prüfungen](../../README.md)

Die Konfigurationslabels sind in `translations/de.yaml` und `translations/en.yaml` auf Deutsch und Englisch hinterlegt. Fehlt eine Sprache, verwendet die Home-Assistant-Oberfläche Englisch als Fallback.

Vor einem echten Lauf sind Datenbankrechte, Storage-Engines, DDL-Fenster, Zielrechte und ein isolierter Restore zu prüfen. Zunächst sind `boot: manual`, deaktivierter Watchdog und Auto-Update, `run_on_start: false` und `retention_days: 0` vorgesehen.

## Lizenz

Copyright 2026 susertux. Die App steht unter [Apache License 2.0](../../LICENSE). Base-Image und installierte Pakete behalten ihre eigenen Lizenzen.

## Bekannte Grenzen

- Keine TLS-Optionen und keine ARM64-Unterstützung.
- Kein manueller UI-Dump und kein sichtbarer DB-Verbindungsstatus.
- Produktive externe Alarmierung inklusive Heartbeat bleibt offen. Externe Speicheranbindung mit Export, Verschlüsselung und Restore ist **Roadmap/Nice-to-have**; die Verantwortung für einen manuellen Export liegt beim Nutzer. PVE-Host-Tests sind kein App-Release-Kriterium.
- App-Quelle: `https://github.com/susertux/ha-mariadb-backup`; Image: `ghcr.io/susertux/ha-mariadb-backup`.
