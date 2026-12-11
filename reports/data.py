"""The data behind every report.

The Reports tab preview, the Excel export and the PDF generators all call these
functions, so the three can never disagree. Each returns a list of dicts (one per
row) unless noted otherwise.
"""
from datetime import date, datetime

import config
from database.connection import db


def _rows(query, params=()):
    return db.execute_query(query, tuple(params), fetch=True) or []


def academic_years():
    """Academic years that have fees or expenses, newest first (always includes the current one)."""
    years = {config.Config.CURRENT_ACADEMIC_YEAR}
    for table in ("fee_types", "expenses"):
        try:
            years.update(r["academic_year"] for r in _rows(
                f"SELECT DISTINCT academic_year FROM {table} WHERE academic_year IS NOT NULL AND academic_year <> ''"))
        except Exception:
            pass
    return sorted((y for y in years if y), reverse=True)


def class_names(active_only=True):
    where = "WHERE is_active = 1" if active_only else ""
    return [r["class"] for r in _rows(f"SELECT DISTINCT class FROM students {where} ORDER BY class") if r["class"]]


# ---------------------------------------------------------------- finance
def fee_collection(start_date, end_date):
    """Every payment received between two dates (cash received, whatever it was for)."""
    return _rows("""
        SELECT sf.payment_date, s.student_code,
               CONCAT(s.first_name, ' ', s.last_name) AS student_name, s.class,
               ft.fee_name, ft.term AS fee_term, sf.amount_paid, sf.payment_method, sf.receipt_number
        FROM student_fees sf
        JOIN students s ON sf.student_id = s.student_id
        JOIN fee_types ft ON sf.fee_type_id = ft.fee_type_id
        WHERE sf.payment_date BETWEEN %s AND %s
        ORDER BY sf.payment_date DESC, sf.fee_id DESC
    """, (start_date, end_date))


def expenses_between(start_date, end_date):
    return _rows("""
        SELECT e.expense_date, e.description, e.category, e.amount, e.payment_method,
               e.receipt_number, e.academic_year, e.term, i.item_name
        FROM expenses e
        LEFT JOIN inventory_items i ON e.item_id = i.item_id
        WHERE e.expense_date BETWEEN %s AND %s
        ORDER BY e.expense_date DESC
    """, (start_date, end_date))


def month_bounds(year_month):
    """'2026-03' -> (date(2026, 3, 1), date(2026, 4, 1)); falls back to this month."""
    try:
        start = datetime.strptime(f"{(year_month or '').strip()}-01", "%Y-%m-%d").date()
    except ValueError:
        start = date.today().replace(day=1)
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return start, end


def salary(year_month):
    """The payroll for a month exactly as on the Staff Salaries tab (saved monthly figures)."""
    from models.finance import FinancialManager
    start, _ = month_bounds(year_month)
    year_month = start.strftime("%Y-%m")
    FinancialManager.generate_monthly_salary_snapshot(year_month)   # adds/refreshes unpaid rows only
    return [
        {
            "payroll_month": year_month,
            "teacher_code": r["teacher_code"],
            "teacher_name": r["teacher_name"],
            "base_salary": float(r["base_salary"] or 0),
            "allowance": float(r["allowance_amount"] or 0),
            "gross_salary": float(r["gross_salary"] or 0),
            "total_advances": float(r["advances_amount"] or 0),
            "net_salary": float(r["net_salary"] or 0),
            "status": "Paid" if int(r["is_paid"] or 0) else "Unpaid",
        }
        for r in _rows("""
            SELECT t.teacher_code, CONCAT(t.first_name, ' ', t.last_name) AS teacher_name,
                   m.base_salary, m.allowance_amount, m.gross_salary, m.advances_amount, m.net_salary, m.is_paid
            FROM teacher_salary_monthly m
            JOIN teachers t ON t.teacher_id = m.teacher_id
            WHERE m.payroll_month = %s
            ORDER BY t.last_name, t.first_name
        """, (year_month,))
    ]


def leavers_owing():
    """Pupils marked inactive who still owe money.

    What they owe is the balance carried into the last term they were enrolled
    for, less anything paid against that term's fees since. Fees of the term in
    which they left are not added (the school decides whether those are due), and
    pupils who left during their first term have no carried balance to show.
    """
    from models.finance import FinancialManager
    from models.finance_balance import FinanceBalanceMixin
    latest = {}
    for r in _rows("""
        SELECT r.student_id, r.to_academic_year, r.to_term, r.carried_balance,
               s.student_code, CONCAT(s.first_name, ' ', s.last_name) AS student_name, s.class,
               s.parent_name, s.parent_phone
        FROM student_term_fee_rollovers r
        JOIN students s ON s.student_id = r.student_id
        WHERE s.is_active = 0
    """):
        order = (r["to_academic_year"], config.Config.TERMS.index(config.Config.normalize_term_name(r["to_term"]))
                 if config.Config.normalize_term_name(r["to_term"]) in config.Config.TERMS else 99)
        if r["student_id"] not in latest or order > latest[r["student_id"]][0]:
            latest[r["student_id"]] = (order, r)
    out = []
    for _, r in latest.values():
        where_sql, params = FinanceBalanceMixin.fee_term_filter(r["to_academic_year"], r["to_term"])
        paid = float(_rows(f"""
            SELECT COALESCE(SUM(sf.amount_paid), 0) AS paid
            FROM student_fees sf JOIN fee_types ft ON ft.fee_type_id = sf.fee_type_id
            WHERE sf.student_id = %s AND {where_sql}
        """, [r["student_id"], *params])[0]["paid"] or 0)
        owed = FinancialManager._allocate_opening_balance(0.0, paid, float(r["carried_balance"] or 0))["balance"]
        if owed > 0:
            out.append({
                "student_code": r["student_code"], "student_name": r["student_name"], "class": r["class"],
                "last_term": f"{r['to_academic_year']} {r['to_term']}",
                "carried_in": float(r["carried_balance"] or 0), "paid_since": paid, "owed": owed,
                "parent_name": r["parent_name"], "parent_phone": r["parent_phone"],
            })
    out.sort(key=lambda x: (-x["owed"], x["student_name"] or ""))
    return out


