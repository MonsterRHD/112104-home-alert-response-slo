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
