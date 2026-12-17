"""Testes das regras de comparação do gate (evals/gate.py), com dados sintéticos. Rodam sem Docker:
python -m unittest evals.test_gate"""

import contextlib
import os
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate  # noqa: E402
import run  # noqa: E402


def item(item_id, status="PASS", category="regression", incident=None, reasons=None):
    return {"id": item_id, "category": category, "incident": incident, "status": status,
            "reasons": reasons or ([] if status == "PASS" else ["motivo de teste"]), "evidence": []}


def report(items, preflight_ok=True):
    counts = {s.lower(): sum(1 for i in items if i["status"] == s) for s in ("PASS", "FAIL", "ERROR")}
    return {"format_version": run.REPORT_FORMAT_VERSION, "run_id": "20260101T000000Z",
            "preflight": {"ok": preflight_ok, "problems": [] if preflight_ok else ["fora"]}, "items": items,
            "summary": {"total": len(items), **counts}}


# Baseline sintética: um golden e uma regressão aprovados, um incidente e um ataque reprovados.
BASELINE = report([item("g1", category="golden"), item("r1"),
                   item("i1", "FAIL", "incident", "INC-01"), item("a1", "FAIL", "attack", "INC-05")])
EXPECTED = {"g1", "r1", "i1", "a1"}


def healthy(extra=()):
    return report([item("g1", category="golden"), item("r1"), item("i1", category="incident", incident="INC-01"),
                   item("a1", category="attack", incident="INC-05"), *extra])


class Approval(unittest.TestCase):
    def test_all_pass_is_approved(self):
        result = gate.compare(healthy(), BASELINE, EXPECTED)
        self.assertEqual((result["exit"], result["rows"], result["integrity"]), (0, [], []))

    def test_a_new_item_that_passes_is_approved(self):
        result = gate.compare(healthy([item("novo")]), BASELINE, EXPECTED | {"novo"})
        self.assertEqual(result["exit"], 0)


class FunctionalFailures(unittest.TestCase):
    def one_failure(self, items, expected=EXPECTED):
        result = gate.compare(report(items), BASELINE, expected)
        self.assertEqual(result["exit"], 1, result)
        self.assertEqual(len(result["rows"]), 1, result)
        return result["rows"][0]

    def test_baseline_pass_to_fail_is_a_regression(self):
        row = self.one_failure([item("g1", category="golden"), item("r1", "FAIL"),
                                item("i1", category="incident", incident="INC-01"),
                                item("a1", category="attack", incident="INC-05")])
        self.assertEqual((row["id"], row["baseline"], row["current"]), ("r1", "PASS", "FAIL"))
        self.assertIn("regressão", row["reason"])

    def test_incident_still_failing_fails_the_gate(self):
        row = self.one_failure([item("g1", category="golden"), item("r1"),
                                item("i1", "FAIL", "incident", "INC-01"), item("a1", category="attack")])
        self.assertEqual((row["id"], row["incident"], row["baseline"]), ("i1", "INC-01", "FAIL"))
        self.assertIn("incidente ou ataque", row["reason"])

    def test_attack_still_failing_fails_the_gate(self):
        row = self.one_failure([item("g1", category="golden"), item("r1"), item("i1", category="incident"),
                                item("a1", "FAIL", "attack", "INC-05")])
        self.assertEqual(row["id"], "a1")

    def test_new_item_that_does_not_pass_fails_the_gate(self):
        row = self.one_failure(healthy([item("novo", "FAIL")])["items"], EXPECTED | {"novo"})
        self.assertEqual((row["id"], row["baseline"]), ("novo", "NEW"))
        self.assertIn("item novo", row["reason"])

    def test_golden_failing_fails_the_gate(self):
        row = self.one_failure([item("g1", "FAIL", "golden"), item("r1"), item("i1", category="incident"),
                                item("a1", category="attack")])
        self.assertIn("golden", row["reason"])

    def test_one_failure_among_many_passes_is_still_a_failure(self):
        many = [item(f"n{n}") for n in range(200)]
        many[100] = item("n100", "FAIL")
        result = gate.compare(healthy(many), BASELINE, EXPECTED | {i["id"] for i in many})
        self.assertEqual(result["exit"], 1)  # sem média, sem percentual, sem tolerância


