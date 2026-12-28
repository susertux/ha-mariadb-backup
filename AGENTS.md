# Projektanweisungen für Coding-Agenten

## Projektstruktur

- Supervisor-App und Konfiguration: `addons/ha-mariadb-backup/`
- Anwendungscode: `addons/ha-mariadb-backup/app/`
- Tests: `tests/`
- Beispiele: `examples/`

## Prüfung

Von der Repository-Wurzel ausführen:

```sh
sh scripts/check.sh
git diff --check
```

`check.sh` prüft Shell-, JSON-/YAML-Syntax, Python-Kompilierung und Unit-Tests. Bei Dokumentationsänderungen zusätzlich lokale Links und Code-Fences prüfen.

Vor jedem Push sind Working Tree und Git-History des exakten Kandidaten mit **gitleaks** und **Trufflehog** zu prüfen. Trufflehog ohne Online-Verifikation und ohne Update-Check verwenden; Scanner-Berichte und mögliche Fundwerte nicht veröffentlichen.

## Secrets und externe Systeme

- Niemals Passwörter, Tokens, CNF-Dateien, SQL-Dumps, produktive Logs oder andere Geheimnisse committen.
- `intern/` bleibt lokal. Dateien ausdrücklich auswählen, nicht pauschal mit `git add .` arbeiten.
- Produktive oder andere externe Systeme nur nach ausdrücklicher Freigabe für Ziel und Einzelschritt kontaktieren oder verändern.
- Pushes, Tags, Releases, Registry- und App-Store-Änderungen nur nach ausdrücklicher Freigabe für den geprüften Kandidaten und das Ziel.

Sicherheitsmeldungen werden in [SECURITY.md](SECURITY.md) beschrieben.

## Commits

- Sachliche, neutrale Commit-Messages ohne KI-Kennzeichnung oder `Co-Authored-By`-Trailer.
- Bestehende Git-History nicht umschreiben.
