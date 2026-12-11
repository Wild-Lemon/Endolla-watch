# endolla-watch · 伊比利亚公共充电状态存档

公共充电桩的实时状态（可用 / 使用中 / 故障）各国现在都按 AFIR 法规公开了，但都**只给当前时刻，没有历史**。这个仓库把状态定时抓下来、只保存变化，日积月累就是一份充电基础设施可靠性与占用的时间序列。三层数据源，精度由细到粗：

| 层 | 来源 | 覆盖 | 内容 | 间隔 | 跑在哪 | 许可 |
|---|---|---|---|---|---|---|
| 1 巴塞罗那 | Open Data BCN，市政网络 Endolla | 1,420 口 | 逐口状态 + 逐口最近变化时间 | 10 min | 家里的 Windows 电脑（门户封云服务器 IP） | CC BY 4.0 |
| 2 葡萄牙全国 | 国家接入点 NAP，MOBI.E 发布 | 约 9,000 站 / 20,000 点 | 逐点状态 + 运营商计价；无逐点时间戳 | 5 min | GitHub Actions | 待核实原文（AFIR 要求 NAP 免费开放） |
| 3 西班牙全国 | Mapa REVE 外部 API（Red Eléctrica） | 约 25,000 点 | 在役/停运 + 价格（增量） | 每小时 ≤5 次 | 待申请 key 后接入 | 以批准条款为准 |

## 第 1 层：巴塞罗那（本机运行）

Open Data BCN 的 `estat-ports-recarrega-electric`（GELFS 0.96，约 158 KB）对 GitHub/Azure 机房 IP 返回 nginx 403，所以在自己的电脑上抓：

1. 装好 Python 3（安装时勾 "Add python.exe to PATH"）。
2. 双击 `windows\install_task.bat`：装依赖、注册每 10 分钟运行一次的计划任务 `EndollaWatch`、立刻抓一次。
3. 结果在 `data\`：`run.log` 每次一行；`changes\YYYY-MM-DD.csv` 变化记录；`snapshots\` 每日原始 JSON；`info\` 每月站点详情；`fetch_log.csv` 每次运行的状态计数。
4. 周报：双击 `windows\run_analysis.bat`，输出在 `reports\`。卸载：`windows\uninstall_task.bat`。

电脑睡眠时不抓，日志里会有洞；分析一律按真实 `fetched_at` 计算。

## 第 2 层：葡萄牙全国（GitHub Actions）

NAP 以 DATEX II v3 公开，不需要 key，也不封 GitHub IP：

- 状态 `https://pgm.mobie.pt/integration/nap/evActualStatus`（约 38 MB，每 5 分钟左右重新发布）
- 静态 `https://pgm.mobie.pt/integration/nap/evChargingInfra`（约 185 MB，每月解析一次）

`.github/workflows/fetch_mobie.yml` 每 5 分钟运行 `scripts/fetch_mobie.py`，写到 `data/pt/`：

```
state/latest.json           {点: [状态, 计价签名]}
state/points.json           {点: [站点, 桩]}
changes/YYYY-MM-DD/HH.csv   每小时一个变化文件：fetched_at,key,event,prev_status,status,price
snapshots/YYYY-MM-DD.json.gz 每天第一份压缩状态
info/YYYY-MM.csv.gz         静态点位表：坐标、城市、邮编、NUTS、运营商、EVSE 编号、接口、最大功率
fetch_log.csv               每次运行一行：发布时间、各状态数量、变化数
```

状态词表（DATEX II）：available / charging / reserved / outOfOrder / inoperative / unknown / blocked / planned。`event` 列：`change` 状态变了，`price` 计价变了，`new` / `removed` 点出现或消失。

要让它跑起来：仓库 Settings → Actions → General → Workflow permissions 选 **Read and write**；Actions 页签 → fetch-mobie → Run workflow 跑第一次，之后自动。

## 第 3 层：西班牙全国（待接入）

