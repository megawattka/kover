"""MongoDB user document."""

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from elune import Binary


class User(BaseModel):
    """Represents a MongoDB user document."""

    user_id: "Binary" = Field(repr=False)
    username: str = Field(alias="user")
    database: str = Field(alias="db")
    mechanisms: list[Literal["SCRAM-SHA-1", "SCRAM-SHA-256"]] = Field(
        repr=False,
    )
    credentials: dict[str, Any] = Field(
        repr=False,
        default_factory=dict[str, Any],
    )
    roles: list[dict[str, Any]]
    authentication_restrictions: list[dict[str, Any]] = Field(
        repr=False,
        default_factory=list[dict[str, Any]],
    )
    inherited_privileges: list[dict[str, Any]] = Field(
        repr=False,
        default_factory=list[dict[str, Any]],
    )
    custom_data: dict[str, Any] = Field(
        repr=False,
        default_factory=dict[str, Any],
    )
