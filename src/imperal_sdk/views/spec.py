# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
"""Canonical Zero-Worker Declarative UI & Command contracts (ViewSpec v1).

Extensions declare *what* to display (``ViewSpec``) and *what* mutations exist
(``@ext.command`` -> ``CommandResult``) as pure JSON-serialisable contracts in
``imperal.json``. The host (Panel, Webbee Terminal, Telegram) fetches data
directly from Gateway Store/Signals and renders natively without invoking a
Python worker process to build UI trees.
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from imperal_sdk.types.contributions import ALLOWED_PANEL_SLOTS
from imperal_sdk.ui.base import (
    SAFE_CSS_LENGTH_PATTERN,
    validate_safe_css_length,
    validate_safe_url,
)

ViewLayout = Literal[
    "list", "detail", "table", "form", "dashboard", "markdown", "timeline", "empty"
]
ViewSourceKind = Literal[
    "store", "query", "command", "static", "signal", "secret_status"
]
ViewColumnKind = Literal[
    "text", "number", "badge", "date", "link", "code", "boolean", "currency"
]
ViewFieldKind = Literal[
    "text", "textarea", "number", "select", "checkbox", "toggle",
    "date", "secret", "file_ref", "email", "url",
]
ViewBlockKind = Literal[
    "markdown", "table", "list", "form", "metrics", "kv", "timeline", "empty"
]
ViewPriority = Literal["critical", "normal", "deferred"]
ViewSkeletonVariant = Literal[
    "auto", "list", "table", "form", "metrics", "kv", "markdown", "timeline", "card"
]
ViewActionVariant = Literal["primary", "secondary", "ghost", "danger"]
ViewActionScope = Literal["global", "row", "selection"]
ViewRefreshMode = Literal["manual", "on_signal", "on_command", "interval"]
CommandActionType = Literal["read", "write", "destructive"]

VIEW_PRIORITIES: tuple[str, ...] = ("critical", "normal", "deferred")
VIEW_SKELETON_VARIANTS: tuple[str, ...] = (
    "auto", "list", "table", "form", "metrics", "kv", "markdown", "timeline", "card"
)

_ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
_CMD_NAME_PATTERN = r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$"


class ViewSkeletonHint(BaseModel):
    """Structural skeleton hint for instant 0ms rendering before data hydration."""

    model_config = ConfigDict(extra="forbid")

    variant: ViewSkeletonVariant = "auto"
    rows: Optional[int] = Field(default=None, ge=1, le=20)
    columns: Optional[int] = Field(default=None, ge=1, le=8)
    height: Optional[str] = Field(
        default=None,
        max_length=24,
        pattern=SAFE_CSS_LENGTH_PATTERN,
    )

    @field_validator("height", mode="before")
    @classmethod
    def _validate_height(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        return validate_safe_css_length(v, field="ViewSkeletonHint.height")


class ViewSource(BaseModel):
    """Declarative data binding for a zero-worker view or block."""

    model_config = ConfigDict(extra="forbid")

    kind: ViewSourceKind
    collection: Optional[str] = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    command: Optional[str] = Field(default=None, pattern=_CMD_NAME_PATTERN)
    signal_key: Optional[str] = Field(default=None, min_length=1, max_length=128)
    filters: Dict[str, Any] = Field(default_factory=dict)
    sort: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1, le=500)
    data: Optional[Any] = None

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> "ViewSource":
        if self.kind == "store" and not self.collection:
            raise ValueError("ViewSource(kind='store') requires 'collection'")
        if self.kind == "command" and not self.command:
            raise ValueError("ViewSource(kind='command') requires 'command'")
        if self.kind == "signal" and not self.signal_key:
            raise ValueError("ViewSource(kind='signal') requires 'signal_key'")
        return self


class ViewColumn(BaseModel):
    """Column specification for table/list zero-worker views."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=80)
    kind: ViewColumnKind = "text"
    width: Optional[str] = None
    sortable: bool = False
    align: Literal["left", "center", "right"] = "left"


class ViewField(BaseModel):
    """Input/display field specification for form and detail views."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=80)
    kind: ViewFieldKind = "text"
    required: bool = False
    placeholder: str = ""
    description: str = ""
    default: Any = None
    options: List[Dict[str, Any]] = Field(default_factory=list)
    readonly: bool = False


class ViewAction(BaseModel):
    """Declarative action binding a UI trigger to a command or navigation."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern=_ID_PATTERN)
    label: str = Field(..., min_length=1, max_length=64)
    command: Optional[str] = Field(default=None, pattern=_CMD_NAME_PATTERN)
    navigate: Optional[str] = Field(default=None, min_length=1, max_length=512)
    params: Dict[str, Any] = Field(default_factory=dict)
    variant: ViewActionVariant = "secondary"
    icon: Optional[str] = None
    shortcut: Optional[str] = Field(default=None, max_length=24)
    confirm: Optional[str] = Field(default=None, max_length=240)
    destructive: bool = False
    scope: ViewActionScope = "global"

    @model_validator(mode="after")
    def _validate_target(self) -> "ViewAction":
        if not self.command and not self.navigate:
            raise ValueError("ViewAction requires at least one of 'command' or 'navigate'")
        if self.navigate and ("://" in self.navigate or ":" in self.navigate or self.navigate.startswith("/")):
            validate_safe_url(
                self.navigate,
                field="ViewAction.navigate",
                allow_mailto=True,
                allow_internal_path=True,
            )
        return self


