"""Roles, permissions and the authenticated actor.

Approval of legal output is an attorney permission only. Administrators manage users and
the corpus but cannot approve legal work, and no automated actor holds any permission
(principle 8: no LLM may approve a consequential legal output).
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from lexgraph.common.errors import AuthorizationError


class Role(StrEnum):
    ADMIN = "admin"
    ATTORNEY = "attorney"
    PARALEGAL = "paralegal"
    VIEWER = "viewer"


class Permission(StrEnum):
    VIEW_MATTER = "view_matter"
    CREATE_MATTER = "create_matter"
    RUN_WORKFLOW = "run_workflow"
    APPROVE_OUTPUT = "approve_output"
    MANAGE_USERS = "manage_users"
    MANAGE_CORPUS = "manage_corpus"
    VIEW_AUDIT = "view_audit"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset({Permission.VIEW_MATTER}),
    Role.PARALEGAL: frozenset(
        {Permission.VIEW_MATTER, Permission.CREATE_MATTER, Permission.RUN_WORKFLOW}
    ),
    Role.ATTORNEY: frozenset(
        {
            Permission.VIEW_MATTER,
            Permission.CREATE_MATTER,
            Permission.RUN_WORKFLOW,
            Permission.APPROVE_OUTPUT,
        }
    ),
    Role.ADMIN: frozenset(
        {
            Permission.VIEW_MATTER,
            Permission.CREATE_MATTER,
            Permission.MANAGE_USERS,
            Permission.MANAGE_CORPUS,
            Permission.VIEW_AUDIT,
        }
    ),
}


@dataclass(frozen=True, slots=True)
class Actor:
    """An authenticated human user. Built only from a verified session."""

    user_id: uuid.UUID
    tenant_id: str
    role: Role
    email: str

    def can(self, permission: Permission) -> bool:
        return permission in ROLE_PERMISSIONS[self.role]

    def require(self, permission: Permission) -> None:
        if not self.can(permission):
            raise AuthorizationError(f"role {self.role} lacks permission {permission}")
