from __future__ import annotations

import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .redaction import redact_value
from .safefs import SafeDirectory
from .status import StatusStore

LOG = logging.getLogger(__name__)

BACKUP_FAILURE = "backup_failure"
MISSED_RUN = "missed_run"
POST_PUBLISH = "post_publish"
DEFAULT_GRACE_SECONDS = 900

DETAIL_BACKUP_ERROR = "backup_error"
DETAIL_BACKUP_WARNING = "backup_warning"
DETAIL_STATUS_WARNING = "status_warning"
DETAIL_SCHEDULER_ERROR = "scheduler_error"
DETAIL_MANUAL_REVIEW = "manual_review_required"
DETAIL_MISSED_RUN = "missed_run"
DETAIL_BACKUP_RECOVERED = "backup_recovered"
DETAIL_SCHEDULE_RECOVERED = "schedule_recovered"

_ALLOWED_DETAILS = frozenset(
    {
        DETAIL_BACKUP_ERROR,
        DETAIL_BACKUP_WARNING,
        DETAIL_STATUS_WARNING,
        DETAIL_SCHEDULER_ERROR,
        DETAIL_MANUAL_REVIEW,
        DETAIL_MISSED_RUN,
        DETAIL_BACKUP_RECOVERED,
        DETAIL_SCHEDULE_RECOVERED,
    }
)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _utc(value).isoformat()


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Alert-Zeitstempel ohne Zeitzone")
    return _utc(parsed)


def clean_detail(value: object) -> str:
    """Akzeptiert ausschließlich feste, nicht sensible Detail-Codes."""
    code = str(value)
    if code not in _ALLOWED_DETAILS:
        raise ValueError("Unbekannter Alert-Detailcode")
    return code


def capture_alert_state(previous: Mapping[str, Any]) -> dict[str, Any]:
    """Kopiert ausschließlich alertrelevante Felder aus einem Status."""
    return {
        "alerts": deepcopy(previous.get("alerts", {})),
        "resolutions": deepcopy(previous.get("resolutions", {})),
        "next_scheduled_for": previous.get("next_scheduled_for", ""),
        "last_scheduled_completion": previous.get("last_scheduled_completion", ""),
        "alert_event_id": previous.get("alert_event_id", 0),
        "alert_event": deepcopy(previous.get("alert_event", {})),
    }


def backup_result_successful(result: Any) -> bool:
    """Nur ein warnfreier, geschriebener und fsyncter Lauf ist Recovery."""
    return bool(
        result is not None
        and not result.warnings
        and result.status_written
        and result.durability == "fsynced"
    )


def _set_event(
    payload: dict[str, Any],
    *,
    kind: str,
    transition: str,
    since: str,
    timestamp: datetime,
    detail: str,
) -> None:
    event_id = int(payload.get("alert_event_id", 0)) + 1
    payload["alert_event_id"] = event_id
    payload["alert_event"] = {
        "id": event_id,
        "type": transition,
        "kind": kind,
        "since": since,
        "timestamp": _iso(timestamp),
        "detail": clean_detail(detail),
    }


def activate_alert(
    payload: dict[str, Any],
    kind: str,
    timestamp: datetime,
    detail: str,
    *,
    since: datetime | None = None,
) -> bool:
    """Aktiviert genau einmal je Vorfall; Wiederholungen bleiben unverändert."""
    alerts = payload.setdefault("alerts", {})
    if kind in alerts:
        return False
    incident_since = _iso(since or timestamp)
    alerts[kind] = {"since": incident_since, "detail": clean_detail(detail)}
    _set_event(
        payload,
        kind=kind,
        transition="activated",
        since=incident_since,
        timestamp=timestamp,
        detail=detail,
    )
    return True


def resolve_alert(
    payload: dict[str, Any],
    kind: str,
    timestamp: datetime,
    detail: str,
) -> bool:
    """Bewegt einen aktiven Vorfall genau einmal in die Recovery-Historie."""
    alerts = payload.setdefault("alerts", {})
    if kind not in alerts:
        return False
    incident = alerts.pop(kind)
    resolved_at = _iso(timestamp)
    payload.setdefault("resolutions", {})[kind] = {
        "since": incident["since"],
        "resolved_at": resolved_at,
        "detail": clean_detail(detail),
    }
    _set_event(
        payload,
        kind=kind,
        transition="resolved",
        since=incident["since"],
        timestamp=timestamp,
        detail=detail,
    )
    return True


