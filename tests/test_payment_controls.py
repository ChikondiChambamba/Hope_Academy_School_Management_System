"""Receipts, voiding, closed-term locks and payroll-to-expense, against a temporary SQLite database."""
from datetime import date

from tests.test_sqlite_integration import SQLiteTestCase, YEAR
import config
from models.finance import FeePayment, FinancialManager as FM

C = config.Config


class ReceiptTestCase(SQLiteTestCase):
    def test_amount_in_words(self):
        from utils.receipt_pdf import amount_in_words
        self.assertEqual(amount_in_words(85000), "Eighty-five thousand kwacha only")
        self.assertEqual(amount_in_words(1250.5), "One thousand two hundred and fifty kwacha and fifty tambala only")
        self.assertEqual(amount_in_words(2_000_013), "Two million thirteen kwacha only")

    def test_receipt_pdf_is_created(self):
        from utils.receipt_pdf import generate_receipt
        pupil = self.add_student("Ama")
        fee = self.add_fee_type("Exam Fee", 15000)
        payment = self.pay(pupil, fee, 5000)
        path = generate_receipt(payment.fee_id)
        self.assertTrue(path.exists())
        self.assertTrue(path.read_bytes().startswith(b"%PDF"))
        self.assertIn(payment.receipt_number.replace("-", "-"), path.name)


class VoidTestCase(SQLiteTestCase):
    def balance(self, pupil):
        return next(r["balance"] for r in FM.get_student_balances(YEAR, term="Term 3") if r["student_id"] == pupil)

    def test_void_removes_money_but_keeps_the_record(self):
        pupil = self.add_student("Ama")
        fee = self.add_fee_type("Exam Fee", 15000)
        payment = self.pay(pupil, fee, 5000)
        self.assertEqual(self.balance(pupil), 10000)
        ok, message = FeePayment.void(payment.fee_id, "Entered twice by mistake")
        self.assertTrue(ok, message)
        self.assertEqual(self.balance(pupil), 15000)                       # no longer counts
        voided = FeePayment.get_voided()
        self.assertEqual(len(voided), 1)
        self.assertEqual(voided[0]["receipt_number"], payment.receipt_number)
        self.assertEqual(voided[0]["void_reason"], "Entered twice by mistake")
        audit = self.db.execute_query("SELECT action FROM audit_log WHERE action = 'PAYMENT_VOIDED'", fetch=True)
        self.assertEqual(len(audit), 1)

    def test_void_needs_a_reason(self):
        pupil = self.add_student("Ama")
        payment = self.pay(pupil, self.add_fee_type("Exam Fee", 15000), 5000)
        ok, message = FeePayment.void(payment.fee_id, "  ")
        self.assertFalse(ok)
        self.assertIn("reason", message)

    def test_new_receipt_numbers_never_reuse_a_voided_one(self):
        pupil = self.add_student("Ama")
        fee = self.add_fee_type("Exam Fee", 15000)
        first = self.pay(pupil, fee, 1000)
        FeePayment.void(first.fee_id, "wrong pupil")
        second = self.pay(pupil, fee, 1000)
        self.assertNotEqual(first.receipt_number, second.receipt_number)

    def test_payments_are_audited(self):
        pupil = self.add_student("Ama")
        payment = self.pay(pupil, self.add_fee_type("Exam Fee", 15000), 5000)
        rows = self.db.execute_query("SELECT entity_id, details FROM audit_log WHERE action = 'PAYMENT_RECORDED'",
                                     fetch=True)
        self.assertEqual([r["entity_id"] for r in rows], [str(payment.fee_id)])
        self.assertIn(f'"student_id": {pupil}', rows[0]["details"])


class ClosedTermTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        self.pupil = self.add_student("Ama")
        self.term2_fee = self.add_fee_type("Exam Fee", 15000, term="Term 2")
        self.term3_fee = self.add_fee_type("Exam Fee", 15000, term="Term 3")
        C.CURRENT_TERM = "Term 2"
        self.term2_payment = self.pay(self.pupil, self.term2_fee, 5000)   # recorded while Term 2 was open
        C.CURRENT_TERM = "Term 3"                                          # Term 2 has rolled over

    def test_period_order(self):
        self.assertTrue(FeePayment.period_is_closed(YEAR, "Term 2"))
        self.assertFalse(FeePayment.period_is_closed(YEAR, "Term 3"))
        self.assertTrue(FeePayment.period_is_closed("2024-2025", "Term 3"))
        self.assertFalse(FeePayment.period_is_closed("2026-2027", "Term 1"))

    def test_closed_term_payment_cannot_be_voided_or_edited(self):
        ok, message = FeePayment.void(self.term2_payment.fee_id, "mistake")
        self.assertFalse(ok)
        self.assertIn("closed", message)
        self.term2_payment.amount_paid = 1
        ok, message = self.term2_payment.update()
        self.assertFalse(ok)
        self.assertEqual(self.db.execute_query("SELECT amount_paid FROM student_fees WHERE fee_id = %s",
                                               (self.term2_payment.fee_id,), fetch=True)[0]["amount_paid"], 5000)

    def test_no_new_payments_against_a_closed_term(self):
        payment = FeePayment(student_id=self.pupil, fee_type_id=self.term2_fee, amount_paid=100,
                             payment_date=date.today())
        ok, message = payment.save()
        self.assertFalse(ok)
        self.assertIn("Carried Forward", message)

    def test_cannot_move_an_open_payment_into_a_closed_term(self):
        payment = self.pay(self.pupil, self.term3_fee, 1000)
        payment.fee_type_id = self.term2_fee
        ok, _ = payment.update()
        self.assertFalse(ok)

    def test_open_term_payment_edit_keeps_receipt_number_and_is_audited(self):
        payment = self.pay(self.pupil, self.term3_fee, 1000)
        number = payment.receipt_number
        payment.receipt_number = ""
        payment.amount_paid = 1500
        ok, message = payment.update()
        self.assertTrue(ok, message)
        row = self.db.execute_query("SELECT amount_paid, receipt_number FROM student_fees WHERE fee_id = %s",
                                    (payment.fee_id,), fetch=True)[0]
        self.assertEqual((row["amount_paid"], row["receipt_number"]), (1500, number))
        self.assertEqual(len(self.db.execute_query("SELECT 1 FROM audit_log WHERE action = 'PAYMENT_UPDATED'",
                                                   fetch=True)), 1)


class PayrollTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        from models.teacher import TeacherManager
        ok, msg, self.teacher = TeacherManager.create_teacher({
            "first_name": "Eunice", "last_name": "Mwale", "phone": "0888123456",
            "hire_date": "2024-01-05", "salary_amount": 150000, "allowance_amount": 20000})
        self.assertTrue(ok, msg)
        self.month = date.today().strftime("%Y-%m")
        self.db.execute_query(
            "INSERT INTO teacher_salary_advances (teacher_id, advance_amount, advance_date, status) "
            "VALUES (%s, 30000, %s, 'Approved')", (self.teacher.teacher_id, date.today()))

    def salaries(self):
        return self.db.execute_query("SELECT amount, category, description FROM expenses WHERE category = 'Salaries'",
                                     fetch=True)

    def test_paying_records_the_gross_salary_once(self):
        ok, message = FM.mark_salary_paid(self.teacher.teacher_id, self.month, True)
        self.assertTrue(ok, message)
        self.assertEqual([r["amount"] for r in self.salaries()], [170000])       # gross, incl. the advance
        self.assertIn("advances", self.salaries()[0]["description"])
        FM.mark_salary_paid(self.teacher.teacher_id, self.month, True)            # again: no duplicate
        self.assertEqual(len(self.salaries()), 1)
        summary = FM.get_term_financial_summary(YEAR, C.CURRENT_TERM)
        self.assertIsInstance(summary, dict)

    def test_unpaying_removes_the_expense(self):
        FM.mark_salary_paid(self.teacher.teacher_id, self.month, True)
        ok, message = FM.mark_salary_paid(self.teacher.teacher_id, self.month, False)
        self.assertTrue(ok, message)
        self.assertEqual(self.salaries(), [])
        row = self.db.execute_query("SELECT is_paid, expense_id FROM teacher_salary_monthly", fetch=True)[0]
        self.assertEqual((row["is_paid"], row["expense_id"]), (0, None))

    def test_paid_month_is_frozen(self):
        FM.mark_salary_paid(self.teacher.teacher_id, self.month, True)
        self.db.execute_query("UPDATE teachers SET salary_amount = 999999 WHERE teacher_id = %s",
                              (self.teacher.teacher_id,))
        FM.generate_monthly_salary_snapshot(self.month)
        row = self.db.execute_query("SELECT gross_salary FROM teacher_salary_monthly", fetch=True)[0]
        self.assertEqual(row["gross_salary"], 170000)

    def test_pay_all(self):
        result = FM.pay_all_salaries(self.month)
        self.assertEqual((result["paid"], result["total"], result["skipped"]), (1, 170000, []))
        self.assertEqual(FM.pay_all_salaries(self.month)["paid"], 0)
