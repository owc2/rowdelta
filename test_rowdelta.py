import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rowdelta import compare


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.b = (Path(tmp.name) / name for name in ("old.csv", "new.csv"))
        self.a.write_text('id,team,note\n01,A,"x,y"\n02,B,z\n', encoding="utf8")

    def diff(self, data, keys=("id",)):
        self.b.write_text(data, encoding="utf8", newline="")
        return compare(self.a, self.b, keys)

    def test_reorder_and_bom(self):
        self.assertFalse(any(self.diff('\ufeffteam,id,note\nB,02,z\nA,01,"x,y"\n').values()))

    def test_schema_and_cells(self):
        r = self.diff("id,team,qty\n01,C,6\n03,B,8\n")
        self.assertEqual(r["added"][0]["id"], "03")
        self.assertEqual(r["removed"][0]["id"], "02")
        self.assertEqual(r["lost_columns"], ["note"])
        self.assertEqual(r["new_columns"], ["qty"])
        self.assertEqual(r["changed"][0]["fields"], {"team": {"from": "A", "to": "C"}})

    def test_composite_key_and_newlines(self):
        r = self.diff('id,team,note\n01,A,"x\ny"\n01,B,z\n', ("team", "id"))
        self.assertEqual(r["changed"][0]["fields"]["note"]["to"], "x\ny")

    def test_duplicate_after_match_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "line 4"):
            self.diff("id,team\n01,A\n02,B\n01,C\n")

    def test_results_stay_sorted_when_new_rows_are_interleaved(self):
        result = self.diff("id,team\n04,D\n02,Z\n03,C\n01,X\n")
        self.assertEqual([r["id"] for r in result["added"]], ["03", "04"])
        self.assertEqual([r["key"]["id"] for r in result["changed"]], ["01", "02"])

    def test_invalid_data(self):
        for data in ["id,id\n1,1", "id,b\n1", "id\n1\n1", "id,b\n,3", "x\n1"]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.diff(data)

    def test_csv_error_location(self):
        cli = [sys.executable, str(Path(__file__).with_name("rowdelta.py"))]
        for broken, data, line in [
            (self.a, 'id,"team"x\n', 1),
            (self.b, 'id,note\n01,ok\n02,"open\nstill open', 4),
            (self.b, 'id,note\n\n01,"x"bad\n', 3),
        ]:
            with self.subTest(path=broken, line=line):
                self.a.write_text("id\n01\n", encoding="utf8")
                self.b.write_text("id\n01\n", encoding="utf8")
                broken.write_text(data, encoding="utf8")
                result = subprocess.run(
                    [*cli, str(self.a), str(self.b), "-k", "id", "--check", "--json"],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(f"{broken} line {line}", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_json_cli_preserves_format_and_check_status(self):
        report = self.diff('id,team,note\n01,A,"café\nnext"\n03,B,z\n')
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("rowdelta.py")),
             str(self.a), str(self.b), "-k", "id", "--json", "--check"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, json.dumps(report, indent=2, sort_keys=True) + "\n")

    def assert_disk_matches(self, keys, code):
        try:
            import sqlite3
        except ImportError:
            self.skipTest("Python lacks sqlite3")
        cmd = [sys.executable, str(Path(__file__).with_name("rowdelta.py")),
               str(self.a), str(self.b), "--check"]
        for key in keys:
            cmd.extend(["-k", key])
        for mode in [[], ["--json"]]:
            with self.subTest(mode=mode):
                normal = subprocess.run(cmd + mode, capture_output=True)
                disk = subprocess.run(cmd + mode + ["--disk"], capture_output=True)
                self.assertEqual(normal.returncode, code)
                self.assertEqual(disk.returncode, code, disk.stderr)
                self.assertEqual(disk.stdout, normal.stdout)
                self.assertEqual(disk.stderr, normal.stderr)

    def test_disk_composite_keys_and_sort_order(self):
        self.a.write_text('id,team,note,old\na,b,c,1\na!,b,x,2\nx,y,remove,3\n', encoding="utf8")
        self.b.write_text('team,id,note,new\nb,a!,Y,2\nb,a,"line\n2",3\n'
                          'b,é,1,2\nb,aa,1,2\nb,a\x00,1,2\n!,ab,1,2\n', encoding="utf8")
        self.assert_disk_matches(["team", "id"], 1)

    def test_disk_equal_and_schema_only(self):
        self.b.write_text('team,note,id\nB,z,02\nA,"x,y",01\n', encoding="utf8")
        self.assert_disk_matches(["id"], 0)
        self.b.write_text("id,team\n01,A\n02,B\n", encoding="utf8")
        self.assert_disk_matches(["id"], 1)

    def test_disk_invalid_input_before_output(self):
        for data in ["id\n01\n02\n01", "id\n03\n03", 'id\n01\n"bad', "id\n01\n "]:
            self.b.write_text(data, encoding="utf8")
            self.assert_disk_matches(["id"], 2)
        self.a.write_text("id\n01\n01", encoding="utf8")
        self.assert_disk_matches(["id"], 2)

    def test_cli_field_limit(self):
        import csv
        size = csv.field_size_limit() + 1
        self.a.write_text('id,note\n01,"' + 'é' * size + '"\n', encoding="utf8")
        cmd = [sys.executable, str(Path(__file__).with_name("rowdelta.py")),
               str(self.a), str(self.a), "-k", "id", "--json", "--check"]
        for limit in [None, 0, -1, size - 1, 10**40, size]:
            with self.subTest(limit=limit):
                flags = [] if limit is None else ["--field-limit", str(limit)]
                result = subprocess.run(cmd + flags, capture_output=True, text=True)
                if limit == size:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(any(json.loads(result.stdout).values()))
                else:
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, "")
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertIn("--field-limit", result.stderr)

    def test_check_mode(self):
        self.diff("id\n01\n")
        cli = [sys.executable, str(Path(__file__).with_name("rowdelta.py")), str(self.a)]
        for path, code in [(self.a, 0), (self.b, 1)]:
            result = subprocess.run([*cli, str(path), "-k", "id", "--check"], capture_output=True)
            self.assertEqual(result.returncode, code)


if __name__ == "__main__":
    unittest.main()
