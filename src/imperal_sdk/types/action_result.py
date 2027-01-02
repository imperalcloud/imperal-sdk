"""ActionResult[T] — universal return type for @chat.function.

Supports both plain dict (backward compat) and Pydantic BaseModel (typed path).
Use factory methods .success() and .error() — do not construct directly.

IMPORTANT: `summary` is ALWAYS shown to the user in chat when the function is
called via DUI (ui.Call). Write clear, user-facing summaries.
For functions without summary, write/custom actions get generic "✓ done" feedback.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class ActionResult(Generic[T]):
    """Universal return type for @chat.function handlers.

    Generic over T (Pydantic BaseModel). When T is not specified,
    data is treated as plain dict for backward compatibility.

    Fields:
        status: "success" or "error"
        data: Response payload (dict or Pydantic model)
        summary: User-facing message shown in chat. ALWAYS displayed for DUI calls.
        error: Error message (only for status="error")
        retryable: If True, user can retry the action
        ui: Inline UINode tree for chat rendering (optional)
        refresh_panels: List of panel IDs to refresh after action (e.g. ["sidebar"]).
            If not set, ALL panels refresh. Set to specific IDs for targeted refresh.

    NOTE: Always use factory methods .success() / .error(), or pass all kwargs
    explicitly when constructing directly.
    """

    status: str
    data: T | dict = field(default_factory=dict)
    summary: str = ""
    error: str | None = None
    retryable: bool = False
    ui: Any | None = None
    refresh_panels: list[str] | None = None
    # Structured error code (platform taxonomy `imperal_sdk.chat.error_codes`
    # or an app-declared code, `^[A-Z][A-Z0-9_]{2,63}$`). Errors that reach
    # the user MUST carry a stable code; a code-less error is stamped
    # EXT_UNSTRUCTURED_ERROR by the kernel at the dispatch boundary.
    error_code: str = ""
    # Structured marker when resolution requires the human (not the model or
    # retries): ``{"what": str, "kind": "means" | "fact" | "decision"}``.
    # Auto-populated for codes in ``HUMAN_ACTION_ERROR_CODES``; extensions may
    # also set it explicitly with a more specific ``what``.
    needs_human: dict[str, str] | None = None
    # Unified Action Ledger & Time-Travel (Point 2: undo / diff / receipt)
    undo: Any | None = None
    diff: dict[str, Any] | None = None
    action_receipt: str | None = None

    def __post_init__(self) -> None:
        if self.needs_human is not None:
            from imperal_sdk.types.contracts import validate_needs_human

            self.needs_human = validate_needs_human(self.needs_human)
        elif (
            self.status == "error"
            and self.error_code
        ):
            from imperal_sdk.chat.error_codes import default_needs_human_for_code

            default_nh = default_needs_human_for_code(
                self.error_code,
                self.error if isinstance(self.error, str) else "",
            )
            if default_nh is not None:
                from imperal_sdk.types.contracts import validate_needs_human

                self.needs_human = validate_needs_human(default_nh)

    @staticmethod
    def morph(
        state: Any,
        data: T | dict | None = None,
        summary: str = "",
        *,
        refresh_panels: list[str] | None = None,
        undo: Any | None = None,
        diff: dict[str, Any] | None = None,
        action_receipt: str | None = None,
    ) -> ActionResult:
        """Create an ActionResult carrying a structured surface state payload.

        Prefer :class:`imperal_sdk.views.ViewSpec` + ``@ext.command`` for new
        extensions; kept for backward compatibility with structured ``ui`` payloads.
        """
        summ = summary or getattr(state, "summary", "") or "Intent state updated."
        return ActionResult(
            status="success",
            data=data or {},
            summary=summ,
            ui=state,
            refresh_panels=refresh_panels,
            undo=undo,
            diff=diff,
            action_receipt=action_receipt,
        )

    @staticmethod
    def success(
        data: T | dict,
        summary: str,
        *,
        ui: Any | None = None,
        refresh_panels: list[str] | None = None,
        undo: Any | None = None,
        diff: dict[str, Any] | None = None,
        action_receipt: str | None = None,
    ) -> ActionResult[T]:
        """Create a success result.

        Args:
            data: Response payload.
            summary: User-facing message. ALWAYS shown in chat for DUI calls.
                Write clear, actionable summaries.
            ui: Optional inline UINode for rich chat rendering.
            refresh_panels: Optional list of panel IDs to refresh (e.g. ["sidebar"]).
                If None, all panels refresh. If empty list [], no panels refresh.
            undo: Optional UIAction or inverse call for Time-Travel rollback (Cmd+Z).
            diff: Optional state transition dictionary {"field": (old_val, new_val)}.
            action_receipt: Optional unique cryptographic receipt hash for ledger.
        """
        return ActionResult(
            status="success", data=data, summary=summary,
            error=None, retryable=False, ui=ui,
            refresh_panels=refresh_panels,
            undo=undo, diff=diff, action_receipt=action_receipt,
        )

    @staticmethod
    def error(
        error: str,
        retryable: bool = False,
        *,
        code: str = "",
        needs_human: dict[str, str] | None = None,
    ) -> ActionResult:
        """Create an error result.

        Args:
            error: Human-readable error message (prose — the narrator's raw
                material; never fold the code into it).
            retryable: If True, the user can retry the action.
            code: Structured error code — a platform taxonomy code
                (``imperal_sdk.chat.error_codes``) or an app-declared code
                matching ``^[A-Z][A-Z0-9_]{2,63}$``. Always pass one: it is
                what the platform taxonomy, self-diagnosis and honest
                narration key on. A code-less error is stamped
                ``EXT_UNSTRUCTURED_ERROR`` by the kernel.
            needs_human: Optional structured marker
                ``{"what": str, "kind": "means" | "fact" | "decision"}``
                when only the human can resolve the error. When omitted,
                automatically populated for error codes in
                ``HUMAN_ACTION_ERROR_CODES`` (e.g. ``PERMISSION_DENIED``,
                ``AUTH_EXPIRED``, ``MFA_REQUIRED``, ``CONSENT_REQUIRED``,
                ``PAYMENT_REQUIRED``).
        """
        return ActionResult(
            status="error",
            data={},
            summary="",
            error=error,
            retryable=retryable,
            error_code=str(code or ""),
            needs_human=needs_human,
        )

    def to_dict(self) -> dict:
        """Serialize to dict. Pydantic models are converted via model_dump()."""
        d: dict = {"status": self.status, "summary": self.summary}
        if isinstance(self.data, BaseModel):
            d["data"] = self.data.model_dump()
        else:
            d["data"] = self.data
        # Guard: error might be the staticmethod if constructed without explicit error=
        err = self.error
        if err is not None and isinstance(err, str):
            d["error"] = err
        ec = getattr(self, "error_code", "")
        if ec and isinstance(ec, str):
            d["error_code"] = ec
        nh = getattr(self, "needs_human", None)
        if nh is not None:
            from imperal_sdk.types.contracts import validate_needs_human

            d["needs_human"] = validate_needs_human(nh)
        if self.retryable:
            d["retryable"] = self.retryable
        if self.ui is not None:
            d["ui"] = self.ui.to_dict() if hasattr(self.ui, 'to_dict') else self.ui
        if self.refresh_panels is not None:
            d["refresh_panels"] = self.refresh_panels
        if self.undo is not None:
            d["undo"] = self.undo.to_dict() if hasattr(self.undo, "to_dict") else self.undo
        if self.diff is not None:
            d["diff"] = self.diff
        if self.action_receipt is not None:
            d["action_receipt"] = self.action_receipt
        return d

    @staticmethod
    def from_dict(d: dict) -> ActionResult:
        """Deserialize from a wire dict without throwing on kernel metadata or bad shapes.

        Kernel boundaries stamp ``needs_human`` with authoritative metadata
        (``source``, ``trusted``). ``from_dict`` extracts the canonical
        ``{"what", "kind"}`` pair and turns malformed ``needs_human`` values
        into ``None`` instead of raising ``ValidationError``. Strict validation
        remains enforced on creation (``ActionResult(...)``, ``.error()``) and
        emission (``.to_dict()``).
        """
        from collections.abc import Mapping

        if not isinstance(d, Mapping):
            return ActionResult(status="error", error="Invalid ActionResult payload")

        raw_nh = d.get("needs_human", None)
        if raw_nh is not None:
            from imperal_sdk.types.contracts import parse_needs_human_wire

            parsed_nh: dict[str, str] | None = parse_needs_human_wire(raw_nh)
        else:
            parsed_nh = None

        res = ActionResult(
            status=d.get("status", "error"),
            data=d.get("data", {}),
            summary=d.get("summary", ""),
            error=d.get("error", None),
            retryable=d.get("retryable", False),
            refresh_panels=d.get("refresh_panels", None),
            error_code=str(d.get("error_code", "") or ""),
            needs_human=parsed_nh,
        )
        # If an explicit needs_human was present on the wire but malformed,
        # keep it None rather than silently re-synthesizing from error_code.
        if raw_nh is not None and parsed_nh is None:
            res.needs_human = None
        return res

    def validate_against(self, model_class):
        """Validate ``self.data`` against a Pydantic ``BaseModel`` class.

        Federal contract: I-SDK-RETURN-DATA-VALIDATED-AT-EMIT.

        Used by the platform dispatch boundary when
        ``FunctionDef._return_model`` is declared. Extension authors can
        also call this explicitly for early type assurance.

        Behavior:
          - If ``self.data`` is already an instance of ``model_class`` →
            return ``self`` (no-op, already validated by Pydantic construction).
          - If ``self.data`` is a dict → attempt
            ``model_class.model_validate(data)``. On mismatch, logs a
            structured warning with offending fields and returns ``self``
            unmodified (warn-only in v5.0.1; hard fail post-soak).
          - On any other type or validation error → returns ``self`` unmodified.

        Contract: the platform cross-references ``model_class`` fields
        against ``$REF`` paths in chain steps; mismatches between declared
        ``model_class`` and actual emitted data ARE bugs. This helper
        surfaces them.
        """
        if self.data is None:
            return self
        if isinstance(self.data, model_class):
            return self
        if isinstance(self.data, dict):
            try:
                model_class.model_validate(self.data)
            except Exception as _err:
                import logging as _logging
                _logging.getLogger("imperal_sdk.action_result").warning(
                    "data_model mismatch model=%s offending_fields=%s",
                    getattr(model_class, "__name__", "?"), str(_err)[:300],
                )
        return self
