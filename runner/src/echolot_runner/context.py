"""``ctx``: what a script's ``setup`` and ``process`` receive (docs/PLAN.md 7.1), and the
``ServiceError`` a script may catch. Standard library only: with declarations.py
(``ctx.provenance``) this module is all of the runner a script's worker process loads besides
worker.py and protocol.py (docs/DECISIONS.md 2026-11-24)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from echolot_runner.declarations import Provenance

_script_log = logging.getLogger("echolot_runner.script")


class ServiceError(Exception):
    """A service call failed after its retries."""

    def __init__(self, service: str, status: int | None, message: str) -> None:
        self.service = service
        self.status = status
        self.message = message
        where = f"{status} from {service}" if status is not None else f"{service} unreachable"
        super().__init__(f"{where}: {message}" if message else where)


@dataclass(frozen=True)
class InputFile:
    """The file the run's records come from, as the app knows it (``ctx.input_file``)."""

    name: str
    sha256: str | None = None
    format: str | None = None

    @classmethod
    def from_dict(cls, raw: object) -> InputFile | None:
        if not isinstance(raw, dict) or not raw.get("name"):
            return None
        return cls(
            name=str(raw["name"]),
            sha256=str(raw["sha256"]) if raw.get("sha256") else None,
            format=str(raw["format"]) if raw.get("format") else None,
        )


class Client(Protocol):
    def get(self, path: str, params: dict[str, Any] | None = None) -> Any: ...

    def post(self, path: str, json: Any = None, params: dict[str, Any] | None = None) -> Any: ...


class Context:
    def __init__(
        self,
        clients: Mapping[str, Client],
        params: dict[str, Any],
        log: Callable[[str], None] | None = None,
        input_file: InputFile | None = None,
    ) -> None:
        self._clients = clients
        self._log = log or _script_log.info
        self.params = params  # the run's script_params
        self.input_file = input_file  # the records' file; None if the app did not name it
        self.ServiceError = ServiceError  # so a script can catch it without importing
        self.provenance = Provenance()

    def service(self, name: str) -> Client:
        client = self._clients.get(name)
        if client is None:
            allowed = ", ".join(sorted(self._clients)) or "none"
            raise ServiceError(name, None, f"not one of this run's services ({allowed})")
        return client

    def log(self, message: object) -> None:
        self._log(str(message))