class ViewBlock(BaseModel):
    """Composable section inside a multi-block ``ViewSpec``."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern=_ID_PATTERN)
    kind: ViewBlockKind
    title: Optional[str] = None
    source: Optional[ViewSource] = None
    columns: List[ViewColumn] = Field(default_factory=list)
    fields: List[ViewField] = Field(default_factory=list)
    actions: List[ViewAction] = Field(default_factory=list)
    template: Optional[str] = None
    empty_text: Optional[str] = None
    priority: ViewPriority = "normal"
    skeleton: Optional[ViewSkeletonHint] = None


class ViewSpec(BaseModel):
    """Canonical Zero-Worker View contract (emitted into ``imperal.json``)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    view_id: str = Field(..., pattern=_ID_PATTERN)
    title: str = Field(..., min_length=1, max_length=120)
    subtitle: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=300)
    slot: str = "center"
    icon: Optional[str] = None
    layout: ViewLayout = "list"
    source: Optional[ViewSource] = None
    columns: List[ViewColumn] = Field(default_factory=list)
    fields: List[ViewField] = Field(default_factory=list)
    actions: List[ViewAction] = Field(default_factory=list)
    blocks: List[ViewBlock] = Field(default_factory=list)
    refresh: ViewRefreshMode = "manual"
    refresh_signals: List[str] = Field(default_factory=list)
    refresh_interval_sec: Optional[int] = Field(default=None, ge=5, le=3600)
    empty_state: Optional[str] = Field(default=None, max_length=240)
    max_lines: Optional[int] = Field(default=None, ge=1, le=500)
    center_overlay: bool = False
    default_width: Optional[int] = Field(default=None, ge=160, le=2400)
    min_width: Optional[int] = Field(default=None, ge=120, le=2400)
    max_width: Optional[int] = Field(default=None, ge=160, le=3840)
    priority: ViewPriority = "normal"
    skeleton: Optional[ViewSkeletonHint] = None

    @field_validator("slot")
    @classmethod
    def _validate_slot(cls, v: str) -> str:
        if v not in ALLOWED_PANEL_SLOTS:
            raise ValueError(
                f"ViewSpec slot '{v}' must be one of {sorted(ALLOWED_PANEL_SLOTS)}"
            )
        return v

    def to_manifest(self) -> Dict[str, Any]:
        """Serialize to canonical manifest JSON dict (omitting None values)."""
        return self.model_dump(mode="json", exclude_none=True)


class CommandDecl(BaseModel):
    """Manifest declaration for a typed zero-worker ``@ext.command``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., pattern=_CMD_NAME_PATTERN)
    title: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    action_type: CommandActionType = "write"
    confirm: Optional[str] = Field(default=None, max_length=240)
    shortcut: Optional[str] = Field(default=None, max_length=24)
    scopes: List[str] = Field(default_factory=list)
    params_schema: Optional[Dict[str, Any]] = None
    refresh_views: List[str] = Field(default_factory=list)
    emit_signals: List[str] = Field(default_factory=list)
    idempotent: bool = False

    def to_manifest(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class CommandResult(BaseModel):
    """Structured result returned by ``@ext.command`` handlers.

    Carries data, human text receipt, and declarative client effects
    (refreshing views, navigation, signals, FileRefs) without shipping UI trees.
    """

    model_config = ConfigDict(extra="forbid")

    ok: bool = True
    message: str = ""
    data: Optional[Any] = None
    error: Optional[str] = None
    refresh_views: List[str] = Field(default_factory=list)
    navigate_to: Optional[str] = Field(default=None, max_length=512)
    emit_signals: Dict[str, Any] = Field(default_factory=dict)
    file_refs: List[str] = Field(default_factory=list)
    effects: List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_navigate(self) -> "CommandResult":
        if self.navigate_to and (
            "://" in self.navigate_to
            or ":" in self.navigate_to
            or self.navigate_to.startswith("/")
        ):
            validate_safe_url(
                self.navigate_to,
                field="CommandResult.navigate_to",
                allow_mailto=True,
                allow_internal_path=True,
            )
        return self

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


def get_view_spec_schema() -> Dict[str, Any]:
    """Return JSON Schema (Draft 2020-12) for ``ViewSpec``."""
    schema = ViewSpec.model_json_schema()
    schema["$id"] = "https://imperal.io/schemas/view_spec.schema.json"
    schema["title"] = "Imperal Zero-Worker ViewSpec"
    return schema


def get_command_result_schema() -> Dict[str, Any]:
    """Return JSON Schema (Draft 2020-12) for ``CommandResult``."""
    schema = CommandResult.model_json_schema()
    schema["$id"] = "https://imperal.io/schemas/command_result.schema.json"
    schema["title"] = "Imperal CommandResult"
    return schema


VIEW_SPEC_SCHEMA: Dict[str, Any] = get_view_spec_schema()
COMMAND_RESULT_SCHEMA: Dict[str, Any] = get_command_result_schema()
