"""Builder for kover BulkWrite operations."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._utils.mappings import filter_non_null

if TYPE_CHECKING:
    from .models.operations import Delete, Update


# https://www.mongodb.com/docs/manual/reference/command/bulkWrite
class BulkWriteBuilder:
    """Builder for bulk write operations."""

    def __init__(  # ruff: ignore[too-many-parameters]
        self,
        *,
        ordered: bool = True,
        bypass_document_validation: bool = False,
        comment: str | None = None,
        let: dict[str, Any] | None = None,
        errors_only: bool = False,
        cursor_batch_size: int | None = None,
        write_concern: str | int = "majority",
    ) -> None:
        self._ordered = ordered
        self._bypass_document_validation = bypass_document_validation
        self._comment = comment
        self._let = let
        self._errors_only = errors_only
        self._cursor = {"batchSize": cursor_batch_size or 101}
        self._write_concern = write_concern
        self._operations: list[dict[str, Any]] = []
        self._namespaces: list[str] = []

    def _prepair_additional_params(self) -> dict[str, Any]:
        return filter_non_null(
            {
                "ordered": self._ordered,
                "bypassDocumentValidation": self._bypass_document_validation,
                "comment": self._comment,
                "let": self._let,
                "errorsOnly": self._errors_only,
                "cursor": self._cursor,
                "writeConcern": {"w": self._write_concern},
            },
        )

    def _get_ns_idx(self, namespace: str) -> int:
        if namespace not in self._namespaces:
            self._namespaces.append(namespace)
        return self._namespaces.index(namespace)

    def add_insert(
        self,
        document: dict[str, Any],
        /,
        *,
        ns: str,
    ) -> None:
        """Adds an Insert operations into the builder."""
        idx = self._get_ns_idx(ns)
        self._operations.append({"insert": idx, "document": document})

    def add_update(
        self,
        update: Update,
        ns: str,
    ) -> None:
        """Adds an Update operations into the builder."""
        idx = self._get_ns_idx(ns)
        self._operations.append(
            {
                "update": idx,
                **update.as_bulk_write_op(),
            },
        )

    def add_delete(
        self,
        delete: Delete,
        ns: str,
    ) -> None:
        """Adds an Delete operations into the builder."""
        idx = self._get_ns_idx(ns)
        self._operations.append(
            {
                "delete": idx,
                **delete.as_bulk_write_op(),
            },
        )

    def build(self) -> dict[str, Any]:
        """Build the command.

        Returns:
            The command that was built for Kover.bulk_write method.

        """
        return {
            "bulkWrite": 1,
            "ops": self._operations,
            "nsInfo": [{"ns": ns} for ns in self._namespaces],
            **self._prepair_additional_params(),
        }
