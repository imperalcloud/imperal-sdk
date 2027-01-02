"""SDL — Structured Data Layer (deprecated compatibility shim, removal in 7.0.0).

Public surface (preserved for imperal-sdk<7 extensions during ViewSpec migration):
    Entity, Ref, EntityList   — canonical entity types
    field                     — declare a typed custom-role field
    roles_of                  — field->role introspection
    resolve_facets            — by-name facet resolution to {field: role} map
    is_valid_role, validate_custom_role, namespace_of, RoleError,
    RESERVED_NAMESPACES, CORE_ROLES   — role registry
"""
import warnings as _warnings

_warnings.warn(
    "imperal_sdk.sdl is deprecated and scheduled for removal in imperal-sdk 7.0.0; "
    "migrate extension UI/data views to imperal_sdk.view_spec (ViewSpec).",
    DeprecationWarning,
    stacklevel=2,
)

from imperal_sdk.sdl.entity import Entity, Ref, EntityList, roles_of
from imperal_sdk.sdl.field import field, ROLE_KEY
from imperal_sdk.sdl.roles import (
    is_valid_role, namespace_of, validate_custom_role,
    RoleError, RESERVED_NAMESPACES, CORE_ROLES,
)
from imperal_sdk.sdl import facets as facets  # noqa: E402
from imperal_sdk.sdl.facets import *  # noqa: F401,F403
from imperal_sdk.sdl.facet_resolve import resolve_facets

__all__ = [
    "Entity", "Ref", "EntityList", "roles_of",
    "field", "ROLE_KEY",
    "is_valid_role", "namespace_of", "validate_custom_role",
    "RoleError", "RESERVED_NAMESPACES", "CORE_ROLES",
    "facets",
    "resolve_facets",
]
__all__ += facets.__all__
