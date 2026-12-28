# MariaDB Backup

Experimentelle Supervisor-App für zeitgesteuerte, komprimierte MariaDB-Sicherungen. Version `0.1.0`, ausschließlich `amd64`/`x86_64`; keine Produktivfreigabe.

## Sicherungsumfang

Genau ein Datenbankkonto sichert Tabellendefinitionen, Views und Tabelleninhalte einschließlich der Home-Assistant-Historie. Ausgeschlossen sind nur SQL-Trigger, SQL-Prozeduren/-Funktionen und SQL-Event-Scheduler-Objekte.

Manifest und `status.json` verwenden:

```json
{
  "scope": "tables-views-data",
  "excluded_objects": ["events", "routines", "triggers"]
}
```

Das Format `split-v2` enthält drei gzip-Member: Daten, Ausschlussvermerk und Manifest.

## Optionen

| Option | Standard | Bedeutung |
|---|---|---|
| `db_host` | `core-mariadb` | MariaDB-Host |
| `db_port` | `3306` | TCP-Port |
| `db_name` | `homeassistant` | Datenbankname |
| `db_user` | `ha_backup` | Dediziertes Backup-Konto |
| `db_password_file` | `/share/ha-mariadb-backup/secrets/data.password` | Private Passwortdatei |
| `schedule` | `04:00` | Tägliche lokale Zeit `HH:MM` |
| `timezone` | `Europe/Berlin` | IANA-Zeitzone |
| `target_dir` | `/share/mariadb-backup` | Ziel unter `/share` oder `/media` |
| `retention_days` | `14` | Aufbewahrung; `0` deaktiviert das Löschen |
| `gzip_level` | `6` | Kompressionsstufe 1–9 |
| `dump_timeout_seconds` | `3600` | Zeitlimit für den Dump-Prozess |
| `retry_attempts` | `3` | Versuche bei geplanten Fehlern, 1–5 |
| `retry_backoff_seconds` | `300` | Pause zwischen Versuchen, 0–3600 |
| `run_on_start` | `false` | Zusätzlicher Lauf beim Start |

Die Supervisor-Option `run_once` existiert nicht mehr. Gespeicherte Alt-Optionen vor einem Update entfernen; die Konfiguration lehnt sie mit Migrationshinweis ab. `--once` ist nur ein CLI-Flag für lokale oder isolierte Docker-Tests.

## Datenbankkonto und Secret

Auf der vorgesehenen Datenbank sind genau `SELECT` und `SHOW VIEW` erforderlich. Nicht erlaubt sind `ALL PRIVILEGES`, `GRANT OPTION`, fremde Rechte, rollenbasierte Grants oder aktive Rollen. Die Repository-Vorlage liegt unter `examples/create-backup-user.sql.example`.

Das Passwort liegt nicht in den App-Optionen, sondern in einer regulären Datei mit genau `0600`. Das Elternverzeichnis benötigt genau `0700`. Symlinks, Hardlinks und unsichere Parent-Wechsel werden abgelehnt. Ausgaben von `SHOW GRANTS` vor dem Teilen auf Authentication-Hashes und andere Secrets prüfen.

## Start und Betrieb

Ein Supervisor-Start verwendet immer den Scheduler. `run_on_start: false` verhindert einen zusätzlichen Startlauf. Für den sicheren Anfangszustand sind `boot: manual`, deaktivierter Watchdog und Auto-Update sowie `retention_days: 0` vorgesehen.

Die App protokolliert Status und Fehler in `status.json`. gzip, SHA-256, atomare Hard-Link-Veröffentlichung und Endprüfung müssen erfolgreich sein, bevor ein Lauf als Erfolg gilt. Retention läuft nur unter den dokumentierten Status- und Schutzbedingungen.

## Restore und Grenzen

Nur in eine frische, isolierte MariaDB-Instanz importieren. Manifest und Status vor dem Import prüfen; Definitionen, Views, Zeilenzahlen und Inhalte vergleichen. Ausgeschlossene SQL-Objekte sind nicht Bestandteil des Dumps.

`gzip` verschlüsselt nicht. Die App hat keine TLS-Optionen und setzt ein ausdrücklich vertrauenswürdiges internes Netz voraus. `--single-transaction --quick --skip-lock-tables` setzt geeignete transaktionale Tabellen, insbesondere InnoDB, und pausierte DDL voraus.

Supervisor-Backups können sensible App- und Supervisor-Metadaten enthalten. Archive müssen verschlüsselt und geschützt aufbewahrt werden; `backup_exclude` allein genügt nicht.