def _update(
    directory: SafeDirectory,
    secrets: tuple[str | None, ...],
    mutator: Callable[[dict[str, Any]], None],
    *,
    create: bool = False,
) -> bool:
    """Best-effort-Update; ein Alertfehler verändert nie das Backup-Ergebnis."""
    try:
        read = StatusStore(directory).read_with_state()
        if not read.present:
            if not create:
                return False
            payload = {"state": "idle", **capture_alert_state({})}
        elif not read.usable:
            raise ValueError("Kein verwertbarer Status für Alert-Aktualisierung")
        else:
            payload = dict(read.value)
        before = capture_alert_state(payload)
        before_event_id = payload.get("alert_event_id", 0)
        mutator(payload)
        if capture_alert_state(payload) == before:
            return False
        StatusStore(directory).write(redact_value(payload, secrets))
        if payload.get("alert_event_id", 0) != before_event_id:
            event = payload["alert_event"]
            if event["type"] == "activated":
                LOG.error("Alarm %s aktiviert: %s", event["kind"], event["detail"])
            else:
                LOG.info("Alarm %s behoben: %s", event["kind"], event["detail"])
        return True
    except Exception:
        LOG.warning("Alert-Status nicht aktualisiert: alert_status_error")
        return False


def record_backup_outcome(
    directory: SafeDirectory,
    previous_state: Mapping[str, Any],
    secrets: tuple[str | None, ...],
    *,
    result: Any = None,
    error: BaseException | None = None,
    now: datetime | None = None,
    kind: str = BACKUP_FAILURE,
    detail_code: str | None = None,
) -> bool:
    """Verknüpft genau ein Backup-Ergebnis mit Failure oder Recovery."""
    previous = capture_alert_state(previous_state)
    timestamp = (
        result.finished_at
        if result is not None
        else now or datetime.now(timezone.utc)
    )

    def mutate(payload: dict[str, Any]) -> None:
        # Der Erfolgspfad schreibt eine neue Statusmappe. Die alten Alertfelder
        # werden deshalb aus dem Stand vor dem Lauf wieder eingesetzt.
        for key in ("alerts", "resolutions", "alert_event_id", "alert_event"):
            payload[key] = deepcopy(previous[key])
        if error is not None:
            code = detail_code or (
                DETAIL_MANUAL_REVIEW if kind == POST_PUBLISH else DETAIL_BACKUP_ERROR
            )
            activate_alert(payload, kind, timestamp, code)
            return
        if not backup_result_successful(result):
            if result is not None and not result.status_written:
                activate_alert(
                    payload, POST_PUBLISH, timestamp, DETAIL_STATUS_WARNING
                )
            elif result is not None and result.durability != "fsynced":
                activate_alert(
                    payload, POST_PUBLISH, timestamp, DETAIL_MANUAL_REVIEW
                )
            else:
                code = (
                    DETAIL_BACKUP_WARNING
                    if result is not None and result.warnings
                    else DETAIL_STATUS_WARNING
                )
                activate_alert(payload, BACKUP_FAILURE, timestamp, code)
            return
        # Post-Publish bleibt bewusst aktiv und erfordert manuelle Prüfung.
        resolve_alert(payload, BACKUP_FAILURE, timestamp, DETAIL_BACKUP_RECOVERED)

    return _update(directory, secrets, mutate)


def evaluate_missed_run(
    directory: SafeDirectory,
    secrets: tuple[str | None, ...],
    now: datetime,
    *,
    grace_seconds: int = DEFAULT_GRACE_SECONDS,
) -> bool:
    """Meldet einen gespeicherten überfälligen Termin ohne Nachhol-Dump."""
    grace = max(0, int(grace_seconds))

    def mutate(payload: dict[str, Any]) -> None:
        scheduled_raw = payload.get("next_scheduled_for", "")
        completed_raw = payload.get("last_scheduled_completion", "")
        if not scheduled_raw or completed_raw == scheduled_raw:
            return
        scheduled = _parse_iso(scheduled_raw)
        if _utc(now) <= scheduled + timedelta(seconds=grace):
            return
        activate_alert(
            payload,
            MISSED_RUN,
            now,
            DETAIL_MISSED_RUN,
            since=scheduled,
        )

    return _update(directory, secrets, mutate)


def record_schedule(
    directory: SafeDirectory,
    secrets: tuple[str | None, ...],
    next_run: datetime,
) -> bool:
    """Speichert den nächsten Termin für eine spätere Downtime-Prüfung."""
    scheduled = _iso(next_run)

    def mutate(payload: dict[str, Any]) -> None:
        payload["next_scheduled_for"] = scheduled

    return _update(directory, secrets, mutate, create=True)


def record_scheduled_result(
    directory: SafeDirectory,
    secrets: tuple[str | None, ...],
    scheduled_for: datetime,
    result: Any,
) -> bool:
    """Quittiert einen Termin und löst Missing-Alerts nur bei echtem Erfolg."""
    completed = _iso(scheduled_for)

    def mutate(payload: dict[str, Any]) -> None:
        payload["last_scheduled_completion"] = completed
        if backup_result_successful(result):
            resolve_alert(
                payload,
                MISSED_RUN,
                result.finished_at,
                DETAIL_SCHEDULE_RECOVERED,
            )

    return _update(directory, secrets, mutate)
