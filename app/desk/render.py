"""换页单与清点报告的序列化（JSON + 中文勾选单 Markdown）。"""

from __future__ import annotations

import json
from typing import Any


def render_form_json(form: dict[str, Any]) -> str:
    return json.dumps(form, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def render_report_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _box(checked: bool) -> str:
    return "☑" if checked else "⬜"


def render_form_markdown(form: dict[str, Any]) -> str:
    edition = form["edition"]
    decision = form["decision"]
    marks = form["marks"]
    counting = form["counting"]
    recovery = counting["recovery"]
    verification = form["verification"]

    lines: list[str] = []
    lines.append(f"# {form['title']}")
    lines.append("")
    lines.append(f"- 单号：`{form['form_id']}`")
    lines.append(f"- 班次日期：{form['shift_date']}")
    lines.append(f"- 柜册版次（本单页号唯一依据）：**{edition['id']}** —— {edition['title']}")
    lines.append(f"- 当班签单决定：**签 {decision['choose'] == 'old' and '老册（旧版）' or '新版'} "
                 f"`{decision['signed_edition_id']}`，这班只签这一张**")
    lines.append("")
    lines.append("## 一、签哪一版")
    lines.append("")
    for reason in decision["reasons"]:
        lines.append(f"- {reason}")
    lines.append(f"- 柜台口径：{decision['counter_instruction']}")
    lines.append(f"- 若改签新版的后果：{decision['consequence_of_signing_new']}")
    lines.append("")
    lines.append("## 二、更正后的勾选结果")
    lines.append("")
    lines.append("| 勾选 | 页号 | 处置 | 依据 |")
    lines.append("|---|---:|---|---|")
    reason_by_page = {page["page"]: page for page in form["pages"] if page["checked"]}
    for number in marks["reprint_pages"]:
        item = reason_by_page[number]
        lines.append(f"| ☑ | {number} | **换印**（耗纸 1 张） | {item['basis']} |")
    for number in marks["remove_pages"]:
        item = reason_by_page[number]
        lines.append(f"| ☑ | {number} | **抽走**（只抽页，不耗纸） | {item['basis']} |")
    lines.append("")
    lines.append(
        f"- 换印号（{marks['reprint_count']} 页）：**"
        f"第 {marks['reprint_pages'][0]} 页、第 {marks['reprint_pages'][1]} 页** → "
        f"按页号备纸，共需纸 **{marks['paper_sheets_required']} 张**。")
    lines.append(
        f"- 抽走号（{marks['remove_count']} 页）：**第 {marks['remove_pages'][0]} 页** → "
        "登记撤回但仍夹在老册本版，办理时当场抽走。")
    lines.append(
        f"- 其余 **{marks['unchecked_count']} 页**内容照旧、照原样登记：全部 `⬜` 不勾、不耗纸。")
    lines.append("- 原错误单据把 96 张整册全勾（每登 24 张就虚增 24 个待换印），"
                 "本单以版次底稿与变更/撤回登记对账后作废其全部误勾。")
    lines.append("")
    lines.append("## 三、清点与中断恢复核验")
    lines.append("")
    lines.append(f"- 并发清点：**{counting['controllers']} 名文控**，"
                 f"每次翻 **{counting['page_size']} 条**，共 **{counting['batch_count']} 翻** "
                 f"覆盖 {verification['total_pages']} 张。")
    lines.append(f"- 单页耗时预算 {counting['page_budget_ms']:.0f}ms；"
                 f"实测最大单翻 {counting['max_page_elapsed_ms']:.3f}ms；"
                 f"是否达标：**{'是' if counting['within_page_budget'] else '否'}**。")
    lines.append(f"- 中断恢复：第 {recovery['interrupt_after_batch']} 翻后中断，"
                 f"游标断点 `after={recovery['checkpoint_cursor_after_page']}` / "
                 f"`ceiling={recovery['checkpoint_ceiling_page']}`；"
                 f"从断点恢复后续翻 {recovery['resumed_batches']}，"
                 f"最终游标 `after={recovery['final_cursor_after_page']}`。")
    lines.append(f"- 覆盖完整：**{'是' if verification['coverage_complete'] else '否'}**；"
                 f"换印号对齐条款变更登记：**{'是' if verification['reprint_pages_match_term_register'] else '否'}**；"
                 f"抽走号对齐撤回登记与物理扫描：**{'是' if verification['remove_pages_match_withdrawal_register_and_physical_scan'] else '否'}**；"
                 f"恢复结果与未中断清点一致：**{'是' if verification['recovered_matches_uninterrupted'] else '否'}**。")
    lines.append("- 各翻耗时与认领文控：")
    lines.append("")
    lines.append("| 翻次 | 页号区间 | 认领文控 | 耗时(ms) | ≤100ms | 指纹 |")
    lines.append("|---:|---|---|---:|---|---|")
    for batch in counting["per_batch"]:
        lines.append(f"| {batch['batch_no']} | {batch['pages']} | {batch['controller']} | "
                     f"{batch['elapsed_ms']:.3f} | {'是' if batch['budget_ok'] else '否'} | "
                     f"`{batch['fingerprint']}` |")
    lines.append("")
    lines.append("## 四、逐页勾选表（版次页号 1–96）")
    lines.append("")
    lines.append("| 页号 | 勾选 | 结果 | 说明 |")
    lines.append("|---:|:---:|---|---|")
    for page in form["pages"]:
        if page["checked"]:
            mark = f"**{page['label']}**"
            basis = page["basis"]
        else:
            mark = "不勾"
            basis = page["basis"]
        lines.append(f"| {page['page']} | {_box(page['checked'])} | {mark} | {basis} |")
    lines.append("")
    lines.append("## 五、办理口径")
    lines.append("")
    lines.append(f"1. 柜台只收/发本单同版（{edition['id']}）的换页单与老册，"
                 "凭单上版次把单据发给借老册的借阅人。")
    lines.append("2. 装订员按本单第 7、52 页换印、第 90 页抽走，使用已点好的纸，"
                 "借老册的人今天即可完成换页。")
    lines.append(f"3. 新版 {form['decision']['alternate_edition_id']} 已含全部更正，"
                 "供下一批借阅直接领册；本班不为新版签单，老册换页不延到下班。")
    lines.append("")
    return "\n".join(lines)
