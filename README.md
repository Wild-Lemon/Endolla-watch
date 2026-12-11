# endolla-watch

巴塞罗那市政充电网络 Endolla 的端口状态存档。Open Data BCN 只提供**当前**状态，没有历史；这个仓库每 10 分钟抓一次，只保存发生变化的端口，日积月累就是一份状态时间序列。

数据来源（CC BY 4.0，Ajuntament de Barcelona / B:SM）：

- 端口实时状态 `estat-ports-recarrega-electric`（GELFS 0.96，约 158 KB）
- 站点详情 `informacio-punts-recarrega-electric`（功率、接口、坐标，每月存一版）

## 五分钟搭起来

1. 在 GitHub 新建一个仓库（公开或私有都可以），把这个文件夹的内容推上去。
2. 仓库 Settings → Actions → General → Workflow permissions，选 **Read and write permissions**，保存。
3. Actions 页签里找到 `fetch`，点 **Run workflow** 手动跑一次；成功后 `data/` 下会多出当天的文件。
4. 之后它每 10 分钟自动跑。GitHub 的定时任务不保证准点（高峰期会晚几分钟，偶尔跳过），所以分析时一律按 `fetched_at` 的真实时间算。
5. `analyze` 每周一自动跑一次，把表和图写进 `reports/`；也可以随时手动 Run workflow。

本地跑：

```bash
pip install -r requirements.txt
python scripts/fetch_endolla.py        # 抓一次
python scripts/analyze.py              # 出报告到 reports/
```

## 仓库里有什么

```
data/
  state/latest.json        每个端口的当前状态和 last_updated（diff 的基准）
  changes/YYYY-MM-DD.csv   状态或时间戳变化的端口，一行一个
  snapshots/YYYY-MM-DD.json.gz   每天第一次抓到的原始 JSON（审计、恢复用）
  info/YYYY-MM.json.gz     站点详情，每月一版（站点会新增、改造）
  fetch_log.csv            每次运行一行：各状态数量、变化数、是否成功
reports/                   analyze.py 的输出
seed/                      2026-12-10 17:52 和 2026-12-11 00:27 两份手工快照（已导入）
scripts/
  fetch_endolla.py         抓取 + diff
  analyze.py               周报：故障区间、日汇总、整站事件、僵尸桩、共用功率假象、使用量代理
  import_snapshot.py       把紧凑快照当作一次抓取导入（只在建库时用过）
```

`changes` 的 `event` 列：`change` 状态变了；`ts_only` 状态没变但 `last_updated` 变了（两次抓取之间端口变过又变回来，比如一次短充电）；`new` / `removed` 端口出现或消失。

## 分析脚本输出的表

| 文件 | 内容 | 对应研究问题 |
|---|---|---|
| failure_intervals.csv | 每个端口每段异常（OUT_OF_ORDER / UNAVAILABLE / UNKNOWN）的开始、结束、时长；起点用数据自带的 `last_updated`，所以建库之前就开始的故障也有真实起点 | 可靠性测量、故障时长分布 |
| daily_summary.csv | 每天的异常数均值/极值、使用中端口数、变化数 | 日异常率曲线 |
| site_events.csv | 同一地点 ≥3 个端口在同一分钟内一起变化 | 整站离线 = 后台/供电事件，不是逐口硬件故障；区分通信失联与硬件故障 |
| zombie_candidates.csv | 显示 AVAILABLE 但 ≥30 天没有任何状态变化的端口 | 僵尸桩候选 |
| shared_power.csv | UNAVAILABLE 且同桩另一口 IN_USE | 共用功率造成的"假不可用"，清洗规则 |
| station_activity.csv | 每个桩观测到的充电开始次数（AVAILABLE→IN_USE）及两次抓取之间漏掉的短会话数 | 使用量代理，占用率预测的标签 |

## 已知的坑

- 10 分钟一抓会漏掉更短的会话；`ts_only` 行能部分补回（知道发生过，不知道时长）。
- `last_updated` 为 1970/1971 的端口从未上报过，当作"起点未知"。
- 同一地点各端口时间戳完全相同的异常，几乎都是后台或供电整体事件，不要按硬件故障统计。
- 仓库 60 天没有人工提交时 GitHub 会停掉定时任务；`fetch` 每次运行都会重新启用自己，但偶尔手动看一眼 Actions 页签是否绿色没坏处。
- 第一次运行前 `data/` 里已有两份种子快照和由它们生成的变化记录，脚本会在此基础上续写。

## 发布与署名

- 数据许可 CC BY 4.0，引用时写明来源：Ajuntament de Barcelona, Open Data BCN, dataset *Estat dels ports dels punts de recàrrega del vehicle elèctric de la ciutat de Barcelona*。
- 建议每个季度把 `data/` 打包上传一次 Zenodo，拿一个 DOI；这是开放数据论文和研究计划里"开放科学"那条贡献的实证。
