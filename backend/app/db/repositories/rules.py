"""Repository helpers for rules and rule evaluations."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Rule, RuleEvaluation


class RuleRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(self, rule_id: int) -> Rule | None:
        return self.session.get(Rule, rule_id)

    def list_rules(
        self,
        enabled: bool | None = None,
        rule_type: str | None = None,
    ) -> list[Rule]:
        stmt = select(Rule).order_by(Rule.id.asc())
        if enabled is not None:
            stmt = stmt.where(Rule.enabled == enabled)
        if rule_type is not None:
            stmt = stmt.where(Rule.rule_type == rule_type)
        return list(self.session.scalars(stmt).all())

    def list_enabled_event_rules(self) -> list[Rule]:
        stmt = (
            select(Rule)
            .where(Rule.enabled.is_(True), Rule.rule_type.in_(("threshold", "event_type")))
            .order_by(Rule.id.asc())
        )
        return list(self.session.scalars(stmt).all())

    def add_rule(self, rule: Rule) -> Rule:
        self.session.add(rule)
        self.session.flush()
        return rule

    def add_evaluation(self, evaluation: RuleEvaluation) -> RuleEvaluation:
        self.session.add(evaluation)
        self.session.flush()
        return evaluation

    def list_evaluations(
        self,
        event_id: int | None = None,
        rule_id: int | None = None,
        device_id: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> list[RuleEvaluation]:
        stmt = select(RuleEvaluation).order_by(RuleEvaluation.id.desc()).limit(limit)
        if event_id is not None:
            stmt = stmt.where(RuleEvaluation.event_id == event_id)
        if rule_id is not None:
            stmt = stmt.where(RuleEvaluation.rule_id == rule_id)
        if device_id is not None:
            stmt = stmt.where(RuleEvaluation.device_id == device_id)
        if outcome is not None:
            stmt = stmt.where(RuleEvaluation.outcome == outcome)
        return list(self.session.scalars(stmt).all())
