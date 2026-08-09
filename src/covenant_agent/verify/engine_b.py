"""Independent recomputation for the legacy CovenantRule calculation path.

This verifier deliberately does not call Engine A's aggregation or source
resolution functions. It expresses the same contract with separate control
flow so reconciliation can detect an implementation error. The verifier is
pure Python and Decimal: importing or testing deterministic arithmetic must
not require a dataframe/native-extension stack.
"""

from __future__ import annotations

from decimal import Decimal

from covenant_agent.common.enums import MetricKind, Scope, Sign
from covenant_agent.covenants.dsl import (
    CovenantRule,
    LedgerAggregateSource,
    StatementFigureSource,
)
from covenant_agent.covenants.financial_statement import FinancialStatementExtract
from covenant_agent.ledger.categories import (
    OPERATING_EXPENSE_CATEGORIES,
    REVENUE_CATEGORIES,
)
from covenant_agent.ledger.fx import as_decimal
from covenant_agent.ledger.normalize import NormalizedTransaction

ZERO = Decimal("0")

_STATEMENT_FIELDS = {
    "revenue": lambda statement: statement.revenue,
    "operating_expenses": lambda statement: statement.operating_expenses,
    "capex": lambda statement: statement.capex,
    "group_capex": lambda statement: (
        statement.group_capex if statement.group_capex is not None else statement.capex
    ),
    "ebitda": lambda statement: (
        statement.ebitda_adjusted
        if statement.ebitda_adjusted is not None
        else statement.ebitda_base
    ),
}

_STATEMENT_FALLBACK = {
    "revenue": (REVENUE_CATEGORIES, Sign.INFLOW),
    "operating_expenses": (OPERATING_EXPENSE_CATEGORIES, Sign.OUTFLOW),
}


def _in_period(transaction: NormalizedTransaction, start: str, end: str) -> bool:
    return start <= transaction.date <= end


def _sign_matches(transaction: NormalizedTransaction, sign: Sign) -> bool:
    if sign is Sign.OUTFLOW:
        return transaction.is_outflow
    if sign is Sign.INFLOW:
        return not transaction.is_outflow
    return True


def _aggregate_independent(
    source: LedgerAggregateSource,
    transactions: list[NormalizedTransaction],
    period_start: str,
    period_end: str,
) -> Decimal:
    included = set(source.include_categories)
    excluded = set(source.exclude_categories)
    amounts = [
        transaction.amount_usd_abs
        for transaction in transactions
        if _in_period(transaction, period_start, period_end)
        and (not included or transaction.category in included)
        and transaction.category not in excluded
        and _sign_matches(transaction, source.sign)
    ]
    if source.scope is Scope.SINGLE_TXN:
        return max(amounts, default=ZERO)
    return sum(amounts, start=ZERO)


def _statement_fallback_independent(
    field_name: str,
    transactions: list[NormalizedTransaction],
    period_start: str,
    period_end: str,
) -> Decimal | None:
    fallback = _STATEMENT_FALLBACK.get(field_name)
    if fallback is None:
        return None
    categories, sign = fallback
    values = (
        transaction.amount_usd_abs
        for transaction in transactions
        if _in_period(transaction, period_start, period_end)
        and transaction.category in categories
        and _sign_matches(transaction, sign)
    )
    return sum(values, start=ZERO)


def _resolve_source_independent(
    source: LedgerAggregateSource | StatementFigureSource | None,
    transactions: list[NormalizedTransaction],
    period_start: str,
    period_end: str,
    statement: FinancialStatementExtract | None,
) -> Decimal | None:
    if source is None:
        return None
    if isinstance(source, LedgerAggregateSource):
        return _aggregate_independent(source, transactions, period_start, period_end)
    if isinstance(source, StatementFigureSource):
        getter = _STATEMENT_FIELDS.get(source.field_name)
        value = getter(statement) if statement is not None and getter is not None else None
        if value is not None:
            return as_decimal(value)
        return _statement_fallback_independent(
            source.field_name, transactions, period_start, period_end
        )
    return None


def compute_actual_independent(
    rule: CovenantRule,
    transactions: list[NormalizedTransaction],
    statement: FinancialStatementExtract | None,
) -> Decimal | None:
    if rule.metric_kind is MetricKind.AMOUNT:
        value = _resolve_source_independent(
            rule.amount_source,
            transactions,
            rule.period_start,
            rule.period_end,
            statement,
        )
        return abs(value) if value is not None else None

    if rule.metric_kind is MetricKind.RATIO:
        numerator = _resolve_source_independent(
            rule.numerator,
            transactions,
            rule.period_start,
            rule.period_end,
            statement,
        )
        denominator = _resolve_source_independent(
            rule.denominator,
            transactions,
            rule.period_start,
            rule.period_end,
            statement,
        )
        if numerator is None or denominator in {None, ZERO}:
            return None
        return abs(numerator / denominator)

    return None
