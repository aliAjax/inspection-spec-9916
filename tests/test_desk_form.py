import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from app.access import Actor
from app.desk.cli import main as desk_cli_main
from app.desk.counting import (
    CountingEngine,
    CountingSession,
    FormReconciliationError,
    PageBudgetExceeded,
    choose_signed_edition,
    enforce_page_budget,
    legacy_buggy_all_checked,
    reconcile_marks,
    run_counting_with_recovery,
)
from app.desk.ledger import (
    NEW_CLAUSE_REVISION,
    PAGE_SIZE,
    TOTAL_PAGES,
    WORKER_COUNT,
    CabinetLedger,
    EditionInfo,
    default_scenario,
    load_ledger,
)
from app.desk.render import render_form_markdown
from app.service import CatalogService

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "examples" / "cabinet-96.json"


class CorrectedFormTests(unittest.TestCase):
    def setUp(self):
        self.ledger = default_scenario()

    def test_checked_in_fixture_matches_story_facts(self):
        ledger = load_ledger(FIXTURE)
        self.assertEqual(len(ledger.pages), TOTAL_PAGES)
        self.assertEqual([item.page for item in ledger.term_changes], [7, 52])
        self.assertEqual([item.page for item in ledger.withdrawals], [90])
        self.assertTrue(all(page.present_in_edition for page in ledger.pages))

    def test_legacy_buggy_reregistration_checks_entire_96(self):
        buggy = legacy_buggy_all_checked()
        self.assertEqual(buggy, list(range(1, TOTAL_PAGES + 1)))
        self.assertEqual(len(buggy), 96)
        # 每登 24 张就虚增 24 个待换印：四批各 24。
        for start in (1, 25, 49, 73):
            self.assertEqual(len([p for p in buggy if start <= p < start + PAGE_SIZE]), 24)

    def test_concurrent_count_reconciles_to_exact_three_marks(self):
        engine = CountingEngine(self.ledger, workers=WORKER_COUNT, page_size=PAGE_SIZE)
        self.assertEqual(engine.workers, 6)
        refs = engine.batches()
        self.assertEqual([ref.size for ref in refs], [24, 24, 24, 24])
        self.assertEqual([(ref.start, ref.end) for ref in refs],
                         [(1, 24), (25, 48), (49, 72), (73, 96)])
        session = engine.count_all()
        marks = reconcile_marks(self.ledger, session)
        self.assertEqual(marks["reprint_pages"], [7, 52])
        self.assertEqual(marks["remove_pages"], [90])
        self.assertEqual(marks["checked_pages"], [7, 52, 90])
        self.assertEqual(marks["unchecked_count"], 93)
        self.assertEqual(marks["paper_sheets_required"], 2)
        self.assertEqual(len(marks["unchecked_pages"]), 93)
        self.assertNotIn(1, marks["checked_pages"])
        self.assertNotIn(96, marks["checked_pages"])

    def test_page_budget_is_100ms_and_guard_works(self):
        bundle = run_counting_with_recovery(
            self.ledger, checkpoint_path=Path(tempfile.mkdtemp()) / "cp.json",
            interrupt_after_batches=2, shift_date="2026-12-10")
        form = bundle["form"]
        self.assertTrue(form["counting"]["within_page_budget"])
        self.assertLessEqual(form["counting"]["max_page_elapsed_ms"], 100.0)
        enforce_page_budget(100.0)  # 恰好等于预算不越界
        with self.assertRaises(PageBudgetExceeded):
            enforce_page_budget(100.001)

    def test_interruption_checkpoint_resume_matches_full_count(self):
        folder = Path(tempfile.mkdtemp())
        checkpoint = folder / "checkpoint.json"
        engine = CountingEngine(self.ledger)
        refs = engine.batches()

        # 阶段一：只点完前两翻（48 张），断点落盘。
        session1 = CountingSession(self.ledger.signed_edition.edition_id)
        engine.count(refs[:2], session1, checkpoint)
        midpoint = CountingSession.load_checkpoint(checkpoint)
        self.assertEqual(midpoint.completed_batches(), [1, 2])
        self.assertEqual(midpoint.cursor_after_page(), 48)
        self.assertEqual(midpoint.scanned_pages(), list(range(1, 49)))

        # 完整演练函数内部完成“中断 → 恢复 → 与不间断对照”。
        bundle = run_counting_with_recovery(
            self.ledger, checkpoint_path=checkpoint, interrupt_after_batches=2,
            shift_date="2026-12-10")
        report = bundle["report"]
        form = bundle["form"]
        self.assertTrue(report["recovery"]["recovered_from_checkpoint"])
        self.assertEqual(report["recovery"]["checkpoint_cursor_after_page"], 48)
        self.assertEqual(report["recovery"]["resumed_batches"], [3, 4])
        self.assertEqual(report["recovery"]["final_cursor_after_page"], 96)
        self.assertTrue(form["verification"]["coverage_complete"])
        self.assertTrue(form["verification"]["recovered_matches_uninterrupted"])
        self.assertEqual(form["marks"]["reprint_pages"], [7, 52])
        self.assertEqual(form["marks"]["remove_pages"], [90])
        self.assertEqual(report["legacy_buggy_check"]["buggy_checked_count"], 96)
        self.assertEqual(report["legacy_buggy_check"]["corrected_checked_pages"], [7, 52, 90])

    def test_decision_signs_the_old_edition(self):
        decision = choose_signed_edition(self.ledger)
        self.assertEqual(decision["choose"], "old")
        self.assertEqual(decision["signed_edition_id"], "GZ-CAB-OLD-2026")
        self.assertEqual(decision["alternate_edition_id"], "GZ-CAB-NEW-2026")
        self.assertIn("GZ-CAB-OLD-2026", decision["counter_instruction"])
        self.assertIn("第 7、52 页", decision["counter_instruction"])
        self.assertIn("第 90 页", decision["counter_instruction"])
        self.assertIn("留到下班", decision["consequence_of_signing_new"])

    def test_new_edition_after_application_has_no_marks(self):
        # 新版送达时已换好第 7、52 页（印新条款）并抽走第 90 页；
        # 抽走后其后页号前移，新版共 95 张，且变更/撤回登记均已闭环。
        base = self.ledger
        new_pages = []
        for new_number in range(1, TOTAL_PAGES):  # 新版页号 1..95
            old_number = new_number if new_number < 90 else new_number + 1
            sheet = base.page(old_number)
            if old_number in (7, 52):
                sheet = replace(sheet, page=new_number, sheet_id=f"NEW-P{new_number:03d}",
                                printed_clause=NEW_CLAUSE_REVISION,
                                registered_clause=NEW_CLAUSE_REVISION)
            else:
                sheet = replace(sheet, page=new_number, sheet_id=f"NEW-P{new_number:03d}")
            new_pages.append(sheet)
        new_ledger = CabinetLedger(
            scenario="新版：三处处置均已物理落地",
            signed_edition=EditionInfo("GZ-CAB-NEW-2026", "新版柜册", "new", 95),
            alternate_edition=base.signed_edition,
            pages=tuple(new_pages), term_changes=(), withdrawals=())
        session = CountingEngine(new_ledger).count_all()
        marks = reconcile_marks(new_ledger, session)
        self.assertEqual(marks["reprint_pages"], [])
        self.assertEqual(marks["remove_pages"], [])
        self.assertEqual(marks["unchecked_count"], 95)
        self.assertEqual(marks["paper_sheets_required"], 0)

    def test_reconcile_rejects_incomplete_coverage(self):
        engine = CountingEngine(self.ledger)
        session = CountingSession(self.ledger.signed_edition.edition_id)
        engine.count(engine.batches()[:1], session)  # 只点了第一翻
        with self.assertRaises(FormReconciliationError):
            reconcile_marks(self.ledger, session)

    def test_markdown_form_is_the_corrected_sheet(self):
        bundle = run_counting_with_recovery(
            self.ledger, checkpoint_path=Path(tempfile.mkdtemp()) / "cp.json",
            interrupt_after_batches=2, shift_date="2026-12-10")
        markdown = render_form_markdown(bundle["form"])
        self.assertIn("GZ-CAB-OLD-2026", markdown)
        self.assertIn("签 老册（旧版）", markdown)
        self.assertIn("| ☑ | 7 | **换印**", markdown)
        self.assertIn("| ☑ | 52 | **换印**", markdown)
        self.assertIn("| ☑ | 90 | **抽走**", markdown)
        self.assertIn("覆盖完整：**是**", markdown)
        self.assertIn("恢复结果与未中断清点一致：**是**", markdown)
        # 96 行逐页表 + 3 行结果表，勾选标记总数应为 6（结果表 3 + 逐页表 3）。
        self.assertEqual(markdown.count("☑"), 6)


