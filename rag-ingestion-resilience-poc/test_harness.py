import unittest
from harness import Case, Check, execute
from model_cases import cases


class HarnessTests(unittest.TestCase):
    def test_control(self):
        code, results = execute(cases())
        self.assertEqual(code, 0)
        self.assertEqual([r["status"] for r in results], ["pass"] * 3)

    def test_each_mutant(self):
        code, results = execute(cases(True))
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in results], ["violation"] * 3)
        self.assertEqual([[c["name"] for c in r["checks"] if not c["passed"]]
                          for r in results],
                         [["previous chunks survive failed update"],
                          ["retry indexes all chunks", "repeated retry is idempotent"],
                          ["orphaned chunks after delete", "replacement retrieval top-k"]])

    def test_incomplete_has_priority_and_is_redacted(self):
        def error():
            raise RuntimeError("sensitive test marker")
        code, results = execute([Case("mismatch", lambda: [Check("x", 1, 0)]),
                                 Case("error", error)])
        self.assertEqual(code, 2)
        self.assertNotIn("sensitive test marker", str(results))
        self.assertEqual(results[1]["status"], "incomplete")

    def test_empty_case(self):
        self.assertEqual(execute([Case("empty", lambda: [])])[0], 2)
        self.assertEqual(execute([])[0], 2)


if __name__ == "__main__":
    unittest.main()
