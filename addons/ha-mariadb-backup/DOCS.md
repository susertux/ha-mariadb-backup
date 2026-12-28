# MariaDB Backup

Experimentelle Supervisor-App für zeitgesteuerte, komprimierte MariaDB-Sicherungen. Version `0.1.2`, ausschließlich `amd64`/`x86_64`.

Die App-Quelle ist `https://github.com/susertux/ha-mariadb-backup`, das Image `ghcr.io/susertux/ha-mariadb-backup`. Die Nutzung erfolgt auf eigene Gefahr; vor einem produktiven Einsatz sind eigene Sicherungen und ein isolierter Restore erforderlich. Für Datenverlust wird keine Haftung übernommen.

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
| `retention_days` | `3` | Aufbewahrung; `0` deaktiviert das Löschen |
| `gzip_level` | `6` | Kompressionsstufe 1–9 |
| `dump_timeout_seconds` | `3600` | Zeitlimit für den Dump-Prozess |
| `retry_attempts` | `3` | Versuche bei geplanten Fehlern, 1–5 |
| `retry_backoff_seconds` | `300` | Pause zwischen Versuchen, 0–3600 |
| `run_on_start` | `false` | Zusätzlicher Lauf beim Start |

Die Labels und Hilfetexte der Optionen sind in `translations/de.yaml` und `translations/en.yaml` hinterlegt. Fehlt eine Sprache, verwendet die Home-Assistant-Oberfläche Englisch als Fallback.

Die Supervisor-Option `run_once` existiert nicht mehr. Gespeicherte Alt-Optionen vor einem Update entfernen; die Konfiguration lehnt sie mit Migrationshinweis ab. `--once` ist nur ein CLI-Flag für lokale oder isolierte Docker-Tests.

## Datenbankkonto und Secret

Auf der vorgesehenen Datenbank sind genau `SELECT` und `SHOW VIEW` erforderlich. Nicht erlaubt sind `ALL PRIVILEGES`, `GRANT OPTION`, fremde Rechte, rollenbasierte Grants oder aktive Rollen. Die Repository-Vorlage liegt unter `examples/create-backup-user.sql.example`.

Das Passwort liegt nicht in den App-Optionen, sondern in einer regulären Datei mit genau `0600`. Das Elternverzeichnis benötigt genau `0700`. Symlinks, Hardlinks und unsichere Parent-Wechsel werden abgelehnt. Ausgaben von `SHOW GRANTS` vor dem Teilen auf Authentication-Hashes und andere Secrets prüfen.

## Start und Betrieb

Ein Supervisor-Start verwendet immer den Scheduler. `run_on_start: false` verhindert einen zusätzlichen Startlauf. Für den sicheren Anfangszustand sind `boot: manual`, deaktivierter Watchdog und Auto-Update sowie `retention_days: 0` vorgesehen.

Die App protokolliert Status und Fehler in `status.json`. gzip, SHA-256, atomare Hard-Link-Veröffentlichung und Endprüfung müssen erfolgreich sein, bevor ein Lauf als Erfolg gilt. Retention läuft nur unter den dokumentierten Status- und Schutzbedingungen.

## Lokale Alarmzustände

Die App schreibt Alarmübergänge in die vorhandene `status.json`; es gibt keine zusätzliche Option oder Sidecar-Datei. Die Datei ist durch `backup_exclude` vom App-Datenarchiv ausgenommen und wird mit demselben Lock wie ein Backup aktualisiert.

| Feld | Bedeutung |
|---|---|
| `alerts` | Aktive Vorfälle je Art mit `since` und festem `detail`-Code |
| `resolutions` | Letzte Recovery je Art mit `since`, `resolved_at` und `detail` |
| `next_scheduled_for` | Zuletzt vorgemerkter geplanter Termin |
| `last_scheduled_completion` | Zuletzt quittierter tatsächlich ausgeführter Termin |
| `alert_event_id` | Monotoner Zähler nur für Aktivierung und Recovery |
| `alert_event` | Letzte Transition mit `id`, `type`, `kind`, `since`, `timestamp` und `detail` |

Die Arten und ihre Behandlung sind:

| Art | Aktivierung | Recovery |
|---|---|---|
| `backup_failure` | `backup_error`, `backup_warning`, `scheduler_error` oder `status_warning` | Nur ein warnfreier Lauf mit geschriebenem Status und `durability: fsynced`; Detail `backup_recovered` |
| `missed_run` | Beim Start ist ein vorgemerkter Termin älter als 900 Sekunden und nicht quittiert; Detail `missed_run` | Ein späterer warnfreier geplanter Lauf mit geschriebenem Status und `durability: fsynced`; Detail `schedule_recovered` |
| `post_publish` | Veröffentlichter Dump mit Endprüfungsfehler, nicht geschriebenem Status oder unbekannter Durability; Detail `manual_review_required` oder `status_warning` | **Nicht automatisch.** Manuelle Prüfung und unten beschriebenes Abschließen erforderlich |

