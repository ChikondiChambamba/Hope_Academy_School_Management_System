"""One-time move of saved carried-forward balances to the fee-term rule.

Before December 2026 a payment counted towards whichever term its *date* fell
in (using the configured term dates). It now counts towards the term of the fee
it was paid against. The two rules disagree for money paid in advance - for
example Term 3 uniform paid during Term 2 - and those payments were already
counted when Term 2's balance was carried into Term 3.

To keep every pupil's balance exactly the same, each saved carry-forward is
increased by what the old rule counted in its source term but the new rule does
not (and reduced by the opposite). The amount is kept in
student_term_fee_rollovers.prepaid_adjustment. Adding that column is what marks
the move as done, so it runs exactly once per database.
"""
from collections import defaultdict
from typing import Callable, Dict, List

import config

Query = Callable[[str, tuple], List[dict]]
Write = Callable[[str, tuple], None]


def _term_index(term: str) -> int:
    terms = list(getattr(config.Config, "TERMS", []) or [])
    name = config.Config.normalize_term_name(term)
    return terms.index(name) if name in terms else len(terms)


def _paid_by_date_window(query: Query, academic_year: str, term: str) -> Dict[int, float]:
    """What the old rule counted for a term: the year's payments dated inside the term."""
    start, end = config.Config.get_term_date_range(term)
    if not (start and end) or academic_year != config.Config.CURRENT_ACADEMIC_YEAR:
        return {}            # the old rule fell back to the fee-term rule: nothing to move
    rows = query(
        """
        SELECT sf.student_id, COALESCE(SUM(sf.amount_paid), 0) AS paid
        FROM student_fees sf JOIN fee_types ft ON ft.fee_type_id = sf.fee_type_id
        WHERE ft.academic_year = %s AND sf.payment_date >= %s AND sf.payment_date <= %s
        GROUP BY sf.student_id
        """, (academic_year, start, end))
    return {int(r["student_id"]): float(r["paid"] or 0) for r in rows}


def _paid_by_fee_term(query: Query, academic_year: str, term: str) -> Dict[int, float]:
    from .finance_balance import FinanceBalanceMixin
    where_sql, params = FinanceBalanceMixin.fee_term_filter(academic_year, term)
    rows = query(
        f"""
        SELECT sf.student_id, COALESCE(SUM(sf.amount_paid), 0) AS paid
        FROM student_fees sf JOIN fee_types ft ON ft.fee_type_id = sf.fee_type_id
        WHERE {where_sql}
        GROUP BY sf.student_id
        """, tuple(params))
    return {int(r["student_id"]): float(r["paid"] or 0) for r in rows}


def move_carried_balances_to_fee_terms(query: Query, write: Write) -> Dict[str, float]:
    """Adjust saved carry-forwards so balances are unchanged under the fee-term rule."""
    rows = query(
        """
        SELECT rollover_id, student_id, from_academic_year, from_term, to_academic_year, to_term
        FROM student_term_fee_rollovers
        """, ())
    rows.sort(key=lambda r: (r["to_academic_year"], _term_index(r["to_term"])))
    added_into = defaultdict(float)      # (student, year, term) -> adjustment already made to its opening carry
    difference_cache = {}
    changed = 0
    total = 0.0
    for row in rows:
        source = (row["from_academic_year"], config.Config.normalize_term_name(row["from_term"]))
        if source not in difference_cache:
            old = _paid_by_date_window(query, *source)
            new = _paid_by_fee_term(query, *source) if old else {}
            difference_cache[source] = {sid: old.get(sid, 0.0) - new.get(sid, 0.0) for sid in set(old) | set(new)}
        sid = int(row["student_id"])
        adjustment = round(added_into[(sid, *source)] + difference_cache[source].get(sid, 0.0), 2)
        target = (row["to_academic_year"], config.Config.normalize_term_name(row["to_term"]))
        added_into[(sid, *target)] += adjustment
        write(
            "UPDATE student_term_fee_rollovers "
            "SET carried_balance = carried_balance + %s, prepaid_adjustment = %s WHERE rollover_id = %s",
            (adjustment, adjustment, row["rollover_id"]))
        if adjustment:
            changed += 1
            total += adjustment
    return {"rows_changed": changed, "total_adjustment": round(total, 2)}


def ensure_fee_term_basis_mysql() -> Dict[str, float]:
    """MySQL: move the saved balances once.

    Steps, safe to repeat if interrupted: add prepaid_adjustment as NULL (NULL =
    not moved yet); move every row in one transaction (setting it, 0 included);
    then make the column NOT NULL DEFAULT 0 for future rollovers.
    """
    from database.connection import db
    if db.manages_schema or not db.table_exists("student_term_fee_rollovers"):
        return {}
    if not db.column_exists("student_term_fee_rollovers", "prepaid_adjustment"):
        db.execute_query("ALTER TABLE student_term_fee_rollovers "
                         "ADD COLUMN prepaid_adjustment DECIMAL(12,2) NULL DEFAULT NULL")
    result = {}
    pending = db.execute_query("SELECT COUNT(*) AS n FROM student_term_fee_rollovers "
                               "WHERE prepaid_adjustment IS NULL", fetch=True)
    if pending and int(pending[0]["n"] or 0):
        with db.transaction() as conn:
            result = move_carried_balances_to_fee_terms(
                lambda sql, params: db.execute_query_in_transaction(conn, sql, params, fetch=True) or [],
                lambda sql, params: db.execute_query_in_transaction(conn, sql, params))
    nullable = db.execute_query(
        "SELECT IS_NULLABLE AS n FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
        "AND TABLE_NAME = 'student_term_fee_rollovers' AND COLUMN_NAME = 'prepaid_adjustment'", fetch=True)
    if nullable and nullable[0]["n"] == "YES":
        db.execute_query("ALTER TABLE student_term_fee_rollovers "
                         "MODIFY COLUMN prepaid_adjustment DECIMAL(12,2) NOT NULL DEFAULT 0")
    return result