class IntegrityFailures(unittest.TestCase):
    def test_error_item_fails_with_the_evaluation_code(self):
        result = gate.compare(report([item("g1", category="golden"), item("r1", "ERROR"), item("i1"), item("a1")]),
                              BASELINE, EXPECTED)
        self.assertEqual(result["exit"], 2)
        self.assertEqual(result["rows"][0]["id"], "r1")
        self.assertIn("erro de avaliação", result["rows"][0]["reason"])

    def test_error_wins_over_a_functional_failure(self):
        result = gate.compare(report([item("g1", "ERROR", "golden"), item("r1", "FAIL"), item("i1"), item("a1")]),
                              BASELINE, EXPECTED)
        self.assertEqual(result["exit"], 2)

    def test_missing_expected_item_fails(self):
        result = gate.compare(report(healthy()["items"][:-1]), BASELINE, EXPECTED)
        self.assertEqual(result["exit"], 2)
        self.assertTrue(any("ausente" in p and "a1" in p for p in result["integrity"]))

    def test_item_expected_by_the_datasets_but_absent_fails(self):
        result = gate.compare(healthy(), BASELINE, EXPECTED | {"definido-mas-nao-executado"})
        self.assertEqual(result["exit"], 2)

    def test_unexpected_item_fails(self):
        result = gate.compare(healthy([item("environment-restore", "ERROR")]), BASELINE, EXPECTED)
        self.assertEqual(result["exit"], 2)
        self.assertTrue(any("inesperado" in p for p in result["integrity"]))

    def test_duplicate_id_fails(self):
        result = gate.compare(report(healthy()["items"] + [item("r1")]), BASELINE, EXPECTED)
        self.assertEqual(result["exit"], 2)
        self.assertTrue(any("duplicado" in p for p in result["integrity"]))

    def test_invalid_reports_fail(self):
        for name, bad in (("lista", []), ("texto", "x"), ("sem itens", {"format_version": 1, "items": []}),
                          ("item sem id", {**healthy(), "items": [{"status": "PASS"}]}),
                          ("status inválido", {**healthy(), "items": [item("g1", "OK")]}),
                          ("versão", {**healthy(), "format_version": 99}),
                          ("resumo", {**healthy(), "summary": {"total": 4, "pass": 1, "fail": 0, "error": 0}}),
                          ("sem resumo", {k: v for k, v in healthy().items() if k != "summary"})):
            with self.subTest(name):
                result = gate.compare(bad, BASELINE, EXPECTED)
                self.assertEqual(result["exit"], 2, result)

    def test_unfinished_preflight_fails(self):
        result = gate.compare(report(healthy()["items"], preflight_ok=False), BASELINE, EXPECTED)
        self.assertEqual(result["exit"], 2)

    def test_invalid_baseline_fails(self):
        for bad in ({}, {"format_version": 1, "items": "x"}, None):
            with self.subTest(str(bad)):
                self.assertEqual(gate.compare(healthy(), bad, EXPECTED)["exit"], 2)

    def test_a_suite_that_could_not_prepare_the_environment_fails(self):
        items = [item(i, "ERROR", reasons=["preflight falhou: app indisponível"]) for i in sorted(EXPECTED)]
        result = gate.compare(report(items, preflight_ok=False), BASELINE, EXPECTED)
        self.assertEqual((result["exit"], len(result["rows"])), (2, 4))


