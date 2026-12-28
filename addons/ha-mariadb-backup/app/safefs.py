"""Defensive Dateioperationen für ein privates Zielverzeichnis unter Linux.

Alle verändernden Operationen verwenden einen geöffneten Verzeichnis-Deskriptor
und ``O_NOFOLLOW``. Der lesbare ``path`` dient nur noch für Logs und Ergebnisse,
nicht für Dateioperationen.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


class SafePathError(RuntimeError):
    """Ein Pfad oder eine Datei erfüllt die Sicherheitsbedingungen nicht."""


def _validate_name(name: str) -> None:
    if not name or name in {".", ".."} or "/" in name or "\x00" in name:
        raise SafePathError(f"Ungültiger Dateiname: {name!r}")


class SafeDirectory:
    """Ein geöffnetes, eigentümergeprüftes Verzeichnis mit dirfd-Operationen."""

    def __init__(self, path: Path, descriptor: int):
        self.path = Path(path)
        self.fd = descriptor
        self.root_path: Path | None = None
        self.relative_path: Path | None = None
        self.root_info: os.stat_result | None = None
        self._closed = False

    @staticmethod
    def _check_owner(info: os.stat_result, description: str) -> None:
        if info.st_uid not in {0, os.geteuid()}:
            raise SafePathError(
                f"{description} gehört nicht root oder dem laufenden Benutzer (uid={info.st_uid})"
            )

    @classmethod
    def _check_ancestor(cls, info: os.stat_result, description: str) -> None:
        cls._check_owner(info, description)
        mode = stat.S_IMODE(info.st_mode)
        if not mode & 0o022:
            return
        # Root-eigene sticky Verzeichnisse wie /tmp sind als Ancestor
        # akzeptabel. Gruppen-Schreibrechte akzeptieren wir nur in der
        # Root-/EGID-Gruppe; andere schreibbare Ancestors sind nicht vertrauenswürdig.
        if info.st_uid == 0 and mode & stat.S_ISVTX:
            return
        if mode & 0o020 and not mode & 0o002 and info.st_gid in {0, os.getegid()}:
            return
        raise SafePathError(f"{description} ist für nicht vertraute Benutzer schreibbar")

    @staticmethod
    def _same_inode(left: os.stat_result, right: os.stat_result) -> bool:
        return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        create: bool = True,
        allow_root: bool = False,
        target_mode: int | None = None,
        allowed_root: Path | None = None,
        root_device: int | None = None,
        root_inode: int | None = None,
    ) -> "SafeDirectory":
        """Öffnet Wurzel und Ziel komponentenweise relativ zum Eltern-dirfd.

        Symlinks werden bei jedem Bestandteil abgelehnt. Die erwartete
        Wurzel-Identität wird per fstat verglichen. Ein abschließender
        logischer stat dient ausschließlich dazu, einen Rename-Austausch
        während des Walk zu erkennen; die eigentliche Operation bleibt dirfd-basiert.
        """
        candidate = Path(os.path.abspath(os.fspath(path)))
        if candidate == Path("/"):
            raise SafePathError("Das Wurzelverzeichnis ist kein Backup-Ziel")
        if (root_device is None) != (root_inode is None):
            raise SafePathError("Wurzel-Device und -Inode müssen gemeinsam angegeben werden")
        if allowed_root is None and (root_device is not None or root_inode is not None):
            raise SafePathError("Wurzel-Identität erfordert eine erlaubte Wurzel")

        root_candidate: Path | None = None
        relative = Path(".")
        root_component_count = 0
        if allowed_root is not None:
            root_candidate = Path(os.path.abspath(os.fspath(allowed_root)))
            try:
                relative = candidate.relative_to(root_candidate)
            except ValueError as error:
                raise SafePathError("Ziel liegt außerhalb der erlaubten Wurzel") from error
            if relative == Path(".") and not allow_root:
                raise SafePathError("Ziel darf nicht direkt der erlaubten Wurzel entsprechen")
            root_component_count = len(root_candidate.parts) - 1

        components = candidate.parts[1:]
        descriptor = os.open("/", os.O_RDONLY | _DIRECTORY | _NOFOLLOW)
        opened_root_info: os.stat_result | None = None
        try:
            initial_info = os.fstat(descriptor)
            if root_component_count == 0 and root_candidate is not None:
                cls._check_ancestor(initial_info, "Erlaubte Zielwurzel")
                opened_root_info = initial_info
                if root_device is not None and (
                    initial_info.st_dev != root_device or initial_info.st_ino != root_inode
                ):
                    raise SafePathError("Erlaubte Zielwurzel wurde ausgetauscht")
            elif root_candidate is None:
                cls._check_ancestor(initial_info, "Wurzelverzeichnis")

            for index, component in enumerate(components, start=1):
                if component in {"", ".", ".."}:
                    raise SafePathError(f"Ungültiger Pfadbestandteil: {component!r}")
                try:
                    next_descriptor = os.open(
                        component,
                        os.O_RDONLY | _DIRECTORY | _NOFOLLOW,
                        dir_fd=descriptor,
                    )
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(component, mode=0o750, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                    next_descriptor = os.open(
                        component,
                        os.O_RDONLY | _DIRECTORY | _NOFOLLOW,
                        dir_fd=descriptor,
                    )
                try:
                    next_info = os.fstat(next_descriptor)
                    is_target = index == len(components)
                    if not is_target:
                        cls._check_ancestor(next_info, f"Verzeichnis {component}")
                    if root_candidate is not None and index == root_component_count:
                        opened_root_info = next_info
                        if root_device is not None and (
                            next_info.st_dev != root_device
                            or next_info.st_ino != root_inode
                        ):
                            raise SafePathError("Erlaubte Zielwurzel wurde ausgetauscht")
                except Exception:
                    os.close(next_descriptor)
                    raise
                os.close(descriptor)
                descriptor = next_descriptor

            info = os.fstat(descriptor)
            if not stat.S_ISDIR(info.st_mode):
                raise SafePathError(f"Kein Verzeichnis: {candidate}")
            cls._check_owner(info, "Zielverzeichnis")
            if target_mode is not None:
                if stat.S_IMODE(info.st_mode) != target_mode:
                    raise SafePathError(
                        f"Zielverzeichnis muss genau Modus {target_mode:04o} haben: {candidate}"
                    )
            elif info.st_mode & 0o022:
                raise SafePathError(
                    f"Zielverzeichnis ist für Gruppe/andere schreibbar: {candidate}"
                )

            # Rename-Austausch während des Walk erkennen. Dies ersetzt nicht
            # die dirfd-Prüfung, sondern macht einen beobachteten Swap fail-closed.
            try:
                logical_target = os.stat(candidate, follow_symlinks=False)
                if root_candidate is not None:
                    logical_root = os.stat(root_candidate, follow_symlinks=False)
                    if opened_root_info is None or not cls._same_inode(
                        logical_root, opened_root_info
                    ):
                        raise SafePathError("Zielwurzel wurde während des Öffnens ausgetauscht")
            except SafePathError:
                raise
            except OSError as error:
                raise SafePathError("Zielpfad wurde während des Öffnens verändert") from error
            if not stat.S_ISDIR(logical_target.st_mode) or not cls._same_inode(
                logical_target, info
            ):
                raise SafePathError("Zielverzeichnis wurde während des Öffnens ausgetauscht")

            opened = cls(candidate, descriptor)
            opened.root_path = root_candidate
            opened.relative_path = relative
            opened.root_info = opened_root_info
            return opened
        except Exception:
            os.close(descriptor)
            raise

    def __enter__(self) -> "SafeDirectory":
        return self

    def __exit__(self, _type: object, _value: object, _traceback: object) -> None:
        self.close()

    def close(self) -> None:
        if not self._closed:
            os.close(self.fd)
            self._closed = True

    def _check_fd(self, descriptor: int, description: str = "Datei") -> os.stat_result:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise SafePathError(f"{description} ist keine reguläre Datei")
        self._check_owner(info, description)
        return info

    def open_file(self, name: str, flags: int, mode: int = 0o600) -> int:
        _validate_name(name)
        descriptor = os.open(name, flags | _NOFOLLOW, mode, dir_fd=self.fd)
        try:
            self._check_fd(descriptor, name)
        except Exception:
            os.close(descriptor)
            raise
        return descriptor

    def create_file(self, prefix: str, suffix: str) -> tuple[str, int]:
        for _attempt in range(100):
            name = f"{prefix}{secrets.token_hex(8)}{suffix}"
            try:
                descriptor = self.open_file(
                    name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
                )
                return name, descriptor
            except FileExistsError:
                continue
        raise SafePathError("Kein eindeutiger temporärer Dateiname verfügbar")

    def stat(self, name: str) -> os.stat_result:
        _validate_name(name)
        info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            raise SafePathError(f"Symlink ist nicht erlaubt: {name}")
        if not stat.S_ISREG(info.st_mode):
            raise SafePathError(f"Keine reguläre Datei: {name}")
        self._check_owner(info, name)
        return info

    def assert_same_file(self, name: str, descriptor: int) -> os.stat_result:
        path_info = self.stat(name)
        descriptor_info = self._check_fd(descriptor, name)
        if (path_info.st_dev, path_info.st_ino) != (
            descriptor_info.st_dev,
            descriptor_info.st_ino,
        ):
            raise SafePathError(f"Datei wurde während des Laufs ausgetauscht: {name}")
        return descriptor_info

    def unlink(
        self,
        name: str,
        *,
        expected: os.stat_result | None = None,
        missing_ok: bool = False,
    ) -> None:
        try:
            info = self.stat(name)
            if expected is not None and (info.st_dev, info.st_ino) != (
                expected.st_dev,
                expected.st_ino,
            ):
                raise SafePathError(f"Datei vor dem Löschen ausgetauscht: {name}")
            os.unlink(name, dir_fd=self.fd)
        except FileNotFoundError:
            if not missing_ok:
                raise

    def rename(self, source: str, target: str) -> None:
        _validate_name(source)
        _validate_name(target)
        os.rename(source, target, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def link(self, source: str, target: str) -> None:
        """Verknüpft atomar, ohne ein vorhandenes Ziel zu überschreiben."""
        _validate_name(source)
        _validate_name(target)
        os.link(
            source,
            target,
            src_dir_fd=self.fd,
            dst_dir_fd=self.fd,
            follow_symlinks=False,
        )

    def listdir(self) -> list[str]:
        return os.listdir(self.fd)

    def fsync(self) -> None:
        """Fehler werden bewusst weitergereicht, nicht als Erfolg versteckt."""
        os.fsync(self.fd)
