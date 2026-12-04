"""A Postgres-backed work queue over a status column, shared by the ingest stages.

Each stage keeps four columns on the row it processes: status (pending -> processing ->
done, back to pending for a retry, or failed), attempts, the last error, and when the
current attempt was claimed. Workers claim rows with FOR UPDATE SKIP LOCKED, so several can
run at once; a row stuck in processing past `stale_after` (a crashed worker) is claimed
again, or failed if it has used every attempt.
"""

import enum
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.orm import InstrumentedAttribute, Session


@dataclass(frozen=True)
class Stage:
    model: type
    status: InstrumentedAttribute
    attempts: InstrumentedAttribute
    error: InstrumentedAttribute
    started_at: InstrumentedAttribute
    statuses: type[enum.Enum]  # with PENDING, PROCESSING, DONE, FAILED members
    max_attempts: int = 3
    stale_after: timedelta = timedelta(hours=1)

    @property
    def id(self) -> InstrumentedAttribute:
        return self.model.id

    def claim(
        self,
        session: Session,
        limit: int,
        *,
        where: Sequence[ColumnElement[bool]] = (),
        joins: Sequence[tuple[type, ColumnElement[bool]]] = (),
        order_by: Sequence[Any] = (),
        returning: Sequence[InstrumentedAttribute] = (),
    ) -> list[Any]:
        """Mark up to `limit` eligible rows as processing; return (id, attempt, *returning)."""
        s = self.statuses
        candidates = select(self.id)
        for target, on in joins:
            candidates = candidates.join(target, on)
        candidates = (
            candidates.where(
                *where,
                self.attempts < self.max_attempts,
                or_(
                    self.status == s.PENDING,
                    and_(
                        self.status == s.PROCESSING,
                        self.started_at < func.now() - self.stale_after,
                    ),
                ),
            )
            .order_by(*order_by, self.id)
            .limit(limit)
            .with_for_update(of=self.model, skip_locked=True)
            # Chosen once: as a plain IN-subquery the planner may re-run it (LIMIT and
            # SKIP LOCKED then pick other rows), claiming more than `limit`.
            .cte("claimable")
            .prefix_with("MATERIALIZED")
        )
        return session.execute(
            update(self.model)
            .where(self.id.in_(select(candidates.c.id)))
            .values(
                {
                    self.status: s.PROCESSING,
                    self.started_at: func.now(),
                    self.attempts: self.attempts + 1,
                }
            )
            .returning(self.id, self.attempts, *returning)
        ).all()

    def fail_exhausted(self, session: Session) -> int:
        """Stale processing rows that have used every attempt become failed."""
        s = self.statuses
        result = session.execute(
            update(self.model)
            .where(
                self.status == s.PROCESSING,
                self.started_at < func.now() - self.stale_after,
                self.attempts >= self.max_attempts,
            )
            .values({self.status: s.FAILED, self.error: "worker stopped during the last attempt"})
        )
        return result.rowcount or 0

    def done(self, session: Session, row_id: Any, **values: Any) -> None:
        session.execute(
            update(self.model)
            .where(self.id == row_id)
            .values(
                {
                    self.status: self.statuses.DONE,
                    self.error: None,
                    **{getattr(self.model, k): v for k, v in values.items()},
                }
            )
        )

    def failure(
        self, session: Session, row_id: Any, attempt: int, message: str, *, retryable: bool
    ) -> enum.Enum:
        """Back to pending if retryable and attempts remain, else failed. Returns the status."""
        s = self.statuses
        status = s.PENDING if retryable and attempt < self.max_attempts else s.FAILED
        session.execute(
            update(self.model)
            .where(self.id == row_id)
            .values({self.status: status, self.error: message[:2000]})
        )
        return status
