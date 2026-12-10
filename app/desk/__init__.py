"""换页单更正工作台（复印室 / 柜册 / 版次）。

把故事里的清点规则落成可运行、可测试的标准库实现：

- ``ledger``   96 张散页的柜册版次底稿、条款变更与撤回登记；
- ``counting`` 6 名文控并发、每次翻 24 条、每页 100ms 预算、
               翻页中断后凭游标断点恢复，并把换印号/抽走号对账到签给的版次；
- ``render``   生成更正后的换页单 JSON 与中文勾选单。

业务规则（来自任务说明）：

1. 以换页单上写明的柜册版次为唯一编号依据；
2. 照原样重新登记的页不耗纸，一律不勾；
3. 改过接收条款的页，按该版次页号勾作“换印”；
4. 登记撤回但仍夹在这一版柜册里的页，按页号勾作“抽走”；
5. 这班只签一张单：装订员应签老册（仍在借、96 张未完成处置、纸已点好），
   新版已把两处换印和一处抽走物理落地，供下一批直接领册。
"""

from app.desk.counting import (
    CountingEngine,
    CountingInterrupted,
    CountingSession,
    PageBudgetExceeded,
    choose_signed_edition,
    legacy_buggy_all_checked,
    reconcile_marks,
    run_counting_with_recovery,
)
from app.desk.ledger import (
    PAGE_BUDGET_MS,
    PAGE_SIZE,
    TOTAL_PAGES,
    WORKER_COUNT,
    CabinetLedger,
    PageSheet,
    default_scenario,
    load_ledger,
)
from app.desk.render import render_form_json, render_form_markdown, render_report_json

__all__ = [
    "CountingEngine",
    "CountingInterrupted",
    "CountingSession",
    "PageBudgetExceeded",
    "PAGE_BUDGET_MS",
    "PAGE_SIZE",
    "TOTAL_PAGES",
    "WORKER_COUNT",
    "CabinetLedger",
    "PageSheet",
    "choose_signed_edition",
    "default_scenario",
    "legacy_buggy_all_checked",
    "load_ledger",
    "reconcile_marks",
    "render_form_json",
    "render_form_markdown",
    "render_report_json",
    "run_counting_with_recovery",
]
