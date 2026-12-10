#!/usr/bin/env python3
"""从内置确定性场景生成 examples/cabinet-96.json（96 张散页清点底稿）。

用法：python3 tools/build_cabinet_fixture.py [输出路径]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.desk.ledger import default_scenario  # noqa: E402


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "examples" / "cabinet-96.json"
    ledger = default_scenario()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {target} with {len(ledger.pages)} pages; "
          f"term_changes={[i.page for i in ledger.term_changes]}; "
          f"withdrawals={[i.page for i in ledger.withdrawals]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
