# ClaimTether

离线研究证据审阅工作台。样本为虚构的城市步道热环境研究。需要 Python 3.11 或更高版本，依赖均来自标准库。

```sh
python -m claimtether --port 8080
```

打开 http://127.0.0.1:8080 。原文已填入两条示例结论。拆分后分别保存“成人步道”和“学校步道”的核验范围，并保留配对测量、2°C 阈值。检索最新论文时，成人组的刊行版给出 0.8°C 反证，2.6°C 的观察研究和学校亚组只作为背景。学校组有 3.1°C 及 4.5°F 温差的支持证据。将成人范围改为其他没有相符证据的指标后，系统显示未获支持。勾选背景引文，填写人工裁决理由并保存，可下载带原文和版次的审阅记录。

石径研究也可选预印本，其成人效应为 2.4°C。新版运行会替换工作台上的当前运行，旧审阅仍可经原下载地址打开。文稿编号可在工作台重新打开；文稿、运行、历史审阅默认落在当前目录的 SQLite 文件。用 `--db` 改用指定路径，或用 `--corpus` 指向同格式的自有合成材料。服务面向本地单机研究工作台。

声明只写“降低了 4%”这类未注明口径的百分比时，保存范围不会直接落库，而是给出百分点与相对变化两种可选解释。澄清前可按任一解释预看候选，但预看运行不能签署为正式结论，`check` 与 `review` 在歧义未决时不可用。确认一种解释后按该口径检索，其他口径的候选列为背景并注明量纲不符等原因。相冲突的澄清提交只接受先到达的一项；历次采纳的解释与调整理由留在澄清记录中可回看，旧预看里的不同口径引文无法签入审阅。

## HTTP 操作

- `POST /api/manuscripts` 接收 `source`，返回文稿、声明和修订号。
- `GET /api/manuscripts/{id}` 恢复工作台。 `GET /api/editions` 列出当前资料库的版次。
- 向 `/api/manuscripts/{id}/claims/{claim}/scope` 提交 `revision` 和结构化字段 `population`、`intervention`、`comparator`、`outcome`、`method`、`unit`、`threshold`。效应约定为“至少达到该值”，阈值以十进制字符串输入。声明含未注明口径的百分比且提交单位为 `pp` 或 `percent` 时，不保存范围，改为在 `ambiguity.interpretations` 中返回两种候选解释。
- 歧义未决时向同一路径的 `preview` 提交 `revision`、`interpretation` 和可选 `pins`，按该解释预看候选；预看运行挂在 `previews` 下，不能用于审阅。向 `clarify` 提交 `revision`、`interpretation` 和 `reason` 采纳一种解释，历次澄清记入 `clarifications`。
- 向同一路径的 `check` 提交 `revision` 和可选 `pins` 字典（论文 ID → 版次 ID）。匹配范围的证据可支持或反驳阈值；不匹配的记录保留为背景。人群和方法等维度按规范标识精确比较，温差、相对变化和百分点分别核验。
- 向同一路径的 `review` 提交 `revision`、`run_id`、`verdict`、`reason` 和候选键组成的 `citations`。未获支持可引用背景材料。存在同范围反证时，支持裁决须报告冲突。
- `GET /api/reviews/{id}/export` 下载审阅快照。位置是原文的字符半开区间，原段落和 SHA-256 同包保存。

默认适配器从确定性规则生成声明及候选建议。集成方可在构造 `Workspace` 时替换实现 `TextAdapter` 的实例；建议必须来自本次检索，且引文、跨度与证据库一致。候选给出后，适用性判断、审阅落库和导出不依赖生成适配器。

## 基线检查

从仓库根目录执行 `python -m unittest discover -s tests -v`。测试使用临时 SQLite、已提供的样本库和本地 HTTP 端口。
