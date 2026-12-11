"""Term figures follow the term an entry is recorded against; reports share one data source."""
from datetime import date

from tests.test_sqlite_integration import SQLiteTestCase, YEAR
import config
from models.finance import Expense, FeePayment, FinancialManager as FM

C = config.Config
WINDOWS = {"Term 1": ("2025-09-05", "2025-12-22"), "Term 2": ("2026-01-05", "2026-04-02"),
           "Term 3": ("2026-04-20", "2026-07-24")}


class FeeTermBasisTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        C.TERM_SCHEDULE = {t: {"start_date": s, "end_date": e} for t, (s, e) in WINDOWS.items()}
        self.pupil = self.add_student("Ama")
        self.term2 = self.add_fee_type("Tuition", 50000, term="Term 2")
        self.term3 = self.add_fee_type("Uniform", 30000, term="Term 3")

    def pay_on(self, fee_type_id, amount, when):
        payment = FeePayment(student_id=self.pupil, fee_type_id=fee_type_id, amount_paid=amount,
                             payment_date=date.fromisoformat(when))
        ok, msg = payment.save()
        self.assertTrue(ok, msg)

    def balance(self, term):
        return next(r for r in FM.get_student_balances(YEAR, term=term) if r["student_id"] == self.pupil)

    def test_advance_payment_counts_in_the_term_it_was_paid_for(self):
        self.pay_on(self.term3, 30000, "2026-03-10")          # Term 3 uniform paid during Term 2
        self.assertEqual(self.balance("Term 2")["balance"], 50000)
        self.assertEqual(self.balance("Term 3")["total_paid"], 30000)
        self.assertEqual(FM.get_term_financial_summary(YEAR, "Term 2")["total_income"], 0)
        self.assertEqual(FM.get_term_financial_summary(YEAR, "Term 3")["total_income"], 30000)

    def test_holiday_payment_and_expense_are_not_lost(self):
        self.pay_on(self.term3, 10000, "2026-04-10")          # between Term 2 and Term 3
        Expense(description="Exercise books", amount=4000, category="Stationery",
                expense_date=date(2026, 4, 7), academic_year=YEAR, term="Term 3").save()
        summary = FM.get_term_financial_summary(YEAR, "Term 3")
        self.assertEqual((summary["total_income"], summary["total_expenses"]), (10000, 4000))
        self.assertEqual([e.amount for e in Expense.get_term_expenses(YEAR, "Term 3")], [4000])

    def test_untagged_old_expenses_still_use_term_dates(self):
        self.db.execute_query("INSERT INTO expenses (description, amount, category, expense_date) "
                              "VALUES ('Old', 700, 'Misc', '2026-05-01')")
        self.assertEqual(FM.get_term_financial_summary(YEAR, "Term 3")["total_expenses"], 700)

    def test_past_terms_keep_their_own_figures_after_dates_are_cleared(self):
        C.CURRENT_TERM = "Term 2"                              # recorded while Term 2 was open
        self.pay_on(self.term2, 20000, "2026-02-01")
        C.CURRENT_TERM = "Term 3"
        self.pay_on(self.term3, 30000, "2026-05-01")
        C.TERM_SCHEDULE = {t: {} for t in C.TERMS}             # what the year-end rollover leaves behind
        self.assertEqual(FM.get_term_financial_summary(YEAR, "Term 2")["total_income"], 20000)
        self.assertEqual(FM.get_term_financial_summary(YEAR, "Term 3")["total_income"], 30000)


