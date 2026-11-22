# 家庭养老床位的响应时效与值守争议复核

值守督导留存的家庭养老床位呼叫、设备时钟和坐席交接资料。 所有人员、服务机构和业务凭证均为合成资料。

日期和时刻均为当地业务时间（UTC+08:00）。设备本地时间未经过校正，校时偏移以秒为单位，加到设备本地时间上。凭证的 recorded 是台账可见日，和事实生效时刻分别登记。呼叫次数上界仅来自已存上报凭证，彻底未上报的事件没有盘点依据。

## 资料查阅

需要 Python 3.11.2，查看资料与运行资料检查只用标准库。CSV 使用 UTF-8，首行为字段名。空字段表示该项未填写或不适用，具体含义按各表约定。

```sh
python3 catalog.py
python3 -m unittest discover -s tests -v
```

例如，`python3 catalog.py --table device_registry` 可读取该表原始记录。资料检查核对结构、唯一键及部分业务引用。

## 值守复核工具（`audit/` + `supervise.py`）

`audit/` 把交换资料转成可复核的呼叫轨迹、窗口月报和整改台账，仍只用标准库。
`data/` 只读；督导产生的签发、更正、复验与整改事件流写入 `ledger/`（默认目录，可用 `--ledger` 替换）。

### 口径（与交换表约定一一对应）

- **同一次呼叫**：只按 `incident_links` 的中心签认关系认定（`same` 并案、`distinct` 撤旧关联，按 recorded 顺序应用，可传递），并要求同家庭；不按号码连号或时间相近猜测。事件身份是成员上报号的有序拼接（如 `R01+R02`），拆案后身份随之变化。
- **设备时钟**：只在 `calibration` 有效区间内换算，偏移以秒加到设备本地时间并保留上下界；设备专属凭证优先于 `*` 组凭证，同范围以 recorded 最新修订为准；无覆盖凭证即判定不可换算，不回退裸设备时间。
- **自动回执与人工处理分开**：服务响应只认 `started`；`auto`、`accepted` 再快也不算人工开始处理。同 `(report, action)` 的纠正凭证替换旧凭证，被替换凭证保留在轨迹里。
- **断线**：`uplink` 断线窗口内的呼叫不能仅凭封套确认平台收到（计为 unconfirmable，只进呼叫上界不进确认分母）；`ack` 断线使窗口内自动回执凭证降级，不能用于证明收到或比对动作先后，结论改由人工凭证与 confirmed 上报支撑并留下 ordering 警告。
- **值守归责**：责任只来自 `shift_claims` 的交接生效范围；同 claim 新资料替换旧资料，同区重叠声明不默认优先（保留 overlap 可能范围），无 claim 段为 unattributed。坐席先点接单不转移责任。待响应时间按 claim 切段划归各站和平台；超时归到截止时刻区间的责任方，无法唯一归责时保留可能范围，绝不向两个站同时算确定责任。
- **达标区间**：全区按呼叫级归责后合并分母，给出 worst/best 区间及区间成因（未确证收到、横跨 SLO、缺人工凭证），不平均各站比例。区间最好口径仍差于 `min_pass_fraction` 才按确定责任发起整改；横跨门槛且责任无法证实的转凭证复核，不向站点发整改。
- **月报与整改**：截止日可签发不可变快照；补资料后追加更正文档并逐呼叫记录差异。已送达要求（`served_notices`）只引用不修改，责任变化由督导显式 `transferred`，不再成立则显式 `released`，未完成项不因更正消失。复验只能用新一段同承诺、且确认可观察呼叫数达到 `min_review_calls` 的值守。

### 命令

```sh
# 按截至日复算窗口汇总与全部呼叫轨迹
python3 supervise.py evaluate --window sept --as-of 2026-10-01
python3 supervise.py evaluate --window sept --as-of 2026-10-03 --incident R01+R02
# 追某次呼叫怎样进分母、响应区间、责任范围与可能超时方
python3 supervise.py call --window sept --report R02 --as-of 2026-10-03
# 月报签发 / 补资料后更正（旧快照保留）
python3 supervise.py issue   --window sept --as-of 2026-10-01 --created-on 2026-10-01
python3 supervise.py correct --window sept --as-of 2026-10-03 --created-on 2026-10-03 --reason "..."
# 新一段值守复验
python3 supervise.py rereview --window oct_review --as-of 2026-10-07 --created-on 2026-10-07
# 整改要求台账（含完整事件流）、月报/更正/复验文档清单与全文
python3 supervise.py notices --open-only
python3 supervise.py documents
python3 supervise.py document --document-id sept-correction-1
# 查看某截至日实际可见的原始凭证
python3 supervise.py raw --table calibrations --as-of 2026-10-01
```

### 台账目录（`ledger/`）

- `reports/<window>/`：不可变月报与更正快照，含窗口汇总、区间成因和全部呼叫级轨迹；
- `reviews/`：复验文档，记录是否满足同承诺与可观察数下限，以及每条整改的关闭/保留决定；
- `notices/state.json`：整改要求事件流（delivered / raised / reaffirmed / transferred / released / re_review_passed）；
- `manifest.json`：各窗口当前最新文档编号，旧文档永不覆盖。

## 交换表

- `device_registry.csv`。设备与家庭归属。登记期内设备别名不复用。 主键由 `device`、`valid_from` 确定。
- `calls.csv`。设备上报日志。confirmed 为已证明平台收到，envelope_only 仅有上传封套证据。 主键由 `report` 确定。
- `incident_links.csv`。中心签认的呼叫关系。same 把相应上报认成同一事件，distinct 撤销旧的同案关联。 主键由 `version` 确定。
- `timing_signoffs.csv`。自动回执、接单、人工开始处理凭证及其时间范围。人工动作可引用同案中任一上报号，纠正时替换同 report 与 action 的旧凭证。 主键由 `evidence` 确定。
- `calibration.csv`。设备时间的有效校时凭证。设备专属凭证优先于 * 组凭证，针对同一范围以截至日最新修订为准。 主键由 `calibration` 确定。
- `outages.csv`。来源观测断档。ack 代表自动回执数据源，uplink 代表设备上报数据源。 主键由 `device`、`feed`、`opened` 确定。
- `shift_claims.csv`。值守面积与生效范围。同一 claim 的新资料替换旧资料；同区同时声明重叠不能默认一方优先。 主键由 `claim`、`recorded` 确定。
- `service_windows.csv`。协议规定的起止、人工处理时限、最低达标率和复验最低可观察呼叫数。 主键由 `window` 确定。
- `served_notices.csv`。已送达的旧整改要求。此处登记送达事实，不提供历史统计结果。 主键由 `notice` 确定。