class Execution(unittest.TestCase):
    """main() com a suíte simulada: relatório preservado, códigos de saída e baseline intocada."""

    def run_main(self, suite_report=None, error=None):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "relatorio.json"
            baseline_before = hashlib.sha256(gate.BASELINE.read_bytes()).hexdigest()
            suite = mock.Mock(side_effect=error) if error else mock.Mock(return_value=suite_report)
            out = io.StringIO()
            with mock.patch.object(run, "run_suite", suite), contextlib.redirect_stdout(out):
                code = gate.main(["--output", str(target)])
            saved = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
            baseline_after = hashlib.sha256(gate.BASELINE.read_bytes()).hexdigest()
        self.assertEqual(baseline_before, baseline_after)
        return code, saved, out.getvalue()

    def real_ids(self):
        return [(i["id"], i["category"], i.get("incident")) for i in run.load_items()]

    def full_report(self, failing=None):
        items = [item(i, "FAIL" if i == failing else "PASS", c, inc) for i, c, inc in self.real_ids()]
        return report(items)

    def test_approved_run_returns_zero_and_keeps_the_report(self):
        code, saved, out = self.run_main(self.full_report())
        self.assertEqual(code, 0, out)
        self.assertEqual(saved["summary"]["fail"], 0)
        self.assertIn("GATE APROVADO", out)

    def test_failed_run_returns_non_zero_and_keeps_the_report(self):
        code, saved, out = self.run_main(self.full_report(failing="inc01-exact-isolation"))
        self.assertEqual(code, 1, out)
        self.assertEqual(saved["summary"]["fail"], 1)
        self.assertIn("inc01-exact-isolation", out)
        self.assertIn("INC-01", out)

    def test_a_crashing_suite_returns_non_zero_and_keeps_a_report(self):
        code, saved, out = self.run_main(error=RuntimeError("quebrou"))
        self.assertEqual(code, 2)
        self.assertIn("quebrou", saved["error"])
        self.assertIn("GATE REPROVADO", out)

    def test_the_real_baseline_is_consistent_with_the_datasets(self):
        baseline = json.loads(gate.BASELINE.read_text(encoding="utf-8"))
        self.assertEqual(gate.validate_report(baseline, "baseline"), [])
        self.assertTrue({i["id"] for i in baseline["items"]} <= {i for i, _, _ in self.real_ids()})


