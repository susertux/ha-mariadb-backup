# Changelog

## 0.1.1 – unveröffentlichter Teststand, 2026-12-28

- Gültiger initialer `idle`-Status löst beim ersten Dump keine falsche Warnung mehr aus.
- Die Sekret-Redaktion beschränkt sich auf freie Status-Texte; technische Felder und Alert-Codes bleiben unverändert.
- Zwei Regressionstests ergänzt; 142 lokale Tests erfolgreich.

Die offenen Grenzen aus 0.1.0 und die fehlende Produktivfreigabe bleiben bestehen.

## 0.1.0 – unveröffentlichter Arbeitsstand, 2026-12-28

- Experimenteller Supervisor-Stand für zeitgesteuerte MariaDB-SQL-Dumps mit genau einem Datenbankkonto.
- `split-v2` mit Daten, Ausschlussvermerk und Manifest; Tabellen, Views und HA-Historie sind enthalten, SQL-Trigger, Routinen und SQL-Event-Scheduler-Objekte ausgeschlossen.
- Atomare Veröffentlichung, gzip-/SHA-256-Prüfung, Statusdatei, Lock, Retry, Scheduler und Retention.
- Lokale Alarmübergänge mit festen Detail-Codes, Deduplikation und manueller Post-Publish-Behandlung.
- Synthetische Core-Nachweise für HA-Transitionen, fehlende Statusdatei und terminbezogene externe Alarmgrenzfälle.
- Explizites OCI-Versionslabel, eigenes App-Logo und App-Icon ergänzt.
- Lizenz auf Apache-2.0 festgelegt; Copyright-Hinweis und Lizenztext ergänzt.
- Deutsche und englische Labels und Hilfetexte für alle Konfigurationsoptionen ergänzt.

### Weiter offene Grenzen

Keine Produktivfreigabe. TLS/Trusted-Network, manuelle UI-Funktionen, produktiver Heartbeat, externe verschlüsselte Kopie, HAOS-/PVE-Lifecycle/Rollback und Release-Registry sind noch nicht abgeschlossen. Die Lizenz ist als Apache-2.0 festgelegt; eine Veröffentlichung bleibt gesperrt.