class CarryForwardMoveTestCase(SQLiteTestCase):
    """The one-time move keeps every balance the same when switching rules."""

    def test_saved_carry_forward_is_adjusted_once(self):
        from models.finance_term_basis import move_carried_balances_to_fee_terms
        C.TERM_SCHEDULE = {t: {"start_date": s, "end_date": e} for t, (s, e) in WINDOWS.items()}
        pupil = self.add_student("Ama")
        self.add_fee_type("Tuition", 50000, term="Term 2")
        uniform = self.add_fee_type("Uniform", 30000, term="Term 3")
        self.db.execute_query(
            "INSERT INTO student_fees (student_id, fee_type_id, amount_paid, payment_date, receipt_number) "
            "VALUES (%s, %s, 30000, '2026-03-10', 'R-1')", (pupil, uniform))
        # Under the old date rule the uniform money cleared part of Term 2, so 20,000 was carried.
        self.db.execute_query(
            "INSERT INTO student_term_fee_rollovers (student_id, from_academic_year, from_term, to_academic_year, "
            "to_term, carried_balance) VALUES (%s, %s, 'Term 2', %s, 'Term 3', 20000)", (pupil, YEAR, YEAR))

        def query(sql, params):
            return self.db.execute_query(sql, params, fetch=True) or []

        result = move_carried_balances_to_fee_terms(query, lambda sql, params: self.db.execute_query(sql, params))
        self.assertEqual(result, {"rows_changed": 1, "total_adjustment": 30000})
        row = self.db.execute_query("SELECT carried_balance, prepaid_adjustment FROM student_term_fee_rollovers",
                                    fetch=True)[0]
        self.assertEqual((row["carried_balance"], row["prepaid_adjustment"]), (50000, 30000))
        # Term 3: carried 50,000 + uniform 30,000 - paid 30,000 = 50,000, the same as before the switch
        # (old rule: carried 20,000 + uniform 30,000 - nothing paid in Term 3's dates).
        balance = next(r for r in FM.get_student_balances(YEAR, term="Term 3") if r["student_id"] == pupil)
        self.assertEqual(balance["balance"], 50000)


class ReportDataTestCase(SQLiteTestCase):
    def test_academic_years_come_from_the_data(self):
        from reports import data
        self.add_fee_type("Tuition", 1000, year="2024-2025")
        self.assertEqual(data.academic_years(), [YEAR, "2024-2025"])

    def test_salary_report_matches_the_payroll(self):
        from models.teacher import TeacherManager
        from reports import data
        ok, msg, teacher = TeacherManager.create_teacher({
            "first_name": "Eunice", "last_name": "Mwale", "phone": "0888123456",
            "hire_date": "2024-01-05", "salary_amount": 150000, "allowance_amount": 20000})
        self.assertTrue(ok, msg)
        month = date.today().strftime("%Y-%m")
        FM.mark_salary_paid(teacher.teacher_id, month, True)
        self.db.execute_query("UPDATE teachers SET salary_amount = 999999 WHERE teacher_id = %s",
                              (teacher.teacher_id,))
        rows = data.salary(month)
        self.assertEqual([(r["gross_salary"], r["status"]) for r in rows], [(170000, "Paid")])

    def test_pupils_who_left_owing(self):
        from reports import data
        left, stays = self.add_student("Left"), self.add_student("Stays")
        for pupil, carried in ((left, 40000), (stays, 25000)):
            self.db.execute_query(
                "INSERT INTO student_term_fee_rollovers (student_id, from_academic_year, from_term, "
                "to_academic_year, to_term, carried_balance) VALUES (%s, %s, 'Term 2', %s, 'Term 3', %s)",
                (pupil, YEAR, YEAR, carried))
        fee = self.add_fee_type("Exam Fee", 15000)
        self.pay(left, fee, 10000)
        self.db.execute_query("UPDATE students SET is_active = 0 WHERE student_id = %s", (left,))
        rows = data.leavers_owing()
        self.assertEqual([(r["student_name"], r["owed"]) for r in rows], [("Left Banda", 30000)])

    def test_every_report_runs_from_the_reports_tab(self):
        import tkinter as tk
        from tkinter import filedialog, messagebox
        import UI.reports_tab as RT
        pupil = self.add_student("Ama")
        self.pay(pupil, self.add_fee_type("Exam Fee", 15000), 5000)
        errors = []
        saved = (messagebox.showinfo, messagebox.showerror, filedialog.asksaveasfilename)
        messagebox.showinfo = lambda *a, **k: None
        messagebox.showerror = lambda title, msg, **k: errors.append(msg)
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("no display")
        root.withdraw()
        try:
            tab = RT.ReportsTab(root)
            for parent in tab.category_tree.get_children():
                for report in tab.category_tree.get_children(parent):
                    tab.category_tree.selection_set(report)
                    root.update()
                    if report == "student_attendance":
                        tab.selected_student_id = pupil
                    for ext, action in ((".pdf", tab.generate_pdf), (".xlsx", tab.generate_excel)):
                        target = self.tmp / f"{report}{ext}"
                        filedialog.asksaveasfilename = lambda **k: str(target)
                        action()
            self.assertEqual(errors, [])
            self.assertTrue((self.tmp / "students_left_owing.pdf").exists())
            self.assertTrue((self.tmp / "class_list.pdf").exists())
        finally:
            root.destroy()
            messagebox.showinfo, messagebox.showerror, filedialog.asksaveasfilename = saved
