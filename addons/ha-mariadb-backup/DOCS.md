# MariaDB Backup

Experimentelle Supervisor-App für zeitgesteuerte, komprimierte MariaDB-Sicherungen. Version `0.1.3-rc.1`, ausschließlich `amd64`/`x86_64`.

> **Experimentell – Nutzung auf eigene Gefahr.** Lege vor dem produktiven Einsatz eigene Sicherungen an und teste einen Restore in einer isolierten MariaDB-Instanz. Für Datenverlust wird keine Haftung übernommen.

## Einrichtung

### 1. Voraussetzungen prüfen

- Die MariaDB-Datenbank muss erreichbar sein und für den Dump geeignete transaktionale Tabellen, insbesondere InnoDB, verwenden. DDL-Arbeiten müssen während des Dumps pausieren.
- Die App hat keine TLS-Optionen. Verwende sie nur in einem vertrauenswürdigen internen Netz.
- Als Ziel ist ein Verzeichnis unter `/share` oder `/media` mit ausreichend Platz vorgesehen, beispielsweise `/share/mariadb-backup`. Das Zielverzeichnis legt die App bei Bedarf an.

### 2. Datenbankkonto anlegen

Lege mit einem administrierenden Datenbankzugang ein eigenes Konto an, beispielsweise `ha_backup`. Es benötigt auf der zu sichernden Datenbank ausschließlich `SELECT` und `SHOW VIEW`; keine `ALL PRIVILEGES`, kein `GRANT OPTION`, keine rollenbasierten Grants oder aktiven Rollen und keine zusätzlichen Rechte für Trigger, Routinen oder Events. Ausgaben von `SHOW GRANTS` vor dem Teilen auf Authentication-Hashes und andere Secrets prüfen.

Die [SQL-Vorlage](https://github.com/susertux/ha-mariadb-backup/blob/main/examples/create-backup-user.sql.example) enthält die notwendigen Befehle. Ersetze darin `ADDON_HOST_PLACEHOLDER` durch die tatsächliche Quelladresse der App und `CHANGE_ME_DATA` durch ein langes, einzigartiges Passwort, bevor du sie ausführst. Prüfe die vergebenen Rechte anschließend lesend mit einem administrierenden Zugang.

### 3. Passwortdatei anlegen

Das Passwort gehört nicht in die App-Optionen. Lege die Datei auf dem Home-Assistant-Host beziehungsweise über einen SSH-Zugang mit Zugriff auf `/share` an:

```bash
mkdir -p /share/ha-mariadb-backup/secrets
chmod 0700 /share/ha-mariadb-backup/secrets
touch /share/ha-mariadb-backup/secrets/data.password
chmod 0600 /share/ha-mariadb-backup/secrets/data.password
```

Trage danach ausschließlich das Datenbankpasswort in `data.password` ein, ohne zusätzliche Erklärungen oder weitere Zeilen. Das Verzeichnis muss genau `0700` und die reguläre Datei genau `0600` haben. Symlinks und Hardlinks werden abgelehnt. Wenn du die Datei über Windows/Samba anlegst, kontrolliere und setze die Modi anschließend über SSH oder das Host-Terminal.

### 4. App installieren und konfigurieren

1. Öffne **Einstellungen → Apps → App-Store** und füge als eigene Repository-URL `https://github.com/susertux/ha-mariadb-backup` hinzu.
2. Installiere **MariaDB Backup** und öffne **Konfiguration**.
3. Passe mindestens diese Werte an deine Installation an:
   - `db_host`: `core-mariadb` für die entsprechende MariaDB-App, sonst Hostname oder IP des Datenbankservers;
   - `db_name` und `db_user`: Datenbank und das eben angelegte Konto;
   - `db_password_file`: `/share/ha-mariadb-backup/secrets/data.password` oder dein abweichender Pfad;
   - `target_dir`: ein Unterverzeichnis von `/share` oder `/media`;
   - `schedule` und `timezone`: gewünschte tägliche Startzeit und Zeitzone.
4. Speichere die Konfiguration und starte die App zunächst manuell.

### 5. Ersten Lauf und Restore prüfen

Für den ersten Test setzt du `retention_days` vorübergehend auf `0`, damit keine alten Sicherungen automatisch gelöscht werden. Im Normalbetrieb bleibt `run_on_start` auf `false`. Für einen einmaligen Soforttest kannst du `run_on_start` vorübergehend auf `true` setzen und die App manuell starten; alternativ stellst du `schedule` auf einen zeitnahen Termin. Setze `run_on_start` danach wieder auf `false`, wenn kein zusätzlicher Startlauf gewünscht ist.

Kontrolliere nach dem Lauf das App-**Log** und `status.json` im Zielverzeichnis. Importiere den Dump ausschließlich in eine frische, isolierte MariaDB-Instanz und vergleiche Tabellendefinitionen, Views, Zeilenzahlen und Inhalte. Erst danach legst du den endgültigen Zeitplan und die Aufbewahrung fest.

## Sicherungsumfang

Genau ein Datenbankkonto sichert Tabellendefinitionen, Views und Tabelleninhalte einschließlich der Home-Assistant-Historie. Ausgeschlossen sind nur SQL-Trigger, SQL-Prozeduren/-Funktionen und SQL-Event-Scheduler-Objekte; die HA-Tabellen `states` und `events` sind davon nicht betroffen.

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

## Start und Betrieb

Ein Supervisor-Start verwendet immer den Scheduler. `run_on_start: false` verhindert einen zusätzlichen Startlauf; der eingestellte Zeitplan bleibt aktiv. Die App protokolliert Status und Fehler in `status.json` im Zielverzeichnis. Ein Lauf gilt erst nach erfolgreicher gzip-, SHA-256- und Endprüfung als erfolgreich.

## Technische Referenz

Die folgenden Abschnitte beschreiben Alarmfelder, Sonderfälle und die externe Anbindung für Fehlersuche und fortgeschrittenen Betrieb. Für die Erstinstallation ist die Anleitung oben ausreichend.

### Lokale Alarmzustände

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

Die Vorlage liest nur die genannten JSON-Felder. Die Automation triggert ausschließlich auf das Attribut `alert_event_id`, nicht auf jeden Sensorabruf oder auf Änderungen von `alerts`:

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

`updated_at` ist kein Heartbeat. Eine externe Alarmschwelle muss aus Zeitplan, Dump-Dauer und Wiederholversuchen abgeleitet werden; ein hängender oder gestoppter Prozess benötigt einen unabhängigen Heartbeat beziehungsweise Prozessnachweis.

## Lizenz

Copyright 2026 susertux. Diese App steht unter [Apache License 2.0](https://github.com/susertux/ha-mariadb-backup/blob/main/LICENSE). Base-Image und installierte Pakete behalten ihre eigenen Lizenzen.

## Restore und Grenzen

Nur in eine frische, isolierte MariaDB-Instanz importieren. Manifest und Status vor dem Import prüfen; Definitionen, Views, Zeilenzahlen und Inhalte vergleichen. Ausgeschlossene SQL-Objekte sind nicht Bestandteil des Dumps.

`gzip` verschlüsselt nicht. Die App hat keine TLS-Optionen und setzt ein ausdrücklich vertrauenswürdiges internes Netz voraus. `--single-transaction --quick --skip-lock-tables` setzt geeignete transaktionale Tabellen, insbesondere InnoDB, und pausierte DDL voraus.

Supervisor-Backups können sensible App- und Supervisor-Metadaten enthalten. Archive müssen verschlüsselt und geschützt aufbewahrt werden; `backup_exclude` allein genügt nicht.
