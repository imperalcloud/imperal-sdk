# Copyright (c) 2026 Imperal, Inc., Valentin Scerbacov, and contributors
# Licensed under the AGPL-3.0 License. See LICENSE file for details.
from __future__ import annotations
import asyncio
import inspect
from dataclasses import dataclass, field
from typing import Any, Callable

from imperal_sdk.types.contributions import (
    ALLOWED_MENU_SECTIONS,
    ALLOWED_PANEL_SLOTS,
    ALLOWED_TRAY_BADGE_STYLES,
    ALLOWED_TRAY_ICON_COLORS,
    ALLOWED_TRAY_ZONES,
    DEFAULT_TRAY_BADGE_STYLE,
    DEFAULT_TRAY_ICON_COLOR,
    normalize_tray_icon_color,
)

@dataclass
class ToolDef:
    name: str
    func: Callable
    scopes: list[str] = field(default_factory=list)
    description: str = ""
    # Cross-Extension Unix Piping (Point 3)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)

@dataclass
class SignalDef:
    name: str
    func: Callable
    # Cross-Extension Unix Piping (Point 3)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)

@dataclass
class ScheduleDef:
    name: str
    func: Callable
    cron: str

@dataclass
class LifecycleHook:
    name: str
    func: Callable
    version: str = ""  # only for on_upgrade

@dataclass
class HealthCheckDef:
    func: Callable

@dataclass
class WebhookDef:
    path: str
    func: Callable
    method: str = "POST"
    secret_header: str = ""

    def to_manifest(self) -> dict:
        return {
            "path": self.path,
            "method": self.method,
            "secret_header": self.secret_header,
        }

@dataclass
class OAuthDef:
    """One @ext.oauth provider declaration for the unified OAuth-connect flow."""
    provider: str
    collection: str | None = None
    scopes: list | None = None
    has_hook: bool = False

    def to_manifest(self) -> dict:
        return {
            "provider": self.provider,
            "collection": self.collection,
            "scopes": list(self.scopes or []),
            "has_hook": self.has_hook,
        }

@dataclass
class EventHandlerDef:
    event_type: str
    func: Callable

    def to_manifest(self) -> dict:
        return {"type": self.event_type, "handler": self.func.__name__}


@dataclass
class EmitsDef:
    event_type: str
    schema_ref: str | None = None

    def to_manifest(self) -> dict:
        out: dict = {"type": self.event_type}
        if self.schema_ref is not None:
            out["schema_ref"] = self.schema_ref
        return out

@dataclass
class ExposedMethod:
    name: str
    func: Callable
    action_type: str = "read"

    def to_manifest(self) -> dict:
        return {"name": self.name, "action_type": self.action_type}

@dataclass
class TrayDef:
    """System tray item — icon + badge + optional dropdown panel in the OS top bar.

    ``zone`` is what makes the tray a structure instead of a row: see
    ``ALLOWED_TRAY_ZONES``. ``order`` sorts within the zone (ascending); leave
    it at the default to land after the platform's own items, which reserve
    0-99.

    Zero-worker declarative mode (v6.20.0): pass ``declarative=True`` with
    ``source`` / ``badge_expr`` / ``view_id`` / ``command`` so the host renders
    the tray directly from Gateway Store/Signals without calling a Python worker.
    """
    tray_id: str
    func: Optional[Callable] = None
    icon: str = "Circle"
    tooltip: str = ""
    zone: str = "status"
    order: int = 100
    badge_style: str = DEFAULT_TRAY_BADGE_STYLE
    icon_color: str = DEFAULT_TRAY_ICON_COLOR
    source: Optional[dict] = None
    badge_expr: Optional[str] = None
    view_id: Optional[str] = None
    command: Optional[str] = None
    declarative: bool = False

    def to_manifest(self) -> dict:
        out = {
            "tray_id": self.tray_id,
            "icon": self.icon,
            "tooltip": self.tooltip,
            "zone": self.zone,
            "order": self.order,
            "badge_style": self.badge_style,
            "icon_color": self.icon_color,
        }
        if self.source is not None:
            out["source"] = self.source
        if self.badge_expr is not None:
            out["badge_expr"] = self.badge_expr
        if self.view_id is not None:
            out["view_id"] = self.view_id
        if self.command is not None:
            out["command"] = self.command
        if self.declarative:
            out["declarative"] = True
        return out


@dataclass
class MenuItemDef:
    """One entry contributed to the Panel's top-right user menu.

    Two shapes, and the difference is only whether ``path`` is set:

    * ``path`` set — a plain navigation link. The host routes to it directly
      and the handler is never called (it still exists, so the decorator has
      something to decorate and the item can grow a handler later without a
      contract change).
    * no ``path`` — clicking calls ``__menu__{item_id}``, and whatever the
      handler returns is treated exactly like any other panel action result.

    Zero-worker declarative mode (v6.20.0): pass ``declarative=True`` with
    ``path``, ``view_id``, or ``command`` to declare a menu item without
    registering a worker ``__menu__*`` handler.
    """
    item_id: str
    func: Optional[Callable] = None
    label: str = ""
    icon: str = ""
    section: str = "main"
    path: str = ""
    order: int = 100
    danger: bool = False
    view_id: Optional[str] = None
    command: Optional[str] = None
    declarative: bool = False

    def to_manifest(self) -> dict:
        out = {
            "item_id": self.item_id,
            "label": self.label or self.item_id,
            "icon": self.icon,
            "section": self.section,
            "path": self.path,
            "order": self.order,
            "danger": self.danger,
        }
        if self.view_id is not None:
            out["view_id"] = self.view_id
        if self.command is not None:
            out["command"] = self.command
        if self.declarative:
            out["declarative"] = True
        return out


