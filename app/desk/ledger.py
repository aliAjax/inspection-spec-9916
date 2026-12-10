"""柜册底稿：96 张散页、版次、条款变更与撤回登记。

页号一律是“签单所依据的那版柜册”上的物理页号（1..96）。新版柜册在本批
清点之后才送到，并且已经把两张条款页换好、把撤回页抽走，所以新版不再是
这张换页单的编号依据。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TOTAL_PAGES = 96
PAGE_SIZE = 24
WORKER_COUNT = 6
PAGE_BUDGET_MS = 100.0

OLD_EDITION_ID = "GZ-CAB-OLD-2026"
OLD_EDITION_TITLE = "老册（装订员清点中的 96 张散页版次）"
NEW_EDITION_ID = "GZ-CAB-NEW-2026"
NEW_EDITION_TITLE = "新版（已换好两张条款页并抽走撤回页，供下一批借阅）"

# 当天事实：96 张里两张改过接收条款、一张登记撤回，其余 93 张照旧。
# 页位由清点底稿记录；并发清点引擎会逐页扫描并由变更/撤回登记对账得出。
TERM_CHANGED_PAGES = (7, 52)
WITHDRAWN_PAGES = (90,)

OLD_CLAUSE_REVISION = "JSTK-2025-R1"
NEW_CLAUSE_REVISION = "JSTK-2026-R2"


class DeskDataError(ValueError):
    """底稿结构与任务事实不一致。"""


@dataclass(frozen=True)
class PageSheet:
    """柜册中的一张散页。"""

    page: int
    sheet_id: str
    printed_clause: str       # 册内当前印着的接收条款版本
    registered_clause: str    # 文控照原样重新登记的条款版本
    registration: str         # "active" | "withdrawn"
    present_in_edition: bool  # 清点时是否仍物理夹在该版柜册中

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "sheet_id": self.sheet_id,
            "printed_clause": self.printed_clause,
            "registered_clause": self.registered_clause,
            "registration": self.registration,
            "present": self.present_in_edition,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PageSheet":
        return cls(
            page=int(raw["page"]),
            sheet_id=str(raw["sheet_id"]),
            printed_clause=str(raw["printed_clause"]),
            registered_clause=str(raw["registered_clause"]),
            registration=str(raw["registration"]),
            present_in_edition=bool(raw["present"]),
        )


@dataclass(frozen=True)
class TermChange:
    page: int
    change_ref: str
    new_clause: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {"page": self.page, "change_ref": self.change_ref,
                "new_clause": self.new_clause, "summary": self.summary}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TermChange":
        return cls(page=int(raw["page"]), change_ref=str(raw["change_ref"]),
                   new_clause=str(raw["new_clause"]), summary=str(raw["summary"]))


@dataclass(frozen=True)
class Withdrawal:
    page: int
    withdrawal_ref: str
    reason: str
    still_in_edition: bool

    def to_dict(self) -> dict[str, Any]:
        return {"page": self.page, "withdrawal_ref": self.withdrawal_ref,
                "reason": self.reason, "still_in_edition": self.still_in_edition}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Withdrawal":
        return cls(page=int(raw["page"]), withdrawal_ref=str(raw["withdrawal_ref"]),
                   reason=str(raw["reason"]),
                   still_in_edition=bool(raw["still_in_edition"]))


@dataclass(frozen=True)
class EditionInfo:
    edition_id: str
    title: str
    kind: str  # "old" | "new"
    total_pages: int
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.edition_id, "title": self.title, "kind": self.kind,
                "total_pages": self.total_pages, "note": self.note}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EditionInfo":
        return cls(edition_id=str(raw["id"]), title=str(raw["title"]), kind=str(raw["kind"]),
                   total_pages=int(raw["total_pages"]), note=str(raw.get("note", "")))


@dataclass
class CabinetLedger:
    """一次签单所依据的柜册版次底稿（含同期送达的新版信息与变更登记）。"""

    signed_edition: EditionInfo
    alternate_edition: EditionInfo
    pages: tuple[PageSheet, ...]
    term_changes: tuple[TermChange, ...] = field(default_factory=tuple)
    withdrawals: tuple[Withdrawal, ...] = field(default_factory=tuple)
    scenario: str = ""

    def page(self, number: int) -> PageSheet:
        if not 1 <= number <= len(self.pages):
            raise DeskDataError(f"页号 {number} 超出 {self.signed_edition.edition_id} 的 1..{len(self.pages)}")
        return self.pages[number - 1]

    def page_numbers(self) -> list[int]:
        return [sheet.page for sheet in self.pages]

    def validate_facts(self) -> None:
        """校验底稿符合任务给出的当天事实：96 张、2 改条款、1 撤回、互不重叠。

        异常页的具体页位由底稿数据给出（内置场景取第 7、52、90 页），
        这里只校验数量、编号范围与状态一致性，不绑定具体页位。
        """
        if self.signed_edition.kind != "old":
            raise DeskDataError("换页单必须以老册版次为编号依据")
        if len(self.pages) != TOTAL_PAGES:
            raise DeskDataError(f"柜册应为 {TOTAL_PAGES} 张散页，实际 {len(self.pages)}")
        if self.page_numbers() != list(range(1, TOTAL_PAGES + 1)):
            raise DeskDataError("页号必须连续覆盖 1..96")
        changed = {item.page for item in self.term_changes}
        withdrawn = {item.page for item in self.withdrawals}
        if len(self.term_changes) != 2 or len(changed) != 2:
            raise DeskDataError("当天应有且仅有两张改接收条款的页")
        if len(self.withdrawals) != 1 or len(withdrawn) != 1:
            raise DeskDataError("当天应有且仅有一张撤回页")
        if changed & withdrawn:
            raise DeskDataError("改条款页与撤回页必须互不重叠")
        for number in changed | withdrawn:
            self.page(number)  # 页号必须在 1..96 内
            sheet = self.page(number)
            if not sheet.present_in_edition:
                raise DeskDataError(f"异常页 {number} 必须仍在签单版次柜册中")
        for item in self.withdrawals:
            if self.page(item.page).registration != "withdrawn":
                raise DeskDataError(f"撤回页 {item.page} 的登记状态必须是 withdrawn")
        for number in changed:
            sheet = self.page(number)
            if sheet.printed_clause == self.term_change(number).new_clause:
                raise DeskDataError(f"换印页 {number} 册内仍应是旧条款，等待换印")

    def term_change(self, number: int) -> TermChange:
        for item in self.term_changes:
            if item.page == number:
                return item
        raise DeskDataError(f"页 {number} 没有条款变更登记")

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "signed_edition": self.signed_edition.to_dict(),
            "alternate_edition": self.alternate_edition.to_dict(),
            "pages": [sheet.to_dict() for sheet in self.pages],
            "term_changes": [item.to_dict() for item in self.term_changes],
            "withdrawals": [item.to_dict() for item in self.withdrawals],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CabinetLedger":
        ledger = cls(
            scenario=str(raw.get("scenario", "")),
            signed_edition=EditionInfo.from_dict(raw["signed_edition"]),
            alternate_edition=EditionInfo.from_dict(raw["alternate_edition"]),
            pages=tuple(PageSheet.from_dict(item) for item in raw["pages"]),
            term_changes=tuple(TermChange.from_dict(item) for item in raw.get("term_changes", ())),
            withdrawals=tuple(Withdrawal.from_dict(item) for item in raw.get("withdrawals", ())),
        )
        return ledger


def default_scenario() -> CabinetLedger:
    """构造任务叙述中的当天场景（确定性、可复现）。"""
    pages: list[PageSheet] = []
    for number in range(1, TOTAL_PAGES + 1):
        if number in WITHDRAWN_PAGES:
            registration = "withdrawn"
        else:
            registration = "active"
        pages.append(PageSheet(
            page=number,
            sheet_id=f"OLD-P{number:03d}",
            printed_clause=OLD_CLAUSE_REVISION,
            registered_clause=OLD_CLAUSE_REVISION,
            registration=registration,
            present_in_edition=True,
        ))
    ledger = CabinetLedger(
        scenario="复印室换页单更正：老册 96 张散页；两张改接收条款，一张登记撤回但仍夹在本版；"
                 "新版已换好两张并抽走撤回页。",
        signed_edition=EditionInfo(
            edition_id=OLD_EDITION_ID,
            title=OLD_EDITION_TITLE,
            kind="old",
            total_pages=TOTAL_PAGES,
            note="装订员刚点完第一页时新版送达；老册仍有人在借，本批只签一张单。",
        ),
        alternate_edition=EditionInfo(
            edition_id=NEW_EDITION_ID,
            title=NEW_EDITION_TITLE,
            kind="new",
            total_pages=TOTAL_PAGES - 1,
            note="第 7、52 页已换成新条款页，第 90 页已抽走；供下一批借阅直接领册。",
        ),
        pages=tuple(pages),
        term_changes=(
            TermChange(7, "BG-2026-031", NEW_CLAUSE_REVISION,
                       "接收条款第 3 条改订：交接凭据的接收窗口与附件编号以新版为准"),
            TermChange(52, "BG-2026-032", NEW_CLAUSE_REVISION,
                       "接收条款第 7 条改订：受控附件查阅说明随新版更换"),
        ),
        withdrawals=(
            Withdrawal(90, "CH-2026-014", "该页登记撤回（内容作废），但清点时仍夹在老册本版中",
                       still_in_edition=True),
        ),
    )
    ledger.validate_facts()
    return ledger


def load_ledger(path: str | Path) -> CabinetLedger:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    ledger = CabinetLedger.from_dict(data)
    ledger.validate_facts()
    return ledger
