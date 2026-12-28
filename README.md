# MariaDB Backup

Experimentelle Home-Assistant-Supervisor-App für zeitgesteuerte, komprimierte SQL-Dumps einer externen MariaDB-Datenbank.

> **Review-Snapshot:** Dieser Stand enthält keine Git-History und keine internen Produktiv- oder Infrastrukturmetadaten. Version `0.1.1`, ausschließlich `amd64`/`x86_64`. Es besteht keine Produktivfreigabe und keine App-Store-Veröffentlichung.

## Sicherungsumfang

Die App verwendet genau ein Datenbankkonto und sichert:

- Tabellendefinitionen,
- Views,
- Tabelleninhalte einschließlich der Home-Assistant-Historie.

Ausgeschlossen sind ausschließlich SQL-Trigger, SQL-Prozeduren/-Funktionen und SQL-Event-Scheduler-Objekte. HA-Automations-Trigger und HA-Events sind davon nicht betroffen. Manifest und `status.json` kennzeichnen den Umfang als `tables-views-data` sowie `excluded_objects: [events, routines, triggers]`.

Das Format bleibt `split-v2` mit drei gzip-Membern: Daten, Ausschlussvermerk und Manifest.

## Voraussetzungen

- Externe MariaDB mit geeigneten transaktionalen Tabellen, insbesondere InnoDB; DDL muss für den Dump pausiert sein.
- Ein dediziertes Konto mit nur `SELECT` und `SHOW VIEW` auf der vorgesehenen Datenbank und einer möglichst engen Hostfreigabe.
- Ein vertrauenswürdiges internes Netz. Die App hat derzeit keine TLS-Optionen.
- Ein Ziel unter `/share` oder `/media` mit Hard-Link-Unterstützung und ausreichend Platz.

`/share` und `/media` sind keine unabhängige oder verschlüsselte Katastrophenkopie. `gzip` komprimiert, verschlüsselt aber nicht.

## Installation und Konfiguration

1. Datenbankkonto nach `examples/create-backup-user.sql.example` anlegen. Keine `ALL PRIVILEGES`, kein `GRANT OPTION`, keine aktiven Rollen und keine fremden Datenbankrechte verwenden.
2. Das Passwort ausschließlich in einer regulären Datei mit Modus `0600` ablegen. Das Elternverzeichnis benötigt genau `0700`; Symlinks, Hardlinks und unsichere Parent-Wechsel werden abgelehnt.
3. Die App am von der verwendeten Supervisor-Version unterstützten lokalen App-Pfad bereitstellen und `addons/ha-mariadb-backup/config.yaml` prüfen.
4. Die Optionen anhand von `examples/options.json` setzen. Alle Optionen und Standardwerte sind in [der App-Dokumentation](addons/ha-mariadb-backup/DOCS.md) beschrieben.
5. Zunächst `boot: manual`, Watchdog und Auto-Update deaktiviert, `run_on_start: false` und `retention_days: 0` verwenden. Zeitplan und Retention erst nach isoliertem Restore-Nachweis und ausdrücklicher Betriebsentscheidung aktivieren.

Die frühere Supervisor-Option `run_once` ist entfernt und vor einem Update aus gespeicherten Optionen zu löschen. Alte Metadaten-Optionen werden ebenfalls mit Migrationshinweis abgelehnt.

## Betrieb

Ein Supervisor-Start verwendet immer den Scheduler. `run_on_start: false` verhindert einen zusätzlichen Lauf beim Start. `--once` ist ausschließlich ein CLI-Flag für lokale oder isolierte Docker-Tests und keine Supervisor-Option.

Die App enthält Zeitplan, Lock, Wiederholungen, Dump-Timeout, gzip-/SHA-256-Prüfung, atomare Veröffentlichung per Hard Link, Statusdatei und Retention. Ein neuer Dump wird erst nach Integritätsprüfung atomar veröffentlicht; der Erfolgsstatus folgt erst nach erfolgreicher Endprüfung. Retention ist an einen nachweisbar dauerhaften Status und Schutzregeln gebunden.

Lokale Alarmübergänge für Backup-/Scheduler-Fehler, verpasste Termine und Recovery sind in `status.json` implementiert und lokal getestet. Sie verwenden feste Detail-Codes und einen Transition-Zähler statt roher Fehlertexte. Post-Publish-Fälle bleiben bis zur manuellen Prüfung aktiv. Die App versendet selbst keine Benachrichtigungen; externe Home-Assistant-Automation, die Überwachung eines gestoppten Prozesses und der HAOS-Nachweis bleiben erforderlich. Felder, Grenzen und eine YAML-Vorlage, deren Transition- und Verfügbarkeitslogik im Core-Devcontainer synthetisch getestet wurde, stehen in [der App-Dokumentation](addons/ha-mariadb-backup/DOCS.md).

Supervisor-Backups können App-Optionen und Supervisor-Metadaten enthalten. Verschlüsselung und geschützte Aufbewahrung dieser Archive sind erforderlich; `backup_exclude` ist keine alleinige Secret-Grenze.

## Restore

Ausschließlich in eine frische, isolierte MariaDB-Instanz importieren. Vorher `scope` und `excluded_objects` im Manifest sowie `backup_scope` in `status.json` prüfen. Tabellendefinitionen, Views, Zeilenzahlen und Inhalte vergleichen. Ausgeschlossene SQL-Objekte nicht als mitgesichert annehmen und bei Bedarf gesondert sichern. Vor einer Produktiventscheidung ist ein Recorder-Test gegen das isolierte Ziel erforderlich.

## Lokale Prüfung

```sh
sh scripts/check.sh
sh scripts/demo-local.sh
```

Die Tests verwenden temporäre Verzeichnisse und synthetische Daten. Die Demo nutzt `--once` und benötigt keine echte Datenbank. Sie schreibt nach `/tmp/ha-mariadb-backup-demo`.

## Bekannte Grenzen

- Experimenteller Stand ohne Produktivfreigabe.
- Keine TLS-Optionen und keine ARM64-Unterstützung.
- Release-Prozess und Veröffentlichung sind weiterhin nicht freigegeben. Lizenz: [Apache-2.0](LICENSE).
- Kein manueller UI-Dump und kein sichtbarer DB-Verbindungsstatus. Eigene Grafiken liegen als `addons/ha-mariadb-backup/logo.png` und `icon.png` bei.
- Produktive externe Alarmierung inklusive Heartbeat, HAOS-Lifecycle-/Rollback-Nachweis sowie eine externe verschlüsselte Kopie bleiben offene Betriebsaufgaben.

`repository.json` bezeichnet die vorgesehene private Review-Adresse, nicht eine produktive App-Store-Quelle.

## Lizenz

Copyright 2026 susertux. Der Code steht unter [Apache License 2.0](LICENSE). Base-Image und installierte Pakete behalten ihre eigenen Lizenzen.

## KI-Transparenz

Die Entwicklung dieser App wurde mit einem KI-Coding-Agenten unterstützt. Vor einer Veröffentlichung sind die Änderungen durch den Maintainer zu prüfen; es werden keine autonomen Pull Requests, Issues oder Review-Kommentare erstellt.
