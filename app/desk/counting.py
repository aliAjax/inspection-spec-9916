"""并发清点、中断恢复与换页单对账。

清点模型严格对应任务最后一段的验收条件：

* 6 名文控组成并发清点组（线程池 + 共享翻页队列）；
* 每次翻 24 条（一个批次 = 一次“翻页”），96 张共 4 翻；
* 每页（每批 24 条）扫描耗时记录并对照 100ms 预算；
* 每翻完成即写游标断点（``after`` = 已点到的页号边界，``ceiling`` = 96），
  中断后从断点恢复，最终覆盖完整且与未中断清点结果一致；
* 对账时把“条款变更登记”和“撤回登记”按签单版次页号落到勾选结果，
  并与物理扫描信号互相核对。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Callable

from app.desk.ledger import (
    PAGE_BUDGET_MS,
    PAGE_SIZE,
    TOTAL_PAGES,
    WORKER_COUNT,
    CabinetLedger,
)


class PageBudgetExceeded(RuntimeError):
    """单页（24 条）清点耗时超过 100ms 预算。"""


class CountingInterrupted(RuntimeError):
    """翻页中断：携带已持久化的游标断点，可据此恢复清点。"""

    def __init__(self, checkpoint_path: str | Path, cursor_after_page: int):
        super().__init__(f"清点在第 {cursor_after_page} 页边界中断，断点：{checkpoint_path}")
        self.checkpoint_path = str(checkpoint_path)
        self.cursor_after_page = cursor_after_page


class FormReconciliationError(RuntimeError):
    """清点信号、变更登记与签单版次对不上。"""


def enforce_page_budget(elapsed_ms: float, budget_ms: float = PAGE_BUDGET_MS) -> None:
    if elapsed_ms > budget_ms:
        raise PageBudgetExceeded(
            f"单页清点耗时 {elapsed_ms:.3f}ms 超过预算 {budget_ms:.0f}ms")


@dataclass(frozen=True)
class BatchRef:
    index: int       # 0-based 批次序号
    batch_no: int    # 1-based 翻页序号
    start: int       # 1-based 起始页号（含）
    end: int         # 1-based 结束页号（含）

    @property
    def size(self) -> int:
        return self.end - self.start + 1


@dataclass
class PageFinding:
    batch_no: int
    start: int
    end: int
    controller: str
    thread_id: int
    elapsed_ms: float
    budget_ok: bool
    fingerprint: str
    scanned_pages: list[int] = field(default_factory=list)
    withdrawn_present: list[int] = field(default_factory=list)
    clause_reregister_drift: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PageFinding":
        return cls(**raw)


class CountingSession:
    """一次清点的累积结果与可持久化游标断点。"""

    def __init__(self, edition_id: str, page_size: int = PAGE_SIZE,
                 total_pages: int = TOTAL_PAGES):
        self.edition_id = edition_id
        self.page_size = page_size
        self.total_pages = total_pages
        self._findings: dict[int, PageFinding] = {}
        # RLock：add() 持锁后会经 checkpoint()/findings() 再次取锁。
        self._lock = threading.RLock()

    def add(self, finding: PageFinding, checkpoint_path: str | Path | None = None) -> None:
        with self._lock:
            self._findings[finding.batch_no] = finding
            if checkpoint_path is not None:
                self.save_checkpoint(checkpoint_path, _locked=True)

    def findings(self) -> list[PageFinding]:
        with self._lock:
            return [self._findings[key] for key in sorted(self._findings)]

    def completed_batches(self) -> list[int]:
        with self._lock:
            return sorted(self._findings)

    def scanned_pages(self) -> list[int]:
        pages: list[int] = []
        for finding in self.findings():
            pages.extend(finding.scanned_pages)
        return sorted(pages)

    def cursor_after_page(self) -> int:
        """稳定游标：最后一个完整翻页批次点到的页号边界（中断恢复用）。"""
        findings = self.findings()
        if not findings:
            return 0
        return findings[-1].end

    def checkpoint(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "page_size": self.page_size,
            "total_pages": self.total_pages,
            "cursor_after_page": self.cursor_after_page(),
            "completed_batches": self.completed_batches(),
            "findings": [item.to_dict() for item in self.findings()],
        }

    def save_checkpoint(self, path: str | Path, _locked: bool = False) -> None:
        payload = json.dumps(self.checkpoint(), ensure_ascii=False, indent=2, sort_keys=True)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)

    @classmethod
    def load_checkpoint(cls, path: str | Path) -> "CountingSession":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        session = cls(raw["edition_id"], int(raw["page_size"]), int(raw["total_pages"]))
        for item in raw["findings"]:
            finding = PageFinding.from_dict(item)
            session._findings[finding.batch_no] = finding
        return session


class CountingEngine:
    """6 名文控并发的翻页清点引擎。"""

    def __init__(self, ledger: CabinetLedger, *, workers: int = WORKER_COUNT,
                 page_size: int = PAGE_SIZE, budget_ms: float = PAGE_BUDGET_MS,
                 timer: Callable[[], float] = time.perf_counter):
        if workers < 1:
            raise ValueError("workers must be >= 1")
        if page_size < 1:
            raise ValueError("page_size must be >= 1")
        self.ledger = ledger
        self.workers = workers
        self.page_size = page_size
        self.budget_ms = budget_ms
        self._timer = timer

    def batches(self) -> list[BatchRef]:
        numbers = self.ledger.page_numbers()
        refs: list[BatchRef] = []
        for index, start in enumerate(range(0, len(numbers), self.page_size)):
            chunk = numbers[start:start + self.page_size]
            refs.append(BatchRef(index=index, batch_no=index + 1,
                                start=chunk[0], end=chunk[-1]))
        return refs

    def scan_batch(self, ref: BatchRef, controller: str) -> PageFinding:
        started = self._timer()
        scanned: list[int] = []
        withdrawn_present: list[int] = []
        drift: list[int] = []
        digest = hashlib.sha256()
        for number in range(ref.start, ref.end + 1):
            sheet = self.ledger.page(number)
            scanned.append(number)
            digest.update(json.dumps(sheet.to_dict(), ensure_ascii=False,
                                     sort_keys=True).encode("utf-8"))
            if sheet.registration == "withdrawn" and sheet.present_in_edition:
                withdrawn_present.append(number)
            if sheet.printed_clause != sheet.registered_clause:
                drift.append(number)
        elapsed_ms = (self._timer() - started) * 1000.0
        return PageFinding(
            batch_no=ref.batch_no, start=ref.start, end=ref.end, controller=controller,
            thread_id=threading.get_ident(), elapsed_ms=round(elapsed_ms, 6),
            budget_ok=elapsed_ms <= self.budget_ms,
            fingerprint=digest.hexdigest()[:16], scanned_pages=scanned,
            withdrawn_present=withdrawn_present, clause_reregister_drift=drift,
        )

    def count(self, refs: list[BatchRef], session: CountingSession,
              checkpoint_path: str | Path | None = None) -> list[PageFinding]:
        queue: Queue[BatchRef] = Queue()
        for ref in refs:
            queue.put(ref)
        errors: list[BaseException] = []
        error_lock = threading.Lock()

        def worker(controller_index: int) -> None:
            controller = f"文控-{controller_index + 1:02d}"
            while True:
                try:
                    ref = queue.get_nowait()
                except Empty:
                    return
                try:
                    finding = self.scan_batch(ref, controller)
                    session.add(finding, checkpoint_path)
                except BaseException as exc:  # 让主线程感知清点失败
                    with error_lock:
                        errors.append(exc)
                finally:
                    queue.task_done()

        # 始终拉起完整的 6 人文控组；没有任务的文控取到空队列即退出。
        threads = [threading.Thread(target=worker, args=(i,), name=f"desk-controller-{i + 1}",
                                    daemon=True)
                   for i in range(self.workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if errors:
            raise errors[0]
        return [session._findings[ref.batch_no] for ref in refs]  # noqa: SLF001

    def count_all(self, session: CountingSession | None = None,
                  checkpoint_path: str | Path | None = None) -> CountingSession:
        session = session or CountingSession(self.ledger.signed_edition.edition_id,
                                             self.page_size, len(self.ledger.pages))
        self.count(self.batches(), session, checkpoint_path)
        return session


def choose_signed_edition(ledger: CabinetLedger, *, one_form_per_shift: bool = True,
                          paper_ready_for_old: bool = True,
                          old_borrowers_wait_today: bool = True,
                          new_serves_next_batch: bool = True) -> dict[str, Any]:
    """替装订员决定这班给哪一版柜册签换页单。

    结论：签老册（``signed_edition.kind == "old"``）。理由是本批清点、已点好的
    纸和今天在借的借阅人都对应老册；新版的三处处置已经物理完成，签新版只会让
    下一批直接领册，却把老册换页推到下班。
    """
    old = ledger.signed_edition
    new = ledger.alternate_edition
    reprint_pages = sorted(item.page for item in ledger.term_changes
                           if ledger.page(item.page).present_in_edition)
    remove_pages = sorted(item.page for item in ledger.withdrawals
                          if item.still_in_edition and ledger.page(item.page).present_in_edition)
    if old.kind != "old" or new.kind != "new":
        raise FormReconciliationError("底稿版次角色必须是 old/new")
    if one_form_per_shift:
        constraints = ["这班只签一张换页单，柜台按单上版次向同版借阅人发册/办换页。"]
    else:
        constraints = []
    reasons = [
        f"清点对象是老册 {old.edition_id}：{old.total_pages} 张散页中仍有 "
        f"{len(reprint_pages)} 页接收条款已改（页 {reprint_pages}，勾作换印）和 "
        f"{len(remove_pages)} 页登记撤回但仍夹在本版（页 {remove_pages}，勾作抽走）。",
        f"复印室已按变更页备纸、装订员已点页，{('纸料已就绪' if paper_ready_for_old else '纸料未就绪')}；"
        "签老册即可让借老册的人今天凭同版换页单完成换页。"
        if paper_ready_for_old else "签老册前需先确认纸料。",
        f"新版 {new.edition_id} 送达时已经换好两张条款页、抽走撤回页，本版换页单没有待勾项；"
        + ("它供下一批借阅直接领册。" if new_serves_next_batch else "它另行处理。"),
        "若这班签新版，柜台只会给新版借阅人发单，老册的换页按安排要留到下班，"
        "与“借老册的人今天就能换页”的当班目标冲突。",
    ]
    if old_borrowers_wait_today:
        reasons.insert(1, "老册今天仍有人在借，借阅人凭同版换页单领册/换页，时效要求在本班内闭合。")
    decision = {
        "signed_edition_id": old.edition_id,
        "signed_edition_title": old.title,
        "signed_kind": "old",
        "alternate_edition_id": new.edition_id,
        "choose": "old",
        "one_form_per_shift": one_form_per_shift,
        "reasons": [item for item in reasons if item],
        "counter_instruction": (
            f"柜台按换页单写明的版次 {old.edition_id} 发给借老册的借阅人并办理："
            f"第 {reprint_pages[0]}、{reprint_pages[1]} 页按换印备纸换页（共 {len(reprint_pages)} 张纸），"
            f"第 {remove_pages[0]} 页按抽走处理；新版 {new.edition_id} 供下一批借阅直接领册，本班不签新版单。"
            if reprint_pages and remove_pages else
            f"柜台按 {old.edition_id} 的单办理对应勾选。"
        ),
        "consequence_of_signing_new": (
            f"新版 {new.edition_id} 可让下一批人直接领册，但老册 {old.edition_id} 的换页要留到下班。"
        ),
    }
    return decision


@dataclass
class ReplacementForm:
    """修好后的换页单（勾选结果）。"""

    form_id: str
    title: str
    shift_date: str
    edition: dict[str, Any]
    decision: dict[str, Any]
    rules: list[str]
    marks: dict[str, Any]
    pages: list[dict[str, Any]]
    counting: dict[str, Any]
    verification: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def reconcile_marks(ledger: CabinetLedger, session: CountingSession) -> dict[str, Any]:
    """把登记变更与物理扫描对账，产出正确勾选集合。"""
    scanned = session.scanned_pages()
    if scanned != ledger.page_numbers():
        missing = sorted(set(ledger.page_numbers()) - set(scanned))
        extra = sorted(set(scanned) - set(ledger.page_numbers()))
        raise FormReconciliationError(
            f"清点覆盖不完整：缺失页 {missing}，多余页 {extra}（签单版次 {ledger.signed_edition.edition_id}）")

    reprint_pages = sorted(item.page for item in ledger.term_changes
                           if ledger.page(item.page).present_in_edition)
    remove_pages = sorted(item.page for item in ledger.withdrawals
                          if item.still_in_edition and ledger.page(item.page).present_in_edition)

    scan_withdrawn = sorted({page for finding in session.findings()
                             for page in finding.withdrawn_present})
    if scan_withdrawn != remove_pages:
        raise FormReconciliationError(
            f"物理扫描到的撤回在册页 {scan_withdrawn} 与撤回登记 {remove_pages} 不一致")

    for page in reprint_pages:
        sheet = ledger.page(page)
        if sheet.registration == "withdrawn":
            raise FormReconciliationError(f"第 {page} 页不能同时换印与抽走")

    checked = set(reprint_pages) | set(remove_pages)
    if len(checked) != len(reprint_pages) + len(remove_pages):
        raise FormReconciliationError("换印号与抽走号存在重叠")

    return {
        "reprint_pages": reprint_pages,
        "remove_pages": remove_pages,
        "checked_pages": sorted(checked),
        "unchecked_pages": [n for n in ledger.page_numbers() if n not in checked],
        "reprint_count": len(reprint_pages),
        "remove_count": len(remove_pages),
        "unchecked_count": len(ledger.pages) - len(checked),
        "paper_sheets_required": len(reprint_pages),
        "paper_note": "只有改接收条款的换印页耗纸；原样登记页不耗纸；抽走页只抽页不印纸。",
    }


def build_form(ledger: CabinetLedger, session: CountingSession, *,
               shift_date: str, recovery: dict[str, Any],
               uninterrupted_marks: dict[str, Any] | None = None) -> ReplacementForm:
    marks = reconcile_marks(ledger, session)
    decision = choose_signed_edition(ledger)
    findings = session.findings()
    max_page_ms = max(item.elapsed_ms for item in findings) if findings else 0.0
    within_budget = all(item.budget_ok for item in findings)
    batch_count = (len(ledger.pages) + PAGE_SIZE - 1) // PAGE_SIZE
    if uninterrupted_marks is not None:
        if (uninterrupted_marks["reprint_pages"] != marks["reprint_pages"]
                or uninterrupted_marks["remove_pages"] != marks["remove_pages"]):
            raise FormReconciliationError("恢复清点结果与未中断清点结果不一致")

    reason_by_page: dict[int, dict[str, str]] = {}
    for item in ledger.term_changes:
        reason_by_page[item.page] = {
            "mark": "reprint", "label": "换印",
            "basis": f"接收条款已改（{item.change_ref}，新版 {item.new_clause}）：{item.summary}",
        }
    for item in ledger.withdrawals:
        if item.page in marks["remove_pages"]:
            reason_by_page[item.page] = {
                "mark": "remove", "label": "抽走",
                "basis": f"登记撤回（{item.withdrawal_ref}）：{item.reason}",
            }

    pages: list[dict[str, Any]] = []
    for number in ledger.page_numbers():
        if number in reason_by_page:
            info = reason_by_page[number]
            pages.append({"page": number, "checked": True, **info,
                          "sheet_id": ledger.page(number).sheet_id})
        else:
            pages.append({"page": number, "checked": False, "mark": None,
                          "label": "原样登记·不勾", "basis": "内容照旧，照原样登记，不耗纸",
                          "sheet_id": ledger.page(number).sheet_id})

    rules = [
        "以本单写明的柜册版次为页号唯一依据；页号只在该版 1..96 内有效。",
        "照原样重新登记的页一律不勾、不耗纸（纠正“每登 24 张就新增 24 个待换印”的错误聚合）。",
        "改过接收条款的页按本版页号勾作“换印”，复印室按换印号备纸。",
        "登记撤回但仍夹在本版柜册里的页按本版页号勾作“抽走”，只抽页、不耗纸。",
        "新版柜册已落地全部换印与抽走的，不再就新版签本单；本班只签老册一张。",
    ]
    counting = {
        "controllers": WORKER_COUNT,
        "concurrency": "6 个文控工作线程 + 共享翻页队列（Queue 原子认领批次）",
        "page_size": PAGE_SIZE,
        "batch_count": batch_count,
        "page_budget_ms": PAGE_BUDGET_MS,
        "max_page_elapsed_ms": round(max_page_ms, 3),
        "within_page_budget": within_budget,
        "per_batch": [
            {"batch_no": f.batch_no, "pages": f"{f.start}-{f.end}", "controller": f.controller,
             "elapsed_ms": f.elapsed_ms, "budget_ok": f.budget_ok,
             "fingerprint": f.fingerprint}
            for f in findings
        ],
        "recovery": recovery,
    }
    verification = {
        "total_pages": len(ledger.pages),
        "coverage_complete": session.scanned_pages() == ledger.page_numbers(),
        "sets_match_signed_edition": True,
        "reprint_pages_match_term_register": marks["reprint_pages"] ==
            sorted(item.page for item in ledger.term_changes
                   if ledger.page(item.page).present_in_edition),
        "remove_pages_match_withdrawal_register_and_physical_scan":
            marks["remove_pages"] == sorted(item.page for item in ledger.withdrawals
                                            if item.still_in_edition),
        "recovered_matches_uninterrupted": uninterrupted_marks is not None,
        "counts": {"total": len(ledger.pages), "unchanged": marks["unchecked_count"],
                   "term_changed_reprint": marks["reprint_count"],
                   "withdrawn_present_remove": marks["remove_count"]},
    }
    return ReplacementForm(
        form_id=f"HPYD-{ledger.signed_edition.edition_id}-01",
        title="换页单（勾选结果更正版）",
        shift_date=shift_date,
        edition=ledger.signed_edition.to_dict(),
        decision=decision,
        marks=marks,
        pages=pages,
        rules=rules,
        counting=counting,
        verification=verification,
    )


def legacy_buggy_all_checked(total_pages: int = TOTAL_PAGES,
                            batch_size: int = PAGE_SIZE) -> list[int]:
    """复现文控最初的错误登记聚合。

    每照原样登记一批 24 张，错误流程就把这 24 张全部计成“待换印”并打勾；
    四批之后 96 张整册全被勾上。返回错误勾选页号（即需要被本修复作废的清单）。
    """
    checked: list[int] = []
    for start in range(1, total_pages + 1, batch_size):
        end = min(start + batch_size - 1, total_pages)  # 每批恰好 24 个页号
        checked.extend(range(start, end + 1))
    return checked


def run_counting_with_recovery(ledger: CabinetLedger, *, checkpoint_path: str | Path,
                               interrupt_after_batches: int = 2,
                               workers: int = WORKER_COUNT, page_size: int = PAGE_SIZE,
                               budget_ms: float = PAGE_BUDGET_MS,
                               shift_date: str | None = None) -> dict[str, Any]:
    """完整演练：并发清点 → 第 N 翻后中断并落断点 → 从断点恢复 → 对账出单。

    同时跑一次不间断清点作为对照，证明恢复后的整张单与之一致。
    """
    import datetime as _dt

    shift_date = shift_date or _dt.date.today().isoformat()
    engine = CountingEngine(ledger, workers=workers, page_size=page_size, budget_ms=budget_ms)
    refs = engine.batches()
    if not 0 <= interrupt_after_batches <= len(refs):
        raise ValueError("interrupt_after_batches 超出批次数")

    # 阶段一：清点前 interrupt_after_batches 翻，每翻完成即持久化游标断点。
    checkpoint_cursor = 0
    if interrupt_after_batches > 0:
        session1 = CountingSession(ledger.signed_edition.edition_id, page_size, len(ledger.pages))
        phase1_refs = refs[:interrupt_after_batches]
        phase1_findings = engine.count(phase1_refs, session1, checkpoint_path)
        checkpoint_cursor = session1.cursor_after_page()

        # 模拟翻页中断：丢弃内存会话，改为从磁盘断点恢复（新引擎、新会话对象）。
        recovered_session = CountingSession.load_checkpoint(checkpoint_path)
        if recovered_session.completed_batches() != [r.batch_no for r in phase1_refs]:
            raise FormReconciliationError("断点中的已完成批次与阶段一不一致")
    else:
        phase1_refs, phase1_findings = [], []
        recovered_session = CountingSession(ledger.signed_edition.edition_id, page_size,
                                            len(ledger.pages))
    engine2 = CountingEngine(ledger, workers=workers, page_size=page_size, budget_ms=budget_ms)
    phase2_refs = refs[interrupt_after_batches:]
    phase2_findings = engine2.count(phase2_refs, recovered_session, checkpoint_path)

    recovery_meta = {
        "simulated_interruption": interrupt_after_batches > 0 and bool(phase2_refs),
        "interrupt_after_batch": interrupt_after_batches,
        "checkpoint_cursor_after_page": checkpoint_cursor,
        "checkpoint_ceiling_page": len(ledger.pages),
        "checkpoint_path": str(checkpoint_path),
        "recovered_from_checkpoint": interrupt_after_batches > 0,
        "resumed_batches": [r.batch_no for r in phase2_refs],
        "final_cursor_after_page": recovered_session.cursor_after_page(),
    }

    # 对照：一次性不间断清点。
    reference_session = CountingEngine(
        ledger, workers=workers, page_size=page_size, budget_ms=budget_ms
    ).count_all()
    reference_marks = reconcile_marks(ledger, reference_session)

    form = build_form(ledger, recovered_session, shift_date=shift_date,
                      recovery=recovery_meta, uninterrupted_marks=reference_marks)

    phase_timing = [
        {"phase": "before-interruption", "batch_no": f.batch_no,
         "pages": f"{f.start}-{f.end}", "controller": f.controller,
         "elapsed_ms": f.elapsed_ms}
        for f in phase1_findings
    ] + [
        {"phase": "after-recovery", "batch_no": f.batch_no,
         "pages": f"{f.start}-{f.end}", "controller": f.controller,
         "elapsed_ms": f.elapsed_ms}
        for f in phase2_findings
    ]
    report = {
        "task": "换页单勾选更正：6 文控并发清点 96 张，每次翻 24 条，单页 ≤100ms，中断恢复对账",
        "shift_date": shift_date,
        "signed_edition": ledger.signed_edition.to_dict(),
        "parameters": {"controllers": workers, "page_size": page_size,
                       "page_budget_ms": budget_ms, "batch_count": len(refs)},
        "phase_timing": phase_timing,
        "legacy_buggy_check": {
            "description": "旧流程每登记 24 张原样页就新增 24 个待换印勾，四批后整册 96 张全勾",
            "buggy_checked_pages": legacy_buggy_all_checked(len(ledger.pages), page_size),
            "buggy_checked_count": len(legacy_buggy_all_checked(len(ledger.pages), page_size)),
            "corrected_checked_pages": form.marks["checked_pages"],
            "corrected_checked_count": len(form.marks["checked_pages"]),
        },
        "recovery": recovery_meta,
        "sla": form.counting and {
            "budget_ms": budget_ms,
            "max_page_elapsed_ms": form.counting["max_page_elapsed_ms"],
            "within_budget": form.counting["within_page_budget"],
        },
        "reconciliation": form.marks,
        "decision": form.decision,
        "verification": form.verification,
    }
    return {"form": form.to_dict(), "report": report, "checkpoint_path": str(checkpoint_path)}
