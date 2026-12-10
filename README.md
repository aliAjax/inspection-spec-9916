# 绳湾楼务·电梯查验移交凭据

绳湾楼务的 6 名文控人员给各物业电梯检验的外部机构交接办公凭据。检验成绩单和受控附件容易错用过期编号。此服务只查询文件交接要求和接收窗口，无设备动作。

交接结果为给交接窗口的当前接收凭据清单和受控页查阅说明。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
python3 -m unittest
```

正常样例首条结果为 `IS-601`。异常样例命令报告结构化输入错误。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 换页单更正工作台（柜册 96 张场景）

`app/desk/` 把“复印室按换页单勾号备纸、96 张散页、每 24 张一批、6 名文控并发、
单页 ≤100ms、翻页中断恢复、按柜册版次对账换印号/抽走号”的场景落成可运行实现：

```sh
python3 tools/build_cabinet_fixture.py
python3 -m app.desk.cli run --ledger examples/cabinet-96.json --outdir output
python3 -m unittest tests.test_desk_form -v
```

结论是这班签老册 `GZ-CAB-OLD-2026`：换印第 7、52 页（两张改接收条款），
抽走第 90 页（撤回但仍夹在本版），其余 93 页不勾。详见
[docs/replacement-form.md](docs/replacement-form.md) 与生成的 `output/换页单.md`。

## 业务流程

- 08:30 从物业文控录入两站点接收清单。
- 08:45 根据站点和外检交接阶段查询登记页。
- 09:00 对照查验机构签收和文件状态。
- 09:20 授权审核人员回查仅自己可见的附件。
- 10:05 更新南站名录凭据清单的到期时间。
- 10:10 受理窗口按新附件编号交接。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19846，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    workflow.py     业务变更校验及生成记录变更
    handoff.py       查询和写入共用的业务规则
tests/               unittest 业务规则、并发、发布与端到端测试
examples/            正常查询、异常查询和上线操作 JSON
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
