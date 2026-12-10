# 换页单更正工作台（柜册 96 张散页场景）

任务叙述是本仓库业务规则的同构场景：复印室按换页单勾号备纸；柜册 96 张散页
被文控“照原样重新登记”，旧聚合逻辑每登 24 张就虚增 24 个“待换印”，最终
整册 96 张全被勾上。需要按单上写明的柜册版次更正勾选，并决定这班签哪一版。

## 结论

- **这班只签老册（旧版）`GZ-CAB-OLD-2026` 的换页单**，不签刚送达的新版
  `GZ-CAB-NEW-2026`。
- 更正后的勾选（页号均按老册版次 1–96）：
  - **换印 2 页：第 7 页（变更 BG-2026-031）、第 52 页（变更 BG-2026-032）**，
    即当天两张改过接收条款的页；共耗纸 2 张。
  - **抽走 1 页：第 90 页（撤回登记 CH-2026-014）**，登记撤回但清点时仍夹在
    老册本版中；只抽页、不耗纸。
  - 其余 **93 页**内容照旧、照原样登记，全部不勾、不耗纸；原 96 个误勾作废。
- 选版理由：清点对象、已点好的纸和今天在借的借阅人都对应老册，签老册才能让
  借老册的人今天凭同版单换页；新版已把第 7、52 页换好、第 90 页抽走，没有待勾
  项，只供下一批直接领册；签新版会把老册换页留到下班。柜台按单上版次
  `GZ-CAB-OLD-2026` 向同版借阅人发单。

## 规则落地（`app/desk/`）

| 叙述规则 | 实现 |
|---|---|
| 以单上写明的柜册版次为准 | `ledger.CabinetLedger.signed_edition`；对账时所有页号只在该版 1..96 内有效 |
| 原样登记的页不耗纸 | `reconcile_marks` 只把条款变更页列入 `reprint_pages`，其余进 `unchecked_pages` |
| 改过接收条款按页号勾换印 | `ledger.TermChange`（2 条）→ `marks.reprint_pages=[7,52]`，并与物理扫描互验 |
| 撤回但仍夹在本版勾抽走 | `ledger.Withdrawal` + `PageSheet.registration=withdrawn/present=True` → `marks.remove_pages=[90]` |
| 旧流程每 24 张虚增 24 勾、整册全勾 | `legacy_buggy_all_checked()` 复现错误清单（96 页全勾），作为回归对照 |
| 6 名文控并发、每次翻 24 条、每页 ≤100ms | `CountingEngine`：6 线程 + 共享翻页队列，批次 24 条（96 张共 4 翻），逐翻计时并对照 100ms 预算 |
| 翻页中断后恢复、整单对得上版次 | `CountingSession` 每翻持久化游标断点（`after=48/ceiling=96`），恢复后对账；并与不间断清点结果比对 |
| 签哪一版 | `choose_signed_edition` 输出签老册的决定、理由与柜台发放口径 |

清点底稿为 [`examples/cabinet-96.json`](../examples/cabinet-96.json)，由
[`tools/build_cabinet_fixture.py`](../tools/build_cabinet_fixture.py) 从
`app.desk.ledger.default_scenario()` 确定性生成。

## 运行

```sh
# 生成底稿（已提交，可跳过）
python3 tools/build_cabinet_fixture.py

# 执行：并发清点 → 第 2 翻后中断 → 断点恢复 → 对账出单
python3 -m app.desk.cli run \
  --ledger examples/cabinet-96.json \
  --outdir output --interrupt-after 2 --shift-date 2026-12-10

# 也可使用内置场景（不带 --ledger）；--interrupt-after 0 表示不演练中断
python3 -m app.desk.cli run --outdir output
```

产物：

- `output/换页单.json`：机器可读的更正换页单（含 96 页逐页勾选状态、决定、核验）；
- `output/换页单.md`：中文勾选单（结论、勾号表、逐页表、清点/恢复核验、办理口径）；
- `output/清点报告.json`：6 并发逐翻耗时、100ms SLA、断点恢复、旧错误清单对照与校验。

最近一次实测：4 翻最大单翻耗时约 0.1ms（远低于 100ms）；第 2 翻后游标
`after=48`，恢复后续翻 3–4，最终 `after=96`；恢复结果与不间断清点完全一致。

## 测试

```sh
python3 -m unittest tests.test_desk_form -v   # 14 项：规则、并发、预算、中断恢复、CLI
python3 -m unittest                          # 全量 59 项（含仓库原有 45 项）
pytest -q
```

`tests/test_desk_form.py::CatalogPagingIntegrationTests` 还使用仓库自带的
`CatalogService` + SQLite 游标（`app.deltas.changes_page`，`after/ceiling/limit=24`）
真实导入 96 条 `PAGE-001..096`（第 90 条为 tombstone），验证：四次 24 条翻页
完整覆盖、中断在 48 条边界恢复、6 个并发遍历各自收齐 96 条——与本工作台的
断点/版次对账互相印证。
