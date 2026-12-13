import os
import tempfile
import unittest
from pathlib import Path

# Point TIMETABLE_DB to an isolated temporary database before importing main
_TMP_DIR = tempfile.TemporaryDirectory()
_TEST_DB = Path(_TMP_DIR.name) / "test_timetable.db"
os.environ["TIMETABLE_DB"] = str(_TEST_DB)

import main  # noqa: E402


class TestTimeOptimaFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._prev_db = main.DB_PATH
        main.DB_PATH = _TEST_DB
        main.init_db()

    @classmethod
    def tearDownClass(cls):
        main.DB_PATH = cls._prev_db
        _TMP_DIR.cleanup()

    def test_login_info_hides_default_credentials(self):
        info = main.login_get_info()
        self.assertNotIn("default_credentials", info)
        self.assertEqual(info["status"], "online")

    def test_init_db_does_not_reset_custom_admin_password(self):
        conn = main.get_db()
        cur = conn.cursor()
        new_hash, new_salt = main.hash_password("custom_secret_99")
        cur.execute(
            "UPDATE users SET password_hash = ?, salt = ? WHERE LOWER(username) = 'admin@college.edu'",
            (new_hash, new_salt),
        )
        conn.commit()
        conn.close()

        # Re-running init_db must NOT revert the password to password123
        main.init_db()

        conn = main.get_db()
        cur = conn.cursor()
        cur.execute("SELECT password_hash, salt FROM users WHERE LOWER(username) = 'admin@college.edu'")
        row = cur.fetchone()
        conn.close()
        self.assertTrue(main.verify_password("custom_secret_99", row["salt"], row["password_hash"]))
        self.assertFalse(main.verify_password("password123", row["salt"], row["password_hash"]))

    def test_sqlite_persistent_sessions_and_logout(self):
        token = main.create_session("admin@college.edu", "admin")
        creds = main.HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        user = main.get_current_user(creds)
        self.assertEqual(user["username"], "admin@college.edu")

        main.logout(creds)
        with self.assertRaises(main.HTTPException) as ctx:
            main.get_current_user(creds)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_teacher_rename_cascades_to_subjects(self):
        admin = {"username": "admin@college.edu", "role": "admin"}
        # Rename Dr. Smith -> Dr. A. Smith (Dr. Smith teaches DS in seeded data)
        updated = main.Teacher(
            name="Dr. A. Smith",
            subject="Data Structures",
            workload=4,
            availability="Monday,Tuesday,Wednesday,Thursday,Friday,Saturday",
        )
        main.update_teacher("Dr. Smith", updated, current_user=admin)

        subjects = main.get_subjects(current_user=admin)
        ds = next(s for s in subjects if s.code == "DS")
        self.assertEqual(ds.teacher, "Dr. A. Smith")

    def test_validate_generated_timetable_distinguishes_by_subject_code(self):
        sec = main.Section(name="CSE-3A", year="3rd Year", branch="Computer Science", section="A", strength=50)
        sub1 = main.Subject(code="EL1", name="Elective", teacher="Dr. A. Smith", section="CSE-3A", classes_per_week=1)
        sub2 = main.Subject(code="EL2", name="Elective", teacher="Prof. Johnson", section="CSE-3A", classes_per_week=1)
        ts = [main.TimeSlot(time="09:00 - 10:00", type="Teaching", order_index=1)]

        sec_tt = [
            main.Day(
                day="Monday",
                slots=[
                    main.Slot(
                        time="09:00 - 10:00",
                        subject="Elective",
                        teacher="Dr. A. Smith",
                        room="Room 101",
                        section="CSE-3A",
                        sessions=[
                            main.Session(
                                subject="Elective",
                                subject_code="EL1",
                                teacher="Dr. A. Smith",
                                room="Room 101",
                                section="CSE-3A",
                            )
                        ],
                    )
                ],
            )
        ]

        is_valid, report, failures = main.validate_generated_timetable([sub1, sub2], [sec], {"CSE-3A": sec_tt}, ts)
        self.assertFalse(is_valid)
        by_code = {r["code"]: r for r in report}
        self.assertEqual(by_code["EL1"]["generated"], 1)
        self.assertEqual(by_code["EL1"]["status"], "PASSED")
        self.assertEqual(by_code["EL2"]["generated"], 0)
        self.assertEqual(by_code["EL2"]["status"], "FAILED")
        self.assertTrue(any("EL2" in f for f in failures))

    def test_generate_timetable_end_to_end(self):
        admin = {"username": "admin@college.edu", "role": "admin"}
        res = main.generate_timetable(main.Weights(), current_user=admin)
        self.assertEqual(res.status, "success")
        self.assertIn(res.solver_status, ("OPTIMAL", "FEASIBLE"))
        self.assertTrue(all(r["status"] == "PASSED" for r in res.validation_report))
        # Verify subject_code is populated on scheduled sessions
        scheduled_codes = [
            sess.subject_code
            for day in res.timetable
            for slot in day.slots
            for sess in slot.sessions
        ]
        self.assertTrue(len(scheduled_codes) > 0)
        self.assertTrue(all(bool(c) for c in scheduled_codes))


if __name__ == "__main__":
    unittest.main()