@dataclass
class CommandDef:
    """Zero-worker declarative command registered via ``@ext.command``."""
    name: str
    func: Callable
    title: str = ""
    description: str = ""
    action_type: str = "write"
    scopes: list[str] = field(default_factory=list)
    params_schema: Optional[dict] = None
    refresh_views: list[str] = field(default_factory=list)
    emit_signals: list[str] = field(default_factory=list)
    confirm: Optional[str] = None
    shortcut: Optional[str] = None
    idempotent: bool = False

    def to_manifest(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name,
            "title": self.title or self.name.replace("_", " ").title(),
            "description": self.description,
            "action_type": self.action_type,
            "scopes": list(self.scopes),
            "refresh_views": list(self.refresh_views),
            "emit_signals": list(self.emit_signals),
            "idempotent": bool(self.idempotent),
        }
        if self.params_schema is not None:
            out["params_schema"] = self.params_schema
        if self.confirm is not None:
            out["confirm"] = self.confirm
        if self.shortcut is not None:
            out["shortcut"] = self.shortcut
        return out

class Extension:
    """Imperal Cloud Extension.

    Federal v4.0.0 contract — every extension MUST declare:
      - ``display_name`` — human-readable name shown in Webbee's capability list
      - ``description`` — federal-grade plain-language description (≥40 chars)
      - ``icon`` — SVG file path (≤100KB, with ``<svg>`` root + ``viewBox``)
      - ``actions_explicit=True`` — every ``action_type="write"|"destructive"``
        tool is ``chain_callable=True`` so the kernel issues typed calls
        deterministically without delegating to the extension's LLM router

    Validators V14, V15, V19, V21 enforce these at SDK + Dev Portal level.
    """

    def __init__(
        self,
        app_id: str,
        version: str = "0.1.0",
        capabilities: list[str] | None = None,
        migrations_dir: str | None = None,
        config_defaults: dict | None = None,
        *,
        display_name: str = "",
        description: str = "",
        icon: str = "",
        actions_explicit: bool = True,
        system: bool = False,
    ):
        self.app_id = app_id
        self.version = version
        self.display_name = display_name
        self.description = description
        self.icon = icon
        self.actions_explicit = actions_explicit
        self.system = system
        self.capabilities = capabilities or []
        self.migrations_dir = migrations_dir
        self._tools: dict[str, ToolDef] = {}
        self._signals: dict[str, SignalDef] = {}
        self._schedules: dict[str, ScheduleDef] = {}
        self.config_defaults = config_defaults or {}
        self._lifecycle: dict[str, LifecycleHook] = {}
        self._health_check: HealthCheckDef | None = None
        self._webhooks: dict[str, WebhookDef] = {}
        self._oauth_providers: dict[str, OAuthDef] = {}
        self._search_providers: dict[str, Any] = {}
        self._event_handlers: list[EventHandlerDef] = []
        self._declared_emits: list[EmitsDef] = []
        self._exposed: dict[str, ExposedMethod] = {}
        self._panels: dict[str, dict] = {}
        self._widgets: dict[str, dict] = {}
        self._views: dict[str, Any] = {}
        self._commands: dict[str, CommandDef] = {}
        self._tray: dict[str, "TrayDef"] = {}
        self._menu_items: dict[str, "MenuItemDef"] = {}
        self._cache_models: dict[str, type] = {}
        # EXT-SECRETS-V1 (v4.2.2) — declared secrets emitted into manifest.secrets[]
        self._secrets: dict[str, "SecretSpec"] = {}
        # File Mage L3 — declared file destinations emitted into manifest.file_sinks[]
        self._file_sinks: dict[str, "FileSink"] = {}

        # v5.0.1 UX fix: synthetic 'secrets' panel is now registered LAZILY
        # — only when the extension calls @ext.secret(...) for the first
        # time. Previously the panel was added unconditionally to every
        # Extension and appeared as an empty placeholder in the right slot
        # of every chat session even for extensions that declare zero
        # secrets. Lazy registration happens in ``secret()`` below; the
        # synthetic Secrets panel UI is identical when the extension
        # actually has secrets to show.

    def _auto_register_secrets_panel(self) -> None:
        """Register the platform-provided 'secrets' panel.

        Idempotent — only registers once per Extension instance. Slot
        defaults to 'right' (least-used by typical extensions, lowest
        collision risk with deploy-sync logic that keeps one panel per slot).
        """
        if "secrets" in self._panels:
            return
        try:
            from imperal_sdk.secrets.panel_handler import (
                builtin_secrets_panel_handler,
            )
        except Exception:
            # If secrets package import fails, don't break Extension init.
            return
        self.panel(
            "secrets",
            slot="right",
            title="Secrets",
            icon="KeyRound",
            refresh="manual",
        )(builtin_secrets_panel_handler)

    def secret(
        self,
        name: str,
        description: str,
        *,
        required: bool = False,
        write_mode: str = "user",
        max_bytes: int = 4096,
        rotation_hint_days: int | None = None,
        scope: str = "user",
        env_fallback: str | None = None,
        legacy_worker_panel: bool = False,
    ):
        """Declare a secret the extension needs.

        Federal EXT-SECRETS-V1 contract — manifest.secrets[] is the single
        source of truth for what an extension may touch via ``ctx.secrets``.

        Usage::

            ext.secret(
                name="spotify_api_key",
                description="Your Spotify API key (from developer.spotify.com)",
                required=True,
                write_mode="user",       # user pastes in Panel UI
                max_bytes=200,
            )(lambda: None)

            # OAuth refresh tokens are written by the ext after authorize
            ext.secret(
                name="spotify_refresh_token",
                description="OAuth refresh token written by ext after authorize",
                write_mode="extension",
                rotation_hint_days=30,
            )(lambda: None)

        Returns an identity decorator — the wrapped target is unchanged.
        The call itself registers the SecretSpec on the Extension.
        """
        from imperal_sdk.secrets.spec import SecretSpec
        from imperal_sdk.secrets.exceptions import SecretDeclarationConflict

        spec = SecretSpec(
            name=name,
            description=description,
            required=required,
            write_mode=write_mode,
            max_bytes=max_bytes,
            rotation_hint_days=rotation_hint_days,
            scope=scope,
            env_fallback=env_fallback,
        )
        if name in self._secrets:
            raise SecretDeclarationConflict(
                f"@ext.secret name={name!r} declared twice on app_id={self.app_id!r}"
            )
        self._secrets[name] = spec

        # Zero-worker UI (P1-1 / v6.20+): do NOT auto-register a Python worker
        # __panel__secrets handler by default. The panel renders the secrets
        # UI declaratively from manifest["secrets"] directly via Auth Gateway.
        # Pass legacy_worker_panel=True only when backward-compatible worker
        # rendering is explicitly needed.
        if legacy_worker_panel:
            self._auto_register_secrets_panel()

        def _decorator(target):
            return target  # syntactic anchor only — decorator is a no-op wrapper

        return _decorator

    @property
    def secrets(self) -> dict[str, "SecretSpec"]:
        """Read-only view of declared secrets keyed by name."""
        return dict(self._secrets)

    def file_sink(
        self,
        tool: str,
        *,
        accepts: list[str],
        arg: str,
        arg_kind: str = "text",
        description: str = "",
    ) -> None:
        """Declare that this app can RECEIVE an uploaded file (File Mage L3).

        ``tool`` must be an existing chat tool of this app (validator V35
        checks it resolves). ``accepts`` = mime globs / semantic kinds; ``arg``
        + ``arg_kind`` = how the file maps into the tool call (text |
        file_id | bytes_ref). Registers a FileSink so it emits into
        ``manifest['file_sinks']`` — Webbee's brain then routes an uploaded
        file to the RIGHT declared destination via the normal agentic loop.

        Usage::

            @ext.tool("create_note")
            async def create_note(ctx, params): ...

            ext.file_sink("create_note", accepts=["application/pdf", "text/*"],
                          arg="body", arg_kind="text",
                          description="Create a note from a document")

        A plain registering call (not a decorator — the sink references an
        existing tool by name, there is nothing to wrap).
        """
        from imperal_sdk.manifest_schema import FileSink
        sink = FileSink(tool=tool, accepts=accepts, arg=arg,
                        arg_kind=arg_kind, description=description)
        if tool in self._file_sinks:
            raise ValueError(
                f"@ext.file_sink tool={tool!r} declared twice on "
                f"app_id={self.app_id!r}"
            )
        self._file_sinks[tool] = sink

    @property
    def file_sinks(self) -> list:
        """Declared file destinations (File Mage L3), in declaration order."""
        return list(self._file_sinks.values())

    def tool(self, name: str, scopes: list[str] | None = None, description: str = ""):
        """Register a tool that the AI assistant can call."""
        def decorator(func: Callable) -> Callable:
            self._tools[name] = ToolDef(
                name=name,
                func=func,
                scopes=scopes or [],
                description=description or func.__doc__ or "",
            )
            return func
        return decorator

    def signal(self, name: str):
        """Register a signal handler for platform events."""
        def decorator(func: Callable) -> Callable:
            self._signals[name] = SignalDef(name=name, func=func)
            return func
        return decorator

    def schedule(self, name: str, cron: str):
        """Register a scheduled task (cron), run by the platform scheduler.

        THE ONE THING TO KNOW: a scheduled function runs in SYSTEM context, not
        as any user. ``ctx.user.imperal_id`` is the literal string
        ``"__system__"``, and ``ctx.store`` is scoped to that pseudo-user — so a
        plain ``ctx.store.query(...)`` here reads the SYSTEM's own rows and
        finds none of your users' records. That is by design (a cron fire
        belongs to no one), but it reads like "the scheduler cannot see my
        data" if you do not know it.

        To act on user data, fan out explicitly — enumerate the users who have
        rows in your collection, then re-scope the context to each one::

            @ext.schedule("check_monitors", cron="*/5 * * * *")
            async def check_monitors(ctx) -> None:
                async for uid in ctx.store.list_users("wt_monitors"):
                    user_ctx = ctx.as_user(uid)
                    monitors = await user_ctx.store.query(
                        "wt_monitors", where={"enabled": True})
                    for m in monitors.data:
                        await check_one(user_ctx, m)

        ``ctx.store.list_users()`` and ``ctx.as_user()`` are BOTH system-context
        only and raise ``RuntimeError`` anywhere else — they exist for exactly
        this handler type (and ``@ext.signal``). ``as_user()`` rewires the
        per-user clients (store, skeleton, notify, billing) and preserves
        extension, tenant and agency; only the user identity changes, and the
        scoped context is tagged ``attributes["scoped_from"] = "__system__"``.

        Operational contract:
          * ``cron`` is standard 5-field UTC cron. Minute resolution.
          * Each fire is deduplicated per (app, name, minute) across workers, so
            a multi-worker fleet runs it ONCE, not once per worker.
          * A fire is bounded by the scheduler timeout; overruns are recorded as
            failures in the audit trail rather than left hanging.
          * Every fire is audited (success, duration, error) whether or not it
            raised — so a silently failing cron is visible after the fact.
          * Write idempotently: a retry or a redeploy may re-run the same slot.

        Args:
            name: Stable identifier, unique within the extension. It is part of
                the dedup key and the audit row — renaming it starts a new
                schedule rather than moving the old one.
            cron: 5-field UTC cron expression, e.g. ``"*/5 * * * *"``.
        """
        def decorator(func: Callable) -> Callable:
            self._schedules[name] = ScheduleDef(name=name, func=func, cron=cron)
            return func
        return decorator

    def skeleton(
        self,
        section_name: str,
        *,
        alert: bool = False,
        ttl: int = 300,
        description: str = "",
    ):
        """Register a skeleton refresh tool by section name (recommended DX).

        Sugar over :meth:`tool` that applies the platform's naming convention:

        - The decorated function is registered as ``skeleton_refresh_<section_name>``.
        - When ``alert=True``, a paired ``skeleton_alert_<section_name>`` tool is
          also expected (register it separately with ``@ext.tool`` OR the kernel
          will simply skip change alerts if absent).
        - ``ttl`` is a hint to platform operators — the authoritative TTL lives
          in the Registry row (or the kernel's auto-derive default of 300s).

        The platform discovers this section automatically via
        the ``skeleton_refresh_<X>`` naming convention — no Registry migration
        required. See `imperal_sdk/docs/skeleton.md` §"Skeleton Refresh Tools"
        for the end-to-end contract and invariants.

        Return contract: refresh function MUST return ``{"response": <dict>}``
        where the dict surfaces scalar fields (counts, flags, short strings) at
        the top level so the intent classifier can read them directly from the
        user's envelope. Idempotent — safe to run on every tick.

        Example::

            @ext.skeleton("monitors", alert=True, ttl=300)
            async def refresh_monitors(ctx) -> dict:
                items = await ctx.store.query("wt_monitors", where={"owner_id": ctx.user.imperal_id})
                critical = sum(1 for m in items.data if m.data.get("status") == "critical")
                return {"response": {
                    "total":    len(items.data),
                    "critical": critical,
                    "warning":  sum(1 for m in items.data if m.data.get("status") == "warning"),
                    "ok":       sum(1 for m in items.data if m.data.get("status") == "ok"),
                }}
        """
        if not section_name or not isinstance(section_name, str):
            raise ValueError("skeleton: section_name must be a non-empty string")
        # Keep section_name flat (no colons, wildcards, or separators) — the
        # platform's purge helper rejects these characters defence-in-depth, and
        # they would break the platform state store's section key path.
        if any(c in section_name for c in "*?[]:/"):
            raise ValueError(
                f"skeleton: section_name {section_name!r} must not contain "
                "wildcard/separator characters (* ? [ ] : /)"
            )
        tool_name = f"skeleton_refresh_{section_name}"
        desc = description or f"Skeleton refresh: {section_name}"

        def decorator(func: Callable) -> Callable:
            self._tools[tool_name] = ToolDef(
                name=tool_name,
                func=func,
                scopes=[],  # skeleton refresh runs with system scopes ["*"]
                description=desc,
            )
            # Stash convention metadata for the validator + tooling.
            # Private attribute; extensions MUST NOT read this directly.
            ttl_val = int(ttl) if ttl else 300
            self._tools[tool_name]._skeleton = {  # type: ignore[attr-defined]
                "section_name": section_name,
                "alert_on_change": bool(alert),
                "ttl": ttl_val,
            }
            return func
        return decorator

    def cache_model(self, name: str):
        """Register a Pydantic model as a ``ctx.cache`` value shape.

        The model name is scoped to this :class:`Extension` instance — the
        same name in different extensions refers to different classes.
        ``ctx.cache.set(key, value, ttl_seconds=60)`` will reverse-lookup the
        class of ``value`` in this registry and refuse to persist anything
        whose type is not registered.

        Constraints:

        - ``cls`` must subclass ``pydantic.BaseModel`` — raises ``TypeError``.
        - ``name`` must be unique within the extension — duplicates raise
          ``ValueError``.

        Example::

            from pydantic import BaseModel

            class InboxSummary(BaseModel):
                unread: int
                latest_subject: str

            @ext.cache_model("inbox_summary")
            class _InboxSummary(InboxSummary):
                pass

        """
        from pydantic import BaseModel

        def decorator(cls):
            if not isinstance(cls, type) or not issubclass(cls, BaseModel):
                raise TypeError(
                    f"@{self.app_id}.cache_model: {getattr(cls, '__name__', cls)!r}"
                    " must be a Pydantic BaseModel subclass"
                )
            if name in self._cache_models:
                raise ValueError(
                    f"cache model {name!r} already registered for {self.app_id!r}"
                )
            self._cache_models[name] = cls
            return cls

        return decorator

    def _resolve_cache_model_name(self, cls) -> str | None:
        """Reverse-lookup the registered name for a Pydantic class.

        Returns the registered name if ``cls`` was registered via
        :meth:`cache_model`, else ``None``. Used by
        :class:`imperal_sdk.cache.CacheClient` to compute the platform state
        store key prefix before a set/get round-trip.
        """
        for model_name, registered_cls in self._cache_models.items():
            if registered_cls is cls:
                return model_name
        return None

    def on_install(self, func: Callable) -> Callable:
        """Register install hook. Called once when user installs extension."""
        self._lifecycle["on_install"] = LifecycleHook(name="on_install", func=func)
        return func

    def on_upgrade(self, version: str):
        """Register version-specific upgrade hook."""
        def decorator(func: Callable) -> Callable:
            self._lifecycle[f"on_upgrade:{version}"] = LifecycleHook(
                name="on_upgrade", func=func, version=version,
            )
            return func
        return decorator

    def on_uninstall(self, func: Callable) -> Callable:
        """Register uninstall hook. Clean up user data."""
        self._lifecycle["on_uninstall"] = LifecycleHook(name="on_uninstall", func=func)
        return func

    def on_enable(self, func: Callable) -> Callable:
        """Register enable hook. Called when admin enables for user/tenant."""
        self._lifecycle["on_enable"] = LifecycleHook(name="on_enable", func=func)
        return func

    def on_disable(self, func: Callable) -> Callable:
        """Register disable hook."""
        self._lifecycle["on_disable"] = LifecycleHook(name="on_disable", func=func)
        return func

    def health_check(self, func: Callable) -> Callable:
        """Register health check. Called every 60s by kernel."""
        self._health_check = HealthCheckDef(func=func)
        return func

    def _build_lifecycle_section(self) -> dict:
        """Aggregate _lifecycle hooks + health_check into the manifest lifecycle dict."""
        lc: dict = {}
        # Simple boolean hooks
        for simple_key in ("on_install", "on_uninstall", "on_enable", "on_disable"):
            if simple_key in self._lifecycle:
                lc[simple_key] = True
        # on_upgrade: extract versions from keys like "on_upgrade:2.0.0"
        upgrade_versions = sorted(
            hook.version
            for key, hook in self._lifecycle.items()
            if key.startswith("on_upgrade:")
        )
        if upgrade_versions:
            lc["on_upgrade"] = upgrade_versions
        # health_check
        if self._health_check is not None:
            lc["health_check"] = {"interval_sec": 60}
        return lc

    def webhook(self, path: str, method: str = "POST", secret_header: str = ""):
        """Register webhook endpoint. Routes POST /v1/ext/{app_id}/webhook/{path}.

        Also registers __webhook__{path} as a ToolDef so the platform runtime
        can dispatch it without LLM routing. The handler receives:
            ctx       — minimal context (user_id="__webhook__")
            headers   — dict of request headers (hop-by-hop stripped)
            body      — raw request body as string
            query_params — dict of URL query parameters

        Secret verification must be done inside the handler using secret_header.

        Return a dict. By default it is serialized as a 200 JSON response.
        Three reserved keys shape the real HTTP response instead:
            status_code — HTTP status sent to the caller (default 200)
            headers     — dict of RESPONSE headers put on the wire; needed by
                          handshakes that verify through a header rather than
                          the body (Asana X-Hook-Secret, Slack Events API)
            body        — response body; str is sent as-is, dict/list as JSON.
                          Omit it and the remaining keys become the JSON body,
                          so {"status_code": 401, "error": "..."} answers 401
                          with that reason. Pass "" for an empty body.

        Header-based handshake, echoing the secret back in a response header:

            @ext.webhook("events", method="POST")
            async def handle(ctx, headers, body, query_params):
                secret = headers.get("x-hook-secret")
                if secret:
                    return {"status_code": 200, "body": "",
                            "headers": {"X-Hook-Secret": secret}}
                return {"status": "ok"}
        """
        # Normalize the path so the two canonical forms always agree, whether
        # the author writes "callback", "/callback", or "/callback/":
        #   • manifest path  -> exactly one leading slash ("/callback"); the
        #     manifest schema (rule M4) requires `^/[a-z0-9_/-]+$`.
        #   • dispatch name   -> slash-free ("callback"); the gateway derives
        #     the tool name from the URL path it receives
        #     (/v1/ext/{app}/webhook/{path}), which is always slash-free.
        # A leading slash leaking into the tool name was the real production
        # bug: `@ext.webhook("/callback")` registered `__webhook__/callback`
        # while the gateway dispatched `__webhook__callback` → the OAuth
        # callback failed with "function not found". Internal separators
        # (e.g. "oauth/callback") are preserved; only leading/trailing "/" go.
        bare = path.strip("/")
        manifest_path = f"/{bare}"

        def decorator(func: Callable) -> Callable:
            self._webhooks[manifest_path] = WebhookDef(
                path=manifest_path, func=func, method=method, secret_header=secret_header,
            )
            # Register as a ToolDef so DirectCallWorkflow can dispatch via /call.
            # Slash-free name to match the gateway's URL-derived dispatch.
            tool_name = f"__webhook__{bare}"
            self._tools[tool_name] = ToolDef(
                name=tool_name,
                func=func,
                description=f"Webhook handler for path: {manifest_path}",
            )
            return func
        return decorator

    def search_provider(self, entity_type: str, description: str = ""):
        """Register a semantic search provider for OS-level omnisearch (Cmd+K)."""
        from .search import SearchProviderDef
        def decorator(func: Callable) -> Callable:
            self._search_providers[entity_type] = SearchProviderDef(
                entity_type=entity_type,
                func=func,
                description=description or f"Search provider for {entity_type}",
            )
            return func
        return decorator

    def on_event(self, event_type: str):
        """Subscribe to a platform event."""
        def decorator(func: Callable) -> Callable:
            self._event_handlers.append(EventHandlerDef(event_type=event_type, func=func))
            return func
        return decorator

    def emits(self, event_type: str, *, schema_ref: str | None = None):
        """Declare an event this extension emits. Powers manifest emits[] section.

        Enforces federal cross-namespace block: event_type MUST be prefixed with
        this extension's app_id (e.g. ``"billing.topup_completed"`` for app_id
        ``"billing"``). Cross-namespace declarations raise ValueError immediately.
        """
        if "." not in event_type:
            raise ValueError(
                f"@ext.emits: event_type must be dotted, got {event_type!r}"
            )
        if not event_type.startswith(self.app_id + "."):
            raise ValueError(
                f"@ext.emits: event_type {event_type!r} must be prefixed by app_id "
                f"{self.app_id!r} (federal cross-namespace block)"
            )
        def decorator(func: Callable) -> Callable:
            self._declared_emits.append(EmitsDef(event_type=event_type, schema_ref=schema_ref))
            return func
        return decorator

    def expose(self, name: str, action_type: str = "read"):
        """Expose a method for inter-extension calls via ctx.extensions.call()."""
        def decorator(func: Callable) -> Callable:
            self._exposed[name] = ExposedMethod(name=name, func=func, action_type=action_type)
            return func
        return decorator

    def tray(self, tray_id: str, icon: str = "Circle", tooltip: str = "",
             zone: str = "status", order: int = 100,
             badge_style: str = DEFAULT_TRAY_BADGE_STYLE,
             icon_color: str = DEFAULT_TRAY_ICON_COLOR,
             *,
             declarative: bool = False,
             source: dict | None = None,
             badge_expr: str | None = None,
             view_id: str | None = None,
             command: str | None = None):
        """Declare a system tray item in the Panel's top bar.

        The handler returns a UINode tree: a badge, and optionally a whole
        dropdown panel that opens when the icon is clicked. Fetched via the
        /call endpoint as ``__tray__{tray_id}``.

        ``zone`` decides WHERE in the strip it lands, and it is the reason the
        tray reads as a structure rather than a pile of icons:

        * ``"status"``  — passive state (default). Connection, counts, balance.
        * ``"actions"`` — things the user flips or triggers.
        * ``"system"``  — platform furniture at the far right (clock,
          settings). Contribute here only if the item truly belongs there.

        ``order`` sorts within the zone, ascending. The platform's own items
        reserve 0-99, so the default of 100 puts an extension after them
        without having to know their numbers.

        ``badge_style`` decides HOW the number is drawn, which the host cannot
        infer from the number itself:

        * ``"corner"`` (default) — a small overlay disc on the icon's corner.
          The OS convention for a count you act on and clear: unread mail,
          pending invites.
        * ``"inline"`` — the value next to the glyph, same baseline, tabular
          figures. For a measurement the user READS rather than clears: a
          credit balance, an agent count. Long values ("1.2M") stay legible
          here and do not fit on a 14px disc.

        ``icon_color`` tints the GLYPH itself — the channel the platform's own
        tray items always used and contributed ones had no word for: ``
        "default"`` (inherit), ``"primary"``, ``"success"``, ``"warning"``,
        ``"danger"``, ``"muted"``. Say what the state MEANS, never a hex code:
        the host maps the name onto its own design tokens, so the icon follows
        the active theme instead of pinning one shade. The badge colour words
        ('red', 'green', 'blue', 'yellow', 'gray') work as aliases.

        Example::

            @ext.tray("unread", icon="Mail", tooltip="Unread messages")
            async def tray_unread(ctx, **kwargs):
                count = await ctx.store.count("messages", where={"read": False})
                return ui.Stack([
                    ui.Badge(str(count), color="red" if count > 0 else "gray"),
                ])

            @ext.tray("balance", icon="Coins", badge_style="inline")
            async def tray_balance(ctx, **kwargs):
                info = await ctx.billing.get_balance()
                return ui.TrayResponse(badge=ui.Badge(value=info.balance))
        """
        if zone not in ALLOWED_TRAY_ZONES:
            raise ValueError(
                f"@ext.tray({tray_id!r}, zone={zone!r}): unknown zone. "
                f"Must be one of {sorted(ALLOWED_TRAY_ZONES)}."
            )
        if badge_style not in ALLOWED_TRAY_BADGE_STYLES:
            raise ValueError(
                f"@ext.tray({tray_id!r}, badge_style={badge_style!r}): unknown "
                f"style. Must be one of {sorted(ALLOWED_TRAY_BADGE_STYLES)}."
            )
        if icon_color not in ALLOWED_TRAY_ICON_COLORS:
            raise ValueError(
                f"@ext.tray({tray_id!r}, icon_color={icon_color!r}): unknown "
                f"colour. Must be one of {sorted(ALLOWED_TRAY_ICON_COLORS)}. "
                f"Names, not hex: the host maps the name onto its own theme."
            )
        # Fold the alias here, once, so everything downstream — manifest,
        # gateway, host — only ever sees a canonical name.
        icon_color_norm = normalize_tray_icon_color(icon_color)

        if declarative:
            self._tray[tray_id] = TrayDef(
                tray_id=tray_id, func=None, icon=icon, tooltip=tooltip,
                zone=zone, order=order, badge_style=badge_style,
                icon_color=icon_color_norm, source=source,
                badge_expr=badge_expr, view_id=view_id, command=command,
                declarative=True,
            )

            def _declarative_noop(func: Callable) -> Callable:
                return func

            return _declarative_noop

        def decorator(func: Callable) -> Callable:
            async def wrapper(ctx, **params):
                result = await func(ctx, **params)
                if hasattr(result, 'to_dict'):
                    return {
                        "ui": result.to_dict(), "tray_id": tray_id,
                        "icon": icon, "zone": zone,
                        "badge_style": badge_style,
                        "icon_color": icon_color_norm,
                    }
                return result
            self._tools[f"__tray__{tray_id}"] = ToolDef(
                name=f"__tray__{tray_id}", func=wrapper,
                description=f"Tray: {tooltip or tray_id}",
            )
            self._tray[tray_id] = TrayDef(
                tray_id=tray_id, func=wrapper, icon=icon, tooltip=tooltip,
                zone=zone, order=order, badge_style=badge_style,
                icon_color=icon_color_norm,
            )
            return func
        return decorator

    def menu_item(self, item_id: str, label: str = "", icon: str = "",
                  section: str = "main", path: str = "", order: int = 100,
                  danger: bool = False,
                  *,
                  declarative: bool = False,
                  view_id: str | None = None,
                  command: str | None = None):
        """Contribute an entry to the Panel's top-right user menu.

        The menu behind the avatar was a hardcoded list of four links, so an
        extension had no way to put anything there. Now it is composed: the
        host renders its own entries and every declared one through the same
        path.

        Two shapes:

        * ``path="/somewhere"`` — a plain navigation link. The host routes
          straight there; the handler is not called.
        * no ``path`` — clicking calls ``__menu__{item_id}`` and the result is
          handled like any other panel action (return a UINode to open it, or
          an action dict to navigate/refresh).

        ``section`` is one of ``"main"`` (default) or ``"admin"`` — the latter
        is hidden wholesale for non-admins, so the item inherits that gate.
        ``account`` and ``footer`` belong to the platform (identity, theme,
        sign out) and are rejected here: an extension landing there would
        shove "Sign out" around under the user's cursor.

        Example::

            @ext.menu_item("workspace", label="My Workspace",
                           icon="LayoutGrid", path="/ext/my-app")
            async def menu_workspace(ctx, **kwargs):
                return None
        """
        if section not in ALLOWED_MENU_SECTIONS:
            raise ValueError(
                f"@ext.menu_item({item_id!r}, section={section!r}): unknown "
                f"section. Must be one of {sorted(ALLOWED_MENU_SECTIONS)}."
            )
        if section in ("account", "footer"):
            raise ValueError(
                f"@ext.menu_item({item_id!r}, section={section!r}): the "
                f"{section!r} section is reserved for the platform's own "
                "identity/theme and sign-out entries. Use 'main' (or 'admin' "
                "for admin-gated tools)."
            )

        if declarative:
            self._menu_items[item_id] = MenuItemDef(
                item_id=item_id, func=None, label=label, icon=icon,
                section=section, path=path, order=order, danger=danger,
                view_id=view_id, command=command, declarative=True,
            )

            def _declarative_noop(func: Callable) -> Callable:
                return func

            return _declarative_noop

        def decorator(func: Callable) -> Callable:
            async def wrapper(ctx, **params):
                result = await func(ctx, **params)
                if hasattr(result, 'to_dict'):
                    return {"ui": result.to_dict(), "item_id": item_id}
                return result
            self._tools[f"__menu__{item_id}"] = ToolDef(
                name=f"__menu__{item_id}", func=wrapper,
                description=f"Menu item: {label or item_id}",
            )
            self._menu_items[item_id] = MenuItemDef(
                item_id=item_id, func=wrapper, label=label, icon=icon,
                section=section, path=path, order=order, danger=danger,
            )
            return func
        return decorator

    def panel(self, panel_id: str, slot: str = "center", title: str = "",
              icon: str = "", refresh: str = "manual",
              center_overlay: bool = False,
              stale_while_revalidate: bool = True,
              cache_ttl: int = 60,
              **kwargs):
        """Declare a UI panel. Handler returns UINode tree.
        Panel fetched via /call endpoint with function __panel__{panel_id}.

        `slot` must be one of ALLOWED_PANEL_SLOTS — `"center"` (default,
        middle content area), `"left"` / `"right"` (sidebars), or one of
        the less-common `"overlay"` / `"bottom"` / `"chat-sidebar"`.
        Unknown values raise ValueError at decoration time. The `"main"`
        value was removed in SDK 3.4.0 — use `"center"` instead.

        `center_overlay=True` (federal v4.1.8+) replaces the legacy
        hardcoded TS allowlist in the Imperal Panel host. When set,
        the kernel publishes ``center_overlay: true`` into the panel's
        unified_config entry; the frontend's ``isCenterOverlay`` reads
        the flag declaratively instead of consulting a hardcoded list of
        panel_id literals. Pair with ``slot="center"`` for the modal
        center-overlay surface (chat collapses to 380 px right rail).
        """
        if slot not in ALLOWED_PANEL_SLOTS:
            raise ValueError(
                f"@ext.panel({panel_id!r}, slot={slot!r}): unknown slot. "
                f"Must be one of {sorted(ALLOWED_PANEL_SLOTS)}. "
                "Note: 'main' was removed in SDK 3.4.0; use 'center' instead."
            )
        def decorator(func: Callable) -> Callable:
            async def wrapper(ctx, **params):
                result = await func(ctx, **params)
                if hasattr(result, 'to_dict'):
                    return {"ui": result.to_dict(), "panel_id": panel_id}
                return result
            self._tools[f"__panel__{panel_id}"] = ToolDef(
                name=f"__panel__{panel_id}", func=wrapper,
                description=f"Panel: {title or panel_id}",
            )
            self._panels[panel_id] = {
                "slot": slot, "title": title, "icon": icon,
                "refresh": refresh, "center_overlay": center_overlay,
                "stale_while_revalidate": stale_while_revalidate,
                "cache_ttl": cache_ttl,
                **kwargs,
            }
            return func
        return decorator

    def widget(self, widget_id: str, slot: str = "dashboard.stats",
               label: str = "", icon: str = "", **kwargs):
        """Declare a UI widget for injection points."""
        def decorator(func: Callable) -> Callable:
            async def wrapper(ctx, **params):
                result = await func(ctx, **params)
                if hasattr(result, 'to_dict'):
                    return {"ui": result.to_dict(), "widget_id": widget_id}
                return result
            self._tools[f"__widget__{widget_id}"] = ToolDef(
                name=f"__widget__{widget_id}", func=wrapper,
                description=f"Widget: {label or widget_id}",
            )
            self._widgets[widget_id] = {
                "widget_id": widget_id,
                "slot": slot,
                "label": label or widget_id,
                "icon": icon,
                **kwargs,
            }
            return func
        return decorator

    @property
    def tools(self) -> dict[str, ToolDef]:
        return self._tools

    @property
    def signals(self) -> dict[str, SignalDef]:
        return self._signals

    @property
    def schedules(self) -> dict[str, ScheduleDef]:
        return self._schedules

    @property
    def lifecycle(self) -> dict[str, LifecycleHook]:
        return self._lifecycle

    @property
    def webhooks(self) -> dict[str, WebhookDef]:
        return self._webhooks

    def oauth(self, provider: str, *, collection: str | None = None,
              scopes: list | None = None) -> None:
        """Declare an OAuth provider connected on this extension's behalf.

        The unified gateway route ``/v1/ext/{app_id}/oauth/{provider}/callback``
        runs the dance and writes a standard account record to ``collection``
        (default ``f"{provider}_accounts"``). Client creds come from this app's
        app-scope secrets ``{provider}_client_id`` / ``{provider}_client_secret``.
        For a custom account schema, also declare ``@ext.on_oauth_success(provider)``.
        """
        self._oauth_providers[provider] = OAuthDef(
            provider=provider, collection=collection, scopes=list(scopes or []),
        )

    @property
    def oauth_providers(self) -> dict[str, OAuthDef]:
        return self._oauth_providers

    @property
    def event_handlers(self) -> list[EventHandlerDef]:
        return self._event_handlers

    @property
    def declared_emits(self) -> list[EmitsDef]:
        return self._declared_emits

    @property
    def exposed(self) -> dict[str, ExposedMethod]:
        return self._exposed

    @property
    def tray_items(self) -> dict[str, "TrayDef"]:
        return self._tray

    @property
    def menu_items(self) -> dict[str, "MenuItemDef"]:
        return self._menu_items

    @property
    def panels(self) -> dict[str, dict]:
        return self._panels

    def view(
        self,
        view_id: Any,
        *,
        title: str = "",
        layout: str = "list",
        slot: str = "center",
        icon: str = "",
        description: str = "",
        source: Any = None,
        columns: list[Any] | None = None,
        fields: list[Any] | None = None,
        blocks: list[Any] | None = None,
        actions: list[Any] | None = None,
        refresh: str = "manual",
        refresh_signals: list[str] | None = None,
        refresh_interval_sec: int | None = None,
        empty_state: str = "",
        center_overlay: bool = False,
        default_width: int | None = None,
        min_width: int | None = None,
        max_width: int | None = None,
        priority: str = "normal",
        skeleton: Any = None,
    ):
        """Declare a zero-worker declarative UI view (``ViewSpec``).

        Unlike ``@ext.panel``, a declared view registers NO Python worker tool:
        the host (Panel, Webbee Terminal, Telegram) reads ``manifest['views']``
        and binds data directly from Gateway Store/Signals/Commands.

        Accepts either a pre-built :class:`imperal_sdk.views.ViewSpec` instance
        as ``view_id`` or keyword arguments to construct and validate one.
        """
        from imperal_sdk.views.spec import ViewSpec

        if isinstance(view_id, ViewSpec):
            spec = view_id
        else:
            resolved_title = (title or "").strip() or str(view_id).replace("-", " ").replace("_", " ").title()
            payload: dict[str, Any] = {
                "view_id": view_id,
                "title": resolved_title,
                "layout": layout,
                "slot": slot,
                "refresh": refresh,
                "center_overlay": center_overlay,
            }
            if icon:
                payload["icon"] = icon
            if description:
                payload["description"] = description
            if empty_state:
                payload["empty_state"] = empty_state
            if source is not None:
                payload["source"] = source
            if columns is not None:
                payload["columns"] = columns
            if fields is not None:
                payload["fields"] = fields
            if blocks is not None:
                payload["blocks"] = blocks
            if actions is not None:
                payload["actions"] = actions
            if refresh_signals is not None:
                payload["refresh_signals"] = refresh_signals
            if refresh_interval_sec is not None:
                payload["refresh_interval_sec"] = refresh_interval_sec
            if default_width is not None:
                payload["default_width"] = default_width
            if min_width is not None:
                payload["min_width"] = min_width
            if max_width is not None:
                payload["max_width"] = max_width
            if priority != "normal":
                payload["priority"] = priority
            if skeleton is not None:
                payload["skeleton"] = skeleton
            spec = ViewSpec.model_validate(payload)
        self._views[spec.view_id] = spec
        return spec

    def command(
        self,
        name: str,
        *,
        title: str = "",
        description: str = "",
        action_type: str = "write",
        scopes: list[str] | None = None,
        confirm: bool | str | None = None,
        confirm_message: str | None = None,
        shortcut: str | None = None,
        refresh_views: list[str] | None = None,
        emit_signals: list[str] | None = None,
        idempotent: bool = False,
        params_model: type | None = None,
        params_schema: dict | None = None,
    ):
        """Declare a typed zero-worker UI mutation / command handler.

        Handlers return a :class:`imperal_sdk.views.CommandResult` (or plain
        dict) describing data + declarative client effects (``refresh_views``,
        ``navigate_to``, ``emit_signals``) instead of shipping UI trees.
        """
        from imperal_sdk.views.spec import CommandDecl, CommandResult

        resolved_schema = dict(params_schema or {})
        if params_model is not None and hasattr(params_model, "model_json_schema"):
            resolved_schema = params_model.model_json_schema()

        resolved_title = (title or "").strip() or name.replace("_", " ").title()
        if isinstance(confirm, str):
            resolved_confirm: str | None = confirm.strip() or None
        elif confirm is True:
            resolved_confirm = (confirm_message or f"Confirm {resolved_title}?").strip()
        elif confirm_message:
            resolved_confirm = confirm_message.strip() or None
        else:
            resolved_confirm = None

        # Validate contract up front at decoration time.
        decl = CommandDecl(
            name=name,
            title=resolved_title,
            description=description,
            action_type=action_type,  # type: ignore[arg-type]
            scopes=list(scopes or []),
            confirm=resolved_confirm,
            shortcut=shortcut,
            refresh_views=list(refresh_views or []),
            emit_signals=list(emit_signals or []),
            idempotent=bool(idempotent),
            params_schema=resolved_schema or None,
        )

        def decorator(func: Callable) -> Callable:
            async def wrapper(ctx, **params):
                call_kwargs = params
                if params_model is not None and hasattr(params_model, "model_validate"):
                    validated = params_model.model_validate(params)
                    call_kwargs = validated.model_dump()
                if asyncio.iscoroutinefunction(func):
                    result = await func(ctx, **call_kwargs)
                else:
                    result = await asyncio.to_thread(func, ctx, **call_kwargs)
                if isinstance(result, CommandResult):
                    out = result.to_dict()
                    if decl.refresh_views and not out.get("refresh_views"):
                        out["refresh_views"] = list(decl.refresh_views)
                    return out
                return result

            self._commands[name] = CommandDef(
                name=name,
                func=wrapper,
                title=decl.title,
                description=decl.description,
                action_type=decl.action_type,
                scopes=list(decl.scopes),
                confirm=decl.confirm,
                shortcut=decl.shortcut,
                refresh_views=list(decl.refresh_views),
                emit_signals=list(decl.emit_signals),
                idempotent=decl.idempotent,
                params_schema=decl.params_schema,
            )
            self._tools[f"__cmd__{name}"] = ToolDef(
                name=f"__cmd__{name}",
                func=wrapper,
                description=decl.description or f"Command: {name}",
                scopes=list(decl.scopes),
            )
            return func

        return decorator

    @property
    def widgets(self) -> dict[str, dict]:
        return self._widgets

    @property
    def views(self) -> dict[str, Any]:
        return self._views

    @property
    def commands(self) -> dict[str, "CommandDef"]:
        return self._commands

    async def call_command(self, name: str, ctx: Any, **kwargs) -> Any:
        """Execute a registered ``@ext.command`` handler and normalize to CommandResult."""
        from imperal_sdk.views.spec import CommandResult

        if name not in self._commands:
            raise ValueError(f"Unknown command: {name}")
        res = await self._commands[name].func(ctx, **kwargs)
        if isinstance(res, CommandResult):
            return res
        if isinstance(res, dict):
            return CommandResult.model_validate(res)
        return CommandResult(ok=True, data=res)

    async def call_tool(self, name: str, ctx: Any, **kwargs) -> Any:
        """Call a registered tool with context (Sync/Async Parity: runs sync in threadpool)."""
        if name not in self._tools:
            raise ValueError(f"Unknown tool: {name}")
        fn = self._tools[name].func
        if asyncio.iscoroutinefunction(fn):
            return await fn(ctx, **kwargs)
        return await asyncio.to_thread(fn, ctx, **kwargs)

    async def call_signal(self, name: str, ctx: Any, **kwargs) -> Any:
        """Call a registered signal handler (Sync/Async Parity: runs sync in threadpool)."""
        if name not in self._signals:
            raise ValueError(f"Unknown signal: {name}")
        fn = self._signals[name].func
        if asyncio.iscoroutinefunction(fn):
            return await fn(ctx, **kwargs)
        return await asyncio.to_thread(fn, ctx, **kwargs)