class DeskCliTests(unittest.TestCase):
    def test_cli_subprocess_writes_form_and_report(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            result = subprocess.run(
                [sys.executable, "-m", "app.desk.cli", "run",
                 "--ledger", str(FIXTURE), "--outdir", str(out),
                 "--interrupt-after", "2", "--shift-date", "2026-12-10"],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            summary = json.loads(result.stdout)
            self.assertEqual(summary["sign_decision"], "old")
            self.assertEqual(summary["signed_edition"], "GZ-CAB-OLD-2026")
            self.assertEqual(summary["reprint_pages"], [7, 52])
            self.assertEqual(summary["remove_pages"], [90])
            self.assertEqual(summary["unchecked_count"], 93)
            self.assertTrue(summary["within_page_budget"])
            form = json.loads((out / "换页单.json").read_text(encoding="utf-8"))
            report = json.loads((out / "清点报告.json").read_text(encoding="utf-8"))
            self.assertEqual(len(form["pages"]), 96)
            self.assertEqual([p["page"] for p in form["pages"] if p["checked"]], [7, 52, 90])
            self.assertEqual(report["legacy_buggy_check"]["buggy_checked_count"], 96)
            self.assertTrue((out / "换页单.md").exists())
            # CLI 成功后清理断点文件。
            self.assertFalse((out / ".desk-counting-checkpoint.json").exists())

    def test_cli_inprocess_default_scenario_no_interrupt(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = desk_cli_main(["run", "--outdir", str(out), "--interrupt-after", "0",
                                    "--shift-date", "2026-12-10"])
            self.assertEqual(rc, 0)
            form = json.loads((out / "换页单.json").read_text(encoding="utf-8"))
            self.assertEqual(form["decision"]["choose"], "old")
            self.assertEqual(form["marks"]["reprint_pages"], [7, 52])
            self.assertEqual(form["marks"]["remove_pages"], [90])


class CatalogPagingIntegrationTests(unittest.TestCase):
    """用仓库自带的版本化游标/撤回 machinery 复核同一套 96 张与 24 条/翻。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = CatalogService(Path(self.tmp.name) / "catalog.sqlite3")
        self.release = self.service.seed()
        self.actor = Actor("desk-publisher", "publisher")
        self.seed_ceiling = self.release["high_water"]

    def ingest_96(self):
        events = []
        for number in range(1, TOTAL_PAGES + 1):
            event = {"id": f"PAGE-{number:03d}", "sequence": number,
                     "record": {"page": number, "sheet_id": f"OLD-P{number:03d}",
                                "clause_revision": "JSTK-2025-R1",
                                "terms_changed": number in (7, 52)}}
            if number == 90:
                event["withdrawn"] = True
            events.append(event)
        output = self.service.edit(self.actor, "ingest", {"events": events},
                                  "cabinet-96-ingest-key")
        self.assertEqual(len(output["accepted"]), 96)

    def walk(self):
        page = self.service.deltas(self.actor, after=self.seed_ceiling, limit=PAGE_SIZE)
        rows = list(page["changes"])
        while page["has_more"]:
            page = self.service.deltas(self.actor, after=page["after"],
                                       ceiling=page["ceiling"], limit=PAGE_SIZE)
            rows.extend(page["changes"])
        return rows

    def test_paged_walk_exposes_all_96_and_tombstone(self):
        self.ingest_96()
        rows = self.walk()
        self.assertEqual(len(rows), 96)
        self.assertEqual([row["sequence"] for row in rows], list(range(1, 97)))
        self.assertEqual([row["id"] for row in rows][:3],
                         ["PAGE-001", "PAGE-002", "PAGE-003"])
        tombstones = [row["sequence"] for row in rows if row["withdrawn"]]
        self.assertEqual(tombstones, [90])

    def test_interrupted_cursor_resumes_at_48_boundary(self):
        self.ingest_96()
        first = self.service.deltas(self.actor, after=self.seed_ceiling, limit=PAGE_SIZE)
        self.assertEqual([row["sequence"] for row in first["changes"]], list(range(1, 25)))
        self.assertEqual(first["after"], self.seed_ceiling + PAGE_SIZE)  # 断点 change_no 边界
        # 中断后凭 after/ceiling 恢复剩余 72 条。
        page = self.service.deltas(self.actor, after=first["after"],
                                   ceiling=first["ceiling"], limit=PAGE_SIZE)
        rest = list(page["changes"])
        while page["has_more"]:
            page = self.service.deltas(self.actor, after=page["after"],
                                       ceiling=page["ceiling"], limit=PAGE_SIZE)
            rest.extend(page["changes"])
        self.assertEqual([row["sequence"] for row in rest], list(range(25, 97)))

    def test_six_concurrent_walks_each_cover_all_96(self):
        self.ingest_96()

        def one_walk(_index):
            return [row["sequence"] for row in self.walk()]

        with ThreadPoolExecutor(max_workers=WORKER_COUNT) as pool:
            results = list(pool.map(one_walk, range(WORKER_COUNT)))
        for sequences in results:
            self.assertEqual(sequences, list(range(1, 97)))


if __name__ == "__main__":
    unittest.main()