# ---------------------------------------------------------------- students
def student_list(class_filter="All", status_filter="Active"):
    query = """
        SELECT s.student_code, CONCAT(s.first_name, ' ', s.last_name) AS student_name, s.class,
               s.birth_date, s.parent_name, s.parent_phone, s.enrollment_date,
               CASE WHEN s.is_active = 1 THEN 'Active' ELSE 'Inactive' END AS status
        FROM students s WHERE 1=1
    """
    values = []
    if status_filter == "Active":
        query += " AND s.is_active = 1"
    elif status_filter == "Inactive":
        query += " AND s.is_active = 0"
    if class_filter and class_filter != "All":
        query += " AND s.class = %s"
        values.append(class_filter)
    return _rows(query + " ORDER BY s.class, s.last_name, s.first_name", values)


def attendance_summary(start_date, end_date, class_filter="All"):
    query = """
        SELECT a.attendance_date,
               COUNT(*) AS total_students,
               SUM(CASE WHEN a.status = 'Present' THEN 1 ELSE 0 END) AS present_count,
               SUM(CASE WHEN a.status = 'Absent' THEN 1 ELSE 0 END) AS absent_count,
               SUM(CASE WHEN a.status = 'Late' THEN 1 ELSE 0 END) AS late_count,
               SUM(CASE WHEN a.status = 'Excused' THEN 1 ELSE 0 END) AS excused_count,
               ROUND(SUM(CASE WHEN a.status = 'Present' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) AS attendance_rate
        FROM attendance a
        JOIN students s ON a.student_id = s.student_id
        WHERE a.attendance_date BETWEEN %s AND %s
    """
    values = [start_date, end_date]
    if class_filter and class_filter != "All":
        query += " AND s.class = %s"
        values.append(class_filter)
    return _rows(query + " GROUP BY a.attendance_date ORDER BY a.attendance_date DESC", values)


def student_attendance(student_id, start_date, end_date):
    """{'student_info': {...}, 'attendance_data': [...]} or None if the pupil does not exist."""
    info = _rows("""
        SELECT student_code, CONCAT(first_name, ' ', last_name) AS student_name, class,
               parent_name, parent_phone, enrollment_date
        FROM students WHERE student_id = %s
    """, (student_id,))
    if not info:
        return None
    records = _rows("""
        SELECT attendance_date, status, check_in_time, check_out_time, remarks
        FROM attendance
        WHERE student_id = %s AND attendance_date BETWEEN %s AND %s
        ORDER BY attendance_date DESC
    """, (student_id, start_date, end_date))
    return {"student_info": info[0], "attendance_data": records}


def class_list():
    return _rows("""
        SELECT class AS class_name, COUNT(*) AS student_count,
               MIN(enrollment_date) AS oldest_enrollment, MAX(enrollment_date) AS latest_enrollment
        FROM students WHERE is_active = 1
        GROUP BY class ORDER BY class
    """)


def teacher_assignments():
    return _rows("""
        SELECT t.teacher_code, CONCAT(t.first_name, ' ', t.last_name) AS teacher_name,
               t.subject_specialization, c.class_name, c.room_number,
               (SELECT COUNT(*) FROM students s WHERE s.is_active = 1 AND LOWER(s.class) = LOWER(c.class_name))
                   AS student_count
        FROM teachers t
        JOIN classes c ON t.teacher_id = c.teacher_id
        WHERE t.is_active = 1
        ORDER BY t.last_name, t.first_name, c.class_name
    """)


# ---------------------------------------------------------------- inventory
def inventory_list(category_filter="All"):
    query = """
        SELECT item_code, item_name, category, quantity, unit_price, total_value,
               min_quantity, max_quantity, location, supplier, last_restocked
        FROM inventory_items WHERE 1=1
    """
    values = []
    if category_filter and category_filter != "All":
        query += " AND category = %s"
        values.append(category_filter)
    return _rows(query + " ORDER BY category, item_name", values)


def low_stock():
    return _rows("""
        SELECT item_code, item_name, category, quantity, min_quantity, unit_price, total_value,
               (min_quantity - quantity) AS reorder_quantity, supplier, last_restocked
        FROM inventory_items
        WHERE quantity < min_quantity
        ORDER BY (min_quantity - quantity) DESC
    """)


def inventory_valuation():
    return _rows("""
        SELECT category, COUNT(*) AS item_count, SUM(quantity) AS total_quantity, SUM(total_value) AS total_value
        FROM inventory_items
        GROUP BY category
        ORDER BY total_value DESC
    """)
