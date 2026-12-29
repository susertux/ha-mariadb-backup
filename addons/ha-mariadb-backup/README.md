# MariaDB Backup

Experimentelle Home-Assistant-Supervisor-App für zeitgesteuerte, komprimierte Backups einer MariaDB-Datenbank. Version `0.1.3-rc.1`, ausschließlich `amd64`/`x86_64`.

> **Experimentell – Nutzung auf eigene Gefahr.** Lege vor dem produktiven Einsatz eine eigene Sicherung an und teste einen Restore in einer isolierten MariaDB-Instanz. Für Datenverlust wird keine Haftung übernommen.

## Was wird gesichert?

- Tabellendefinitionen, Views und Tabelleninhalte einschließlich der Home-Assistant-Historie (`states` und `events`).
- Nicht enthalten sind SQL-Trigger, SQL-Prozeduren/-Funktionen und SQL-Event-Scheduler-Objekte.

## Einrichtung in Kürze

1. **Datenbankkonto anlegen:** Das Konto `ha_backup` benötigt auf der zu sichernden Datenbank ausschließlich `SELECT` und `SHOW VIEW`. Die Vorlage mit Platzhaltern liegt unter [create-backup-user.sql.example](https://github.com/susertux/ha-mariadb-backup/blob/main/examples/create-backup-user.sql.example).
2. **Passwortdatei anlegen:** Das Passwort kommt nicht in die App-Optionen, sondern nach `/share/ha-mariadb-backup/secrets/data.password`. Das Verzeichnis benötigt Modus `0700`, die Datei Modus `0600`.
3. **App installieren:** Füge `https://github.com/susertux/ha-mariadb-backup` unter **Einstellungen → Apps → App-Store** als eigene Repository-URL hinzu und installiere **MariaDB Backup**.
4. **Optionen prüfen:** Unter **Konfiguration** mindestens `db_host`, `db_name`, `db_user`, `db_password_file`, `target_dir`, `schedule` und `timezone` an die eigene Installation anpassen. Die Standardwerte stehen in [options.json](https://github.com/susertux/ha-mariadb-backup/blob/main/examples/options.json).
5. **Ersten Lauf kontrollieren:** Starte die App manuell. Für einen sofortigen Test kann `run_on_start` vorübergehend aktiviert oder ein zeitnaher Termin eingestellt werden. Prüfe anschließend **Log** und `status.json` im Zielverzeichnis und teste den Restore vor dem Regelbetrieb in einer isolierten MariaDB-Instanz.

Die ausführliche Anleitung mit allen Optionen, Restore-Hinweisen und Grenzen steht im **Dokumentation**-Tab der App.

## Wichtige Grenzen

- Keine TLS-Optionen: Nur ein vertrauenswürdiges internes Netz verwenden.
- `gzip` komprimiert, verschlüsselt aber nicht. `/share` und `/media` sind keine unabhängige Katastrophenkopie.
- Keine ARM64-Unterstützung.

[Apache-2.0-Lizenz](https://github.com/susertux/ha-mariadb-backup/blob/main/LICENSE)