Wiederholte Fehler desselben aktiven Vorfalls erzeugen keine weitere Transition. Kontrollierte Abbrüche und Lock-Konkurrenz lösen keinen Fehleralarm aus. Ein beim Start erkannter verpasster Termin wird nicht durch einen zusätzlichen Dump nachgeholt; das bestehende Verhalten bei Uhrkorrekturen während des Wartens bleibt unverändert.

**Beispiel für einen Retry:** Der erste Versuch aktiviert `backup_failure`. Veröffentlicht ein späterer Versuch den Dump, wird die Retention wegen des vorherigen Fehlerstatus mit einer Warnung übersprungen. Der Vorfall bleibt deshalb aktiv; erst ein späterer warnfreier Lauf mit geschriebenem Status und `durability: fsynced` löst ihn auf. Das ist beabsichtigt, weil die übersprungene Retention ein realer offener Punkt ist.

Alert-Updates sind best-effort. Ein Fehler der Alert-Senke verändert Backup-Ergebnis, Exit-Code und Retention nicht; die übrigen Backup-Statusfelder bleiben von der Alert-Aktualisierung unberührt. Rohe Exception- und Warnungstexte gehören nicht in die Alert-Felder. Beim Lesen werden Art und Detail gegen Allowlists geprüft; ungültige Alert-Daten werden wie andere Statusfehler quarantänisiert.

### Rollback auf einen Stand ohne Alerting

Ein Stand ohne Alerting akzeptiert den neuen Baseline-Zustand `idle` nicht und quarantänisiert eine entsprechende `status.json`. Die Alert-Felder werden beim Rollback nicht migriert. Vor dem Start einer älteren Version daher:

1. App stoppen.
2. `status.json` nicht löschen, sondern im selben privaten Zielverzeichnis beispielsweise in `.status-pre-rollback-20260128T040000Z.json` umbenennen. Das vorhandene `backup_exclude`-Muster `.status-*` erfasst auch diese Datei.
3. Erst danach die ältere Version starten. Dump- und Recovery-Dateien bleiben unverändert; Retention bleibt bis zu einem neuen konsistenten Erfolgsstatus gesperrt.

### Post-Publish manuell abschließen

1. App stoppen und die externe Automation für das Wartungsfenster deaktivieren.
2. `post_publish_path`, gegebenenfalls `recovery_file`, gzip-Integrität und Dateibestand manuell prüfen. Nichts löschen und keine Retention ausführen. Bei offenem Vorfall bleiben diese beiden Pfadfelder auch in einem späteren Erfolgsstatus erhalten.
3. Nach der Prüfung `status.json` im selben privaten Zielverzeichnis beispielsweise in `.status-reviewed-20260128T040000Z.json` umbenennen, nicht löschen. Das vorhandene `backup_exclude`-Muster `.status-*` erfasst auch diese Datei.
4. App neu starten und die externe Automation erst wieder aktivieren, wenn der neue Status stabil gelesen werden kann. Dump- und Recovery-Dateien bleiben unverändert; ohne vorherigen Erfolgsstatus bleibt Retention gesperrt. Der manuell zurückgesetzte `alert_event_id` ist keine automatische Recovery-Meldung.

### Externe Home-Assistant-Anbindung

Die App selbst versendet keine Benachrichtigungen und bietet derzeit keine HTTP-/Ingress-Status-API. Ein gestoppter Prozess kann seinen eigenen Ausfall nicht melden. Deshalb sind zusätzlich eine externe Überwachung auf `unavailable` beziehungsweise einen überfälligen geplanten Termin, ein unabhängiger Heartbeat/Prozessnachweis und ein betrieblicher Verantwortlicher erforderlich.

Die Transition-Automation wurde **im Core-Devcontainer mit synthetischem Status getestet**; die ergänzte `availability`-Regel wurde separat mit fehlender Statusdatei geprüft. **Auf VM102 sind die HAOS-Statusleserechte und der externe Prozessalarm mit Heartbeat nachgewiesen; ein produktiver Dauerbetrieb ist dadurch nicht freigegeben.** Die Vorlage liest nur die genannten JSON-Felder. Die Automation triggert ausschließlich auf das Attribut `alert_event_id`, nicht auf jeden Sensorabruf oder auf Änderungen von `alerts`:

```yaml
command_line:
  - sensor:
      name: "MariaDB Backup Status"
      unique_id: "mariadb_backup_status"
      command: "cat /share/mariadb-backup/status.json"
      availability: "{{ value is not none and value_json is defined }}"
      value_template: "{{ value_json.state | default('idle') }}"
      json_attributes:
        - alert_event_id
        - alert_event
        - alerts
        - resolutions
        - updated_at
      scan_interval: 60

automation:
  - alias: "MariaDB Backup Alarmtransition"
    triggers:
      - trigger: state
        entity_id: sensor.mariadb_backup_status
        attribute: alert_event_id
    conditions:
      - condition: template
        value_template: >-
          {{ trigger.from_state is not none
             and trigger.to_state is not none
             and trigger.from_state.state not in ['unknown', 'unavailable']
             and trigger.to_state.state not in ['unknown', 'unavailable'] }}
    actions:
      - variables:
          event: "{{ trigger.to_state.attributes.alert_event | default({}) }}"
      - choose:
          - conditions: "{{ event.get('type') == 'activated' }}"
            sequence:
              - action: persistent_notification.create
                data:
                  title: "MariaDB Backup: Alarm aktiv"
                  message: "{{ event.get('kind') }} / {{ event.get('detail') }} seit {{ event.get('since') }}"
          - conditions: "{{ event.get('type') == 'resolved' }}"
            sequence:
              - action: persistent_notification.create
                data:
                  title: "MariaDB Backup: Recovery"
                  message: "{{ event.get('kind') }} behoben: {{ event.get('detail') }}"
```

Die `availability`-Regel ist erforderlich: Ohne sie wird eine fehlende Datei bei `command_line` zu `unknown`, und das Wert-Template wird nicht ausgeführt.

Ein separater synthetischer Core-Test prüfte außerdem einen terminbezogenen externen Monitor: Alter `updated_at` bei künftig geplantem `next_scheduled_for` blieb ohne Alarm; ein überfälliger Termin ohne passende Quittierung und eine fehlende Datei erzeugten jeweils genau eine Aktivierung und Recovery ohne Duplikate durch wiederholtes Polling. `updated_at` ist kein Heartbeat. Eine produktive externe Schwelle muss aus Schedule, Dump-Dauer und Retry abgeleitet werden; ein hängender oder gestoppter Prozess benötigt einen unabhängigen Heartbeat/Prozessnachweis.

Auf VM102 wurden die Leserechte der `0640`-Statusdatei, die geladene Automation und ein unabhängiger Prozessmonitor mit echten Down-/Recovery-Notifications nachgewiesen. Ein künstlicher Backup-Fehler wurde nicht injiziert; für einen Produktivbetrieb sind Alarmschwelle, Verantwortlichkeit und ein dauerhafter Heartbeat noch festzulegen.

## Betriebsentscheidungen 2026-12-28

- **Netz/TLS:** Die App hat keine TLS-Optionen. Verwendet wird ausschließlich ein ausdrücklich vertrauenswürdiges internes Netz; ein unverschlüsselter produktiver oder unvertrauenswürdiger Netzbetrieb ist nicht freigegeben.
- **Datenbankkonto:** Auf VM102 sind global nur `USAGE` sowie auf `homeassistant.*` nur `SELECT` und `SHOW VIEW` nachgewiesen, ohne aktive Rolle. Die Hostfreigabe `%` ist eine Testgrenze und vor einem Produktivbetrieb durch eine passende enge Hostfreigabe zu ersetzen.
- **Schedule und Retention:** Der Standardtermin bleibt `04:00` in `Europe/Berlin`. Der Standard für `retention_days` ist `3`; `0` deaktiviert das Löschen. Vor einer produktiven Aktivierung sind Backup-Fenster, Ressourcenbedarf und vorhandene HA-Backup-Termine zu prüfen und ausdrücklich festzulegen.
- **Externe Speicherung:** Export, externe verschlüsselte Ablage und Restore sind **Roadmap/Nice-to-have**. Die App speichert intern; die Verantwortung für einen manuellen Export und dessen Sicherheit liegt beim Nutzer.
- **Alarmierung:** Die produktive Schwelle wird aus Schedule, Dump-Dauer und Retry abgeleitet. Ein gestoppter oder hängender Prozess benötigt einen unabhängigen Heartbeat; `updated_at` allein ist keiner.

## Lizenz

Copyright 2026 susertux. Diese App steht unter [Apache License 2.0](../../LICENSE). Base-Image und installierte Pakete behalten ihre eigenen Lizenzen.

## Restore und Grenzen

Nur in eine frische, isolierte MariaDB-Instanz importieren. Manifest und Status vor dem Import prüfen; Definitionen, Views, Zeilenzahlen und Inhalte vergleichen. Ausgeschlossene SQL-Objekte sind nicht Bestandteil des Dumps.

`gzip` verschlüsselt nicht. Die App hat keine TLS-Optionen und setzt ein ausdrücklich vertrauenswürdiges internes Netz voraus. `--single-transaction --quick --skip-lock-tables` setzt geeignete transaktionale Tabellen, insbesondere InnoDB, und pausierte DDL voraus.

Supervisor-Backups können sensible App- und Supervisor-Metadaten enthalten. Archive müssen verschlüsselt und geschützt aufbewahrt werden; `backup_exclude` allein genügt nicht.