Mapa REVE 提供正式的外部 API：在 `mapareve.es/api-contacto` 申请免费 key，文档在 `mapareve.es/docs/api/external/v1`。每个查询每小时最多 5 次。可增量拉取的有 `/evses/operational_status`（全国在役/停运）、`/connectors/tariffs`（价格）、`/locations`；逐点占用状态只能单点查询，不适合全国轮询。网页地图背后的 `/api/public/v1` 没有文档、有防火墙，不要用。

## 仓库里有什么

```
scripts/
  fetch_endolla.py     巴塞罗那抓取 + diff
  fetch_mobie.py       葡萄牙 NAP 抓取 + diff（流式解析，不整个读入内存）
  analyze.py           周报（目前只覆盖巴塞罗那）：故障区间、日汇总、整站事件、僵尸桩、共用功率假象、使用量代理
  import_snapshot.py   把紧凑快照当作一次抓取导入（建库时用过一次）
windows/               Windows 计划任务：安装、卸载、手动跑分析
.github/workflows/
  fetch_mobie.yml      葡萄牙，每 5 分钟
  analyze.yml          每周一出报告
  fetch.yml            巴塞罗那（已无定时，仅手动；门户封 GitHub IP）
data/                  巴塞罗那数据（本机产生，定期手动推上来备份）
data/pt/               葡萄牙数据（Actions 自动提交）
reports/               analyze.py 的输出
seed/                  2026-12-10 / 12-11 两份手工快照（已导入）
```

## 分析脚本输出的表

| 文件 | 内容 | 对应研究问题 |
|---|---|---|
| failure_intervals.csv | 每个端口每段异常的开始、结束、时长；起点用数据自带的时间戳，建库之前开始的故障也有真实起点 | 可靠性测量、故障时长分布 |
| daily_summary.csv | 每天的异常数均值/极值、使用中端口数、变化数 | 日异常率曲线 |
| site_events.csv | 同一地点 ≥3 个端口在同一分钟内一起变化 | 整站离线 = 后台/供电事件，区分通信失联与硬件故障 |
| zombie_candidates.csv | 显示可用但 ≥30 天没有任何状态变化的端口 | 僵尸桩候选 |
| shared_power.csv | 不可用且同桩另一口使用中 | 共用功率造成的"假不可用"，清洗规则 |
| station_activity.csv | 每个桩观测到的充电开始次数及两次抓取之间漏掉的短会话数 | 使用量代理，占用率预测的标签 |

## 已知的坑

- 10 分钟一抓会漏掉更短的会话；巴塞罗那的 `ts_only` 行能部分补回（知道发生过，不知道时长）。葡萄牙没有逐点时间戳，漏掉就是漏掉。
- `last_updated` 为 1970/1971 的端口从未上报过，当作"起点未知"。
- 同一地点各端口时间戳完全相同的异常，几乎都是后台或供电整体事件，不要按硬件故障统计。
- 两个源的状态词表不同（Endolla 的 IN_USE = DATEX 的 charging），合并分析前先映射到一套。
- GitHub 定时任务不保证准点；仓库 60 天无人工提交会停掉定时任务，workflow 每次运行会重新启用自己。
- 仓库体积：葡萄牙每天二三十 MB 纯文本变化记录，git 压缩后远小于此；每季度打包传 Zenodo 后可从仓库清掉旧月份。

## 发布与署名

- 巴塞罗那数据 CC BY 4.0，引用：Ajuntament de Barcelona, Open Data BCN, *Estat dels ports dels punts de recàrrega del vehicle elèctric de la ciutat de Barcelona*。
- 葡萄牙数据来源：MOBI.E / Ponto de Acesso Nacional（DATEX II），再分发前核实许可原文。
- 建议每季度把 `data/` 打包上传 Zenodo 取得 DOI；这是开放数据论文和研究计划里"开放科学"那条贡献的实证。
