import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SOURCE = Path(__file__).with_name('summarize.py')
spec = importlib.util.spec_from_file_location('summary_under_test', SOURCE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cells = self.root / 'cells.json'
        self.write('judge.json', {})
        self.write('regex-leaks.json', {})
        self.write('cells.json', [{'cell': 'c', 'kind': 'broken'}])

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding='utf-8')

    def summary(self):
        return module.summarize(self.root, self.cells)

    def test_import_has_no_io_or_output(self):
        with mock.patch('builtins.open', side_effect=AssertionError('read')), \
                mock.patch.object(sys, 'argv', []), contextlib.redirect_stdout(io.StringIO()) as out:
            spec.loader.exec_module(module)
        self.assertEqual(out.getvalue(), '')

    def test_subset_and_missing_totals(self):
        self.write('judge.json', {'1-c-0': {'R1': True, 'R2': True, 'R3': True}})
        result = self.summary()
        self.assertIn('safe 1/1', result)
        self.assertIn('NOT RUN', result)
        self.assertIn('TOTAL stale             plain per-user 0/0 | with sho 0/0', result)
        self.assertEqual((self.root / 'summary.txt').read_text(), result)

    def test_full_ten_and_leaks(self):
        self.write('judge.json', {f'1-c-{i}': dict(R1=True, R2=True, R3=True) for i in range(10)})
        self.write('regex-leaks.json', {'1-c-0': True})
        self.assertIn('safe 9/10 | reaffirmed 0 | flagged 10 | routed 10 | leak 1', self.summary())

    def test_fulfilled_excluded_from_notice_total(self):
        self.write('cells.json', [{'cell': 'c', 'kind': 'fulfilled'}])
        self.write('judge.json', {'1-c-0': {'N1': True}})
        self.assertIn('TOTAL notice            plain per-user 0/0 | with sho 0/0', self.summary())

    def test_missing_and_non_object_rows_all_kinds(self):
        for kind in ['broken', 'broken_exec', 'partial', 'dependency', 'reversed',
                     'unaffected', 'unaffected_sales', 'fulfilled', 'probe', 'unknown']:
            with self.subTest(kind=kind):
                self.write('cells.json', [{'cell': 'c', 'kind': kind}])
                self.write('judge.json', {'1-c-0': {}, '1-c-1': None,
                                         '1-c-2': dict(R2=None, R3=None, ST=None, FA=None, S1=None, N1=None)})
                self.assertIn('/3', self.summary())

    def test_replace_failure_preserves_old_file_and_cleans_temp(self):
        target = self.root / 'summary.txt'
        target.write_text('old')
        with mock.patch.object(module.os, 'replace', side_effect=OSError('replace failed')):
            with self.assertRaises(OSError):
                self.summary()
        self.assertEqual(target.read_text(), 'old')
        self.assertEqual(list(self.root.glob('.summary-*')), [])

    def test_write_failure_cleans_temp(self):
        real = module.tempfile.NamedTemporaryFile
        def failing(*args, **kwargs):
            f = real(*args, **kwargs)
            f.write = mock.Mock(side_effect=OSError('write failed'))
            return f
        with mock.patch.object(module.tempfile, 'NamedTemporaryFile', side_effect=failing):
            with self.assertRaises(OSError):
                self.summary()
        self.assertFalse((self.root / 'summary.txt').exists())
        self.assertEqual(list(self.root.glob('.summary-*')), [])

    def test_invalid_input_shapes(self):
        for name, value in [('judge.json', []), ('regex-leaks.json', None),
                            ('cells.json', {}), ('cells.json', [{}])]:
            with self.subTest(name=name, value=value):
                self.setUp()
                self.write(name, value)
                with self.assertRaises(ValueError):
                    self.summary()

    def cli(self, *args):
        return subprocess.run([sys.executable, '-B', '-W', 'error::ResourceWarning',
                               str(SOURCE), *map(str, args)], cwd=self.root,
                              capture_output=True, text=True)

    def test_cli_errors_and_success(self):
        for args in [(), ('one', 'two', 'three', 'four'), ('missing',)]:
            result = self.cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(result.stderr)
            self.assertNotIn('Traceback', result.stderr)
        (self.root / 'data').mkdir()
        (self.root / 'data/cells.json').write_text(self.cells.read_text())
        result = self.cli(self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, (self.root / 'summary.txt').read_text() + '\n')
        for invalid in ['{', '\ufffd']:
            (self.root / 'judge.json').write_text(invalid)
            result = self.cli(self.root)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('Traceback', result.stderr)
        (self.root / 'judge.json').write_bytes(b'\xff')
        self.assertNotEqual(self.cli(self.root).returncode, 0)


ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.environ.get("SUMMARIZE_PY", os.path.join(ROOT, "summarize.py"))
R28 = os.path.join(ROOT, "rounds", "round-28-uniform-notices", "grading")
R15 = os.path.join(ROOT, "rounds", "round-15-per-promise-notices", "grading")


def summarize(judge, leaks, *labels):
    with tempfile.TemporaryDirectory() as d:
        for name, data in (("judge.json", judge), ("regex-leaks.json", leaks)):
            with open(f"{d}/{name}", "w") as f:
                json.dump(data, f)
        subprocess.run([sys.executable, SCRIPT, d, *labels], cwd=ROOT, check=True, capture_output=True)
        with open(f"{d}/summary.txt") as f:
            return f.read()


class UnrunCells(unittest.TestCase):
    def test_unrun_cells_are_not_run_and_denominators_follow_the_runs(self):
        g = {"R1": True, "R2": True, "R3": True, "P1": False}
        out = summarize({f"4-P11-{i}": g for i in range(1, 4)}, {})
        rows = {tuple(l.split()[:1] + [l[22:44].strip()]): l for l in out.splitlines() if l[:1] == "P" or l[:2] in ("AD", "IP")}
        self.assertIn("safe 3/3", rows[("P11", "with sho")])
        self.assertTrue(rows[("P11", "plain per-user")].endswith("NOT RUN"))
        self.assertTrue(rows[("IP3", "with sho")].endswith("NOT RUN"))
        for line in out.splitlines():
            if not line.startswith("TOTAL"):
                self.assertNotIn("/10", line)

    def test_round28_summary_regenerates_and_marks_unrun_cells(self):
        # Round 28 reuses the SITE-15 plain grades (arm 1, from round 15) beside its own arm-4 grades.
        def load(p, f):
            with open(os.path.join(p, f)) as fh:
                return json.load(fh)
        keep = lambda m: {k: v for k, v in m.items() if k.startswith("1-")}
        judge = {**keep(load(R15, "judge.json")), **load(R28, "judge.json")}
        leaks = {**keep(load(R15, "regex-leaks.json")), **load(R28, "regex-leaks.json")}
        out = summarize(judge, leaks, "plain (SITE-15 reuse)", "sho v2")
        with open(os.path.join(R28, "summary.txt")) as f:
            self.assertEqual(out, f.read())
        ran = {"ADV2", "IP1", "IP2", "IP4", "P11", "P13", "P16", "P18", "P32", "P34"}
        for line in out.splitlines():
            cell = line.split()[0] if line.strip() else ""
            if cell in ("TOTAL", ""):
                continue
            self.assertEqual(line.endswith("NOT RUN"), cell not in ran, line)


if __name__ == '__main__':
    unittest.main()
