"""ANSL cyclic-push (RF=<ms> + POBJ_EVENT_DATA) subscription channel for PVI Trace.

Maintains an isolated namespace of temporary ``RF > 0`` PVI Variable handles
strictly separated from normal on-demand ``RF = 0`` handles.  Incoming
``POBJ_EVENT_DATA`` callbacks update an O(1) in-memory snapshot array, and
``close()`` guarantees every temporary link is unlinked via ``kill()`` /
``PviXUnlink`` even if individual handles fail or the target disconnects.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Callable

from .models import VariableRef
from .values import json_safe

LOG = logging.getLogger(__name__)


def _fast_json_safe(raw_value: Any) -> Any:
    if isinstance(raw_value, (int, float, bool, str)) or raw_value is None:
        return raw_value
    return json_safe(raw_value)


class CyclicSubscription:
    """Isolated set of ``RF > 0`` PVI variable subscriptions with O(1) snapshots."""

    def __init__(
        self,
        *,
        refs: list[VariableRef],
        interval_ms: int,
        subscription_id: str | None = None,
    ) -> None:
        self.subscription_id = subscription_id or f"csub-{uuid.uuid4().hex[:10]}"
        self.refs = list(refs)
        self.interval_ms = max(1, int(interval_ms))
        self._variables: list[Any | None] = [None] * len(self.refs)
        self._values: list[Any] = [None] * len(self.refs)
        self._errors: list[str | None] = [None] * len(self.refs)
        self._has_value: list[bool] = [False] * len(self.refs)
        self._event_updates_received: int = 0
        self._last_update_monotonic: float | None = None
        self._closed: bool = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active_links(self) -> int:
        return sum(1 for var in self._variables if var is not None)

    @property
    def event_updates_received(self) -> int:
        return self._event_updates_received

    def start(
        self,
        *,
        parent_resolver: Callable[[VariableRef], Any],
        variable_factory: Callable[..., Any],
        pump_fn: Callable[[float], None],
        link_wait_s: float,
        initial_values: dict[tuple[str, str | None, str], Any] | None = None,
    ) -> dict[str, Any]:
        """Create isolated ``RF=interval_ms`` variables and bind data callbacks."""
        if self._closed:
            raise RuntimeError(f"CyclicSubscription {self.subscription_id!r} is already closed")

        created_any = False
        for idx, ref in enumerate(self.refs):
            ref.validate()
            try:
                parent = parent_resolver(ref)
                # Use a unique PVI object name in an isolated namespace while
                # binding CD=ref.name to the actual PLC variable path.
                pvi_obj_name = f"__tr_{self.subscription_id}_{idx}"
                var = variable_factory(parent, pvi_obj_name, CD=ref.name, RF=self.interval_ms)
                self._bind_callbacks(idx, var)
                self._variables[idx] = var
                created_any = True
                if initial_values and ref.key in initial_values:
                    self._values[idx] = _fast_json_safe(initial_values[ref.key])
                    self._has_value[idx] = True
            except Exception as exc:
                self._errors[idx] = str(exc)

        if created_any and link_wait_s > 0:
            pump_fn(link_wait_s)

        return {
            "ok": True,
            "subscription_id": self.subscription_id,
            "interval_ms": self.interval_ms,
            "requested_variables": len(self.refs),
            "active_links": self.active_links,
            "event_updates_received": self._event_updates_received,
        }

    def _bind_callbacks(self, index: int, variable: Any) -> None:
        def _on_value(value: Any) -> None:
            if self._closed:
                return
            self._values[index] = _fast_json_safe(value)
            self._errors[index] = None
            self._has_value[index] = True
            self._event_updates_received += 1
            self._last_update_monotonic = time.monotonic()

        def _on_error(error_code: int) -> None:
            if self._closed:
                return
            code = int(error_code)
            if code == 0:
                self._errors[index] = None
            else:
                self._errors[index] = f"Pvi-Error {code}"

        variable.valueChanged = _on_value
        variable.errorChanged = _on_error

    def snapshot(self) -> dict[str, Any]:
        """Return an O(1) copy of the latest pushed values and per-variable errors."""
        if self._closed:
            raise RuntimeError(f"CyclicSubscription {self.subscription_id!r} is closed")
        values: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        for idx, ref in enumerate(self.refs):
            err = self._errors[idx]
            if err is not None:
                errors[ref.canonical] = err
            else:
                values[ref.canonical] = {"value": self._values[idx]}
        return {
            "ok": not errors,
            "subscription_id": self.subscription_id,
            "values": values,
            "errors": errors,
            "event_updates_received": self._event_updates_received,
            "last_update_monotonic": self._last_update_monotonic,
            "active_links": self.active_links,
        }

    def close(self) -> dict[str, Any]:
        """Idempotently unlink every temporary ``RF > 0`` handle."""
        if self._closed:
            return {
                "ok": True,
                "subscription_id": self.subscription_id,
                "unlinked_count": 0,
                "failed_unlink_count": 0,
                "remaining_links": 0,
                "event_updates_received": self._event_updates_received,
            }
        self._closed = True
        unlinked = 0
        failed = 0
        for idx, var in enumerate(self._variables):
            if var is None:
                continue
            self._variables[idx] = None
            try:
                if hasattr(var, "kill"):
                    var.kill()
                unlinked += 1
            except Exception:
                failed += 1
                LOG.debug(
                    "Failed to unlink cyclic trace variable %s (sub=%s)",
                    self.refs[idx].canonical,
                    self.subscription_id,
                    exc_info=True,
                )
        return {
            "ok": True,
            "subscription_id": self.subscription_id,
            "unlinked_count": unlinked,
            "failed_unlink_count": failed,
            "remaining_links": self.active_links,
            "event_updates_received": self._event_updates_received,
        }
