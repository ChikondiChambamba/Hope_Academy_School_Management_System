"""Monthly payroll: salary snapshots, and paying salaries into the expense books."""
from datetime import date, datetime
from typing import Any, Dict, List

import config
from database.connection import db

SALARY_EXPENSE_CATEGORY = "Salaries"


class FinanceSalaryMixin:
    @staticmethod
    def _month_bounds(year_month: str) -> tuple[date, date]:
        """Return [start, next_month_start) bounds for YYYY-MM."""
        start = datetime.strptime(f"{year_month}-01", "%Y-%m-%d").date()
        if start.month == 12:
            end_exclusive = date(start.year + 1, 1, 1)
        else:
            end_exclusive = date(start.year, start.month + 1, 1)
        return start, end_exclusive

    @classmethod
    def generate_monthly_salary_snapshot(cls, year_month: str = None) -> None:
        """Compute and persist salary snapshot for a given month (YYYY-MM)."""
        if not year_month:
            year_month = date.today().strftime("%Y-%m")
        cls._ensure_salary_monthly_table()
        start_date, end_exclusive = cls._month_bounds(year_month)

        db.execute_query(
            """
            INSERT INTO teacher_salary_monthly (
                teacher_id, payroll_month, base_salary, allowance_amount, advances_amount, gross_salary, net_salary
            )
            SELECT
                t.teacher_id,
                %s AS payroll_month,
                COALESCE(t.salary_amount, 0) AS base_salary,
                COALESCE(t.allowance_amount, 0) AS allowance_amount,
                COALESCE(SUM(
                    CASE
                        WHEN tsa.status IN ('Approved', 'Deducted') THEN COALESCE(tsa.advance_amount, 0)
                        ELSE 0
                    END
                ), 0) AS advances_amount,
                (COALESCE(t.salary_amount, 0) + COALESCE(t.allowance_amount, 0)) AS gross_salary,
                (COALESCE(t.salary_amount, 0) + COALESCE(t.allowance_amount, 0) - COALESCE(SUM(
                    CASE
                        WHEN tsa.status IN ('Approved', 'Deducted') THEN COALESCE(tsa.advance_amount, 0)
                        ELSE 0
                    END
                ), 0)) AS net_salary
            FROM teachers t
            LEFT JOIN teacher_salary_advances tsa
              ON tsa.teacher_id = t.teacher_id
             AND tsa.advance_date >= %s
             AND tsa.advance_date < %s
            WHERE t.is_active = 1
            GROUP BY t.teacher_id, t.salary_amount, t.allowance_amount
            """ + db.upsert_clause(
                ("teacher_id", "payroll_month"),
                # A paid month is frozen: later salary changes must not alter what was paid.
                set_sql={
                    **{col: f"CASE WHEN is_paid = 1 THEN {col} ELSE {db.upsert_value(col)} END"
                       for col in ("base_salary", "allowance_amount", "advances_amount", "gross_salary",
                                   "net_salary")},
                    "generated_at": "CASE WHEN is_paid = 1 THEN generated_at ELSE NOW() END",
                },
            ),
            (year_month, start_date, end_exclusive)
        )

    @staticmethod
    def _payroll_row(teacher_id: int, year_month: str) -> Dict[str, Any]:
        rows = db.execute_query(
            """
            SELECT tsm.*, t.teacher_code, CONCAT(t.first_name, ' ', t.last_name) AS teacher_name
            FROM teacher_salary_monthly tsm
            JOIN teachers t ON t.teacher_id = tsm.teacher_id
            WHERE tsm.teacher_id = %s AND tsm.payroll_month = %s
            """, (teacher_id, year_month), fetch=True)
        return rows[0] if rows else {}

    @classmethod
    def mark_salary_paid(cls, teacher_id: int, year_month: str, paid: bool = True) -> tuple:
        """Pay (or un-pay) one teacher's salary for a month, keeping the expense books in step.

        Paying records the gross salary as a 'Salaries' expense - the month's
        full cost, which already includes any advances deducted from it - and
        links it to the payroll row. Un-paying removes that expense again.
        Returns (ok, message).
        """
        from .finance_expenses import Expense
        from .finance_payments import FeePayment
        from utils.audit_logger import log_action_safely

        cls.generate_monthly_salary_snapshot(year_month)
        row = cls._payroll_row(teacher_id, year_month)
        if not row:
            return False, "This teacher has no payroll entry for that month (inactive teachers are not paid)."
        name = row['teacher_name']

        if paid:
            if row.get('is_paid') and row.get('expense_id'):
                return True, f"{name}'s salary for {year_month} is already paid."
            gross = float(row.get('gross_salary') or 0)
            if gross <= 0:
                return False, f"{name} has no salary set. Enter the salary on the Teachers tab first."
            Expense.ensure_term_columns()
            receipt = Expense(description="salary", amount=gross).generate_receipt_number()
            net, advances = float(row.get('net_salary') or 0), float(row.get('advances_amount') or 0)
            description = (f"Salary {year_month} - {name}" +
                           (f" (net paid {net:,.2f} + advances {advances:,.2f})" if advances else ""))
            with db.transaction() as conn:
                expense_id = db.execute_query_in_transaction(conn, """
                    INSERT INTO expenses (expense_date, description, amount, category, academic_year, term,
                                          payment_method, receipt_number, notes)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (date.today(), description, gross, SALARY_EXPENSE_CATEGORY,
                      config.Config.CURRENT_ACADEMIC_YEAR,
                      config.Config.normalize_term_name(config.Config.CURRENT_TERM),
                      'Cash', receipt, f"Recorded from payroll for {row.get('teacher_code') or name}"))
                db.execute_query_in_transaction(conn, """
                    UPDATE teacher_salary_monthly SET is_paid = 1, expense_id = %s
                    WHERE teacher_id = %s AND payroll_month = %s
                """, (expense_id, teacher_id, year_month))
            log_action_safely('SALARY_PAID', 'Teacher', teacher_id,
                              {'month': year_month, 'gross': gross, 'net': net, 'expense_id': expense_id})
            return True, f"{name}'s salary for {year_month} is paid; {gross:,.2f} recorded under {SALARY_EXPENSE_CATEGORY}."

        # un-pay
        expense_id = row.get('expense_id')
        if expense_id:
            exp = db.execute_query("SELECT academic_year, term FROM expenses WHERE expense_id = %s",
                                   (expense_id,), fetch=True)
            if exp and FeePayment.period_is_closed(exp[0].get('academic_year'), exp[0].get('term')):
                return False, (f"That salary expense belongs to {exp[0]['term']} {exp[0]['academic_year']}, "
                               f"which is closed, so it can no longer be undone.")
        with db.transaction() as conn:
            if expense_id:
                db.execute_query_in_transaction(conn, "DELETE FROM expenses WHERE expense_id = %s", (expense_id,))
            db.execute_query_in_transaction(conn, """
                UPDATE teacher_salary_monthly SET is_paid = 0, expense_id = NULL
                WHERE teacher_id = %s AND payroll_month = %s
            """, (teacher_id, year_month))
        log_action_safely('SALARY_UNPAID', 'Teacher', teacher_id, {'month': year_month, 'removed_expense_id': expense_id})
        return True, (f"{name}'s salary for {year_month} is marked unpaid"
                      + (" and its expense was removed." if expense_id else "."))

    @classmethod
    def pay_all_salaries(cls, year_month: str) -> Dict[str, Any]:
        """Pay every active teacher not yet paid for the month. Returns a summary."""
        cls.generate_monthly_salary_snapshot(year_month)
        rows = db.execute_query(
            "SELECT teacher_id FROM teacher_salary_monthly tsm JOIN teachers t USING (teacher_id) "
            "WHERE tsm.payroll_month = %s AND t.is_active = 1 AND COALESCE(tsm.is_paid, 0) = 0",
            (year_month,), fetch=True) or []
        paid: List[str] = []
        skipped: List[str] = []
        total = 0.0
        for r in rows:
            ok, message = cls.mark_salary_paid(r['teacher_id'], year_month, True)
            if ok:
                paid.append(message)
                total += float(cls._payroll_row(r['teacher_id'], year_month).get('gross_salary') or 0)
            else:
                skipped.append(message)
        return {'paid': len(paid), 'total': total, 'skipped': skipped}