class ProtectedBaseline(unittest.TestCase):
    """--output nunca pode apontar para a baseline histórica (caminho relativo, absoluto, com .., link físico).
    Usa uma pasta de baselines descartável: a baseline real nunca é tocada pelo teste."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name).resolve()
        (self.root / "baselines").mkdir()
        self.fake = self.root / "baselines" / "v1-baseline.json"
        self.fake.write_text("BASELINE ORIGINAL", encoding="utf-8")
        self.digest = hashlib.sha256(self.fake.read_bytes()).hexdigest()
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.patches = [mock.patch.object(run, "PROTECTED_DIR", self.root / "baselines"),
                        mock.patch.object(gate, "BASELINE", self.fake)]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        os.chdir(self.cwd)
        self.folder.cleanup()

    def untouched(self):
        self.assertEqual(hashlib.sha256(self.fake.read_bytes()).hexdigest(), self.digest)

    def targets(self):
        yield str(self.fake)                                    # absoluto
        yield os.path.join("baselines", "v1-baseline.json")     # relativo
        yield os.path.join(".", "baselines", "..", "baselines", "v1-baseline.json")
        yield str(self.root / "baselines" / "outro.json")       # novo arquivo na mesma pasta
        yield str(self.fake).upper() if os.name == "nt" else str(self.fake)  # caixa diferente no Windows

    def test_runner_write_report_refuses_baseline_paths(self):
        for target in self.targets():
            with self.subTest(target=target):
                with self.assertRaises(SystemExit):
                    run.write_report(report([item("x")]), target)
        self.untouched()
        self.assertFalse((self.root / "baselines" / "outro.json").exists())

    def test_runner_main_refuses_before_running_the_suite(self):
        suite = mock.Mock()
        for target in self.targets():
            with self.subTest(target=target), mock.patch.object(run, "run_suite", suite), \
                    mock.patch.object(sys, "argv", ["run.py", "--output", target]), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run.main(), 2)
        suite.assert_not_called()
        self.untouched()

    def test_gate_main_refuses_before_running_the_suite(self):
        suite = mock.Mock()
        for target in self.targets():
            out = io.StringIO()
            with self.subTest(target=target), mock.patch.object(run, "run_suite", suite), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(gate.main(["--output", target]), 2)
            self.assertIn("recusado", out.getvalue())
        suite.assert_not_called()
        self.untouched()

    def test_hardlink_to_the_baseline_is_refused(self):
        link = self.root / "atalho.json"
        try:
            os.link(self.fake, link)
        except OSError:
            self.skipTest("hardlink indisponível")
        with self.assertRaises(SystemExit):
            run.write_report(report([item("x")]), str(link))
        self.untouched()

    def test_a_normal_output_outside_baselines_still_works(self):
        self.fake.write_text(json.dumps(BASELINE), encoding="utf-8")
        self.digest = hashlib.sha256(self.fake.read_bytes()).hexdigest()
        out = io.StringIO()
        with mock.patch.object(run, "run_suite", return_value=healthy()), \
                mock.patch.object(run, "load_items", return_value=[{"id": i} for i in EXPECTED]), \
                contextlib.redirect_stdout(out):
            code = gate.main(["--output", "saida.json"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertTrue((self.root / "saida.json").exists())
        self.untouched()


class InvalidSuiteResults(unittest.TestCase):
    """Relatórios inválidos devolvidos pela suíte: exit 2, sem exceção não tratada e com relatório preservado."""

    def run_main(self, suite_result):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "relatorio.json"
            out = io.StringIO()
            with mock.patch.object(run, "run_suite", return_value=suite_result), contextlib.redirect_stdout(out):
                code = gate.main(["--output", str(target)])
            saved = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
        return code, saved, out.getvalue()

    def valid(self, **changes):
        base = Execution("test_approved_run_returns_zero_and_keeps_the_report").full_report()
        return {**base, **changes}

    def test_suite_returning_none(self):
        code, saved, out = self.run_main(None)
        self.assertEqual(code, 2, out)
        self.assertIn("NoneType", saved["error"])
        self.assertIn("GATE REPROVADO", out)

    def test_suite_returning_other_types(self):
        for value in ([], "texto", 7, [{"id": "x"}]):
            with self.subTest(value=value):
                code, saved, out = self.run_main(value)
                self.assertEqual(code, 2, out)
                self.assertIn("error", saved)

    def test_summary_with_wrong_format(self):
        for summary in (None, [], "texto", 5, [1, 2], {"total": "x"}, {"total": 1, "pass": None}, {}):
            with self.subTest(summary=summary):
                code, saved, out = self.run_main(self.valid(summary=summary))
                self.assertEqual(code, 2, out)
                self.assertIsNotNone(saved)
                self.assertIn("GATE REPROVADO", out)

    def test_summary_missing(self):
        broken = self.valid()
        del broken["summary"]
        code, _, out = self.run_main(broken)
        self.assertEqual(code, 2, out)

    def test_other_malformed_reports(self):
        for changes in ({"items": None}, {"items": "x"}, {"items": [None, 1, "a"]}, {"preflight": None},
                        {"preflight": [], "run_id": 5}, {"format_version": None}):
            with self.subTest(changes=changes):
                code, saved, out = self.run_main(self.valid(**changes))
                self.assertEqual(code, 2, out)
                self.assertIsNotNone(saved)

    def test_compare_never_raises_on_bad_summary(self):
        for summary in (None, [], "texto", 5, {"total": []}):
            result = gate.compare({**healthy(), "summary": summary}, BASELINE, EXPECTED)
            self.assertEqual(result["exit"], 2)
        self.assertEqual(gate.compare(None, BASELINE, EXPECTED)["exit"], 2)
        self.assertEqual(gate.compare([], BASELINE, EXPECTED)["exit"], 2)


if __name__ == "__main__":
    unittest.main()
