# AGSZ Forecast Tool Server

江苏省气象局 AGSZ 网格预报（EC 模式驱动）的 OpenAPI Tool Server。配合 Open WebUI 的
「Tool Server」机制和已配置的高德地图 MCP，让大模型用一句话完成「地名 → 经纬度 → 未来若干小时天气」。

与 [`fengche/tool_server`](../../fengche/tool_server/README.md)（苏州一带、逐小时0~24h）的关系：**完全独立部署、互不依赖**，仅接口风格相似，方便同一个模型同时接入两者。

## 功能

- 暴露 `POST /agsz_forecast` 与 `GET /agsz_forecast`，输入 WGS84 经纬度，返回未来若干小时的多要素网格预报。
- 覆盖整个江苏省（约 30.65~35.25°N, 116.2~122.0°E，分辨率约 1km），比风掣（仅苏州一带）范围大很多。
- AGSZ **每天只在 08:00（北京时）起报一次**；本工具自动按天回退查找最近一份就绪批次（默认最多回退 3 天）。
- 提供两套时效/分辨率，按 `hours` 参数或目标时刻自动选择（也可用 `resolution` 强制指定）：
  - `hourly`：0~72 小时，逐 1 小时
  - `3h`：0~240 小时，逐 3 小时
- 主序列要素（10 项，默认全返回）：`t2m`（2米气温 ℃）、`rh2m`（2米相对湿度 %）、`cloud`（总云量 %）、
  `u10m`/`v10m`（10米风分量 m/s）、`ws`/`wd`（10米风速/风向，本工具由 U/V 计算得出）、
  `ptype`（降水相态代码，附带**已官方确认**的中文标签）、`ww`（天气现象代码，附带**已官方确认**的
  中文标签）、`tp`（降水量 mm；逐时分辨率下是过去1小时，逐3小时分辨率下是过去3小时）。
- 附加周期要素（仅逐3小时分辨率下有效，单独放在 `period_summary`，因为步长与主序列不同）：
  `tmax`/`tmin`（逐24小时的日最高/最低气温）。
- 支持 `target_time_iso` / `target_lead_hours` 查询具体时刻是否在预报时效内。
- 输出含中文摘要文案，模型可直接转给用户。

## 编码类要素说明：`ww` 和 `ptype` 均已官方确认

- **`ww`（天气现象代码）**：已按 **QX/T 740《基于网格预报的城镇预报生成规范 天气现象》** 官方标准表
  核对确认（数据提供方直接提供的表格截图），见 `var_meta.py` 的 `WW_CODE_TABLE`：
  `0晴 1多云 2阴 4雷阵雨 5雷阵雨并伴有冰雹 6雨夹雪 7小雨 8中雨 9大雨 10暴雨 11大暴雨 12特大暴雨
  14小雪 15中雪 16大雪 17暴雪 19冻雨 36大暴雪 37特大暴雪`。**注意编码不连续**（比如没有
  13/18/20~35，这些大概率属于雾/沙尘等其它现象分类表，我们没拿到），遇到表外的代码会返回
  `"未知编码(x)"`，不会瞎编标签。标准表里还给了每个现象的"影响级"（数值越小越严重，1=特大暴雨/
  特大暴雪、31=晴），存在 `WW_IMPACT_LEVEL` 里，摘要文案会用它挑"期间最显著的天气现象"。
- **`ptype`（降水相态代码）**：已向数据提供方确认，共5个值（`PTYPE_CODE_TABLE`）：
  `-1无降水 1降水 2混合降水 3降雪 4冻雨`。此前用7月样例数据交叉验证过（跟 `TP1H` 逐格点对比），
  `-1`/`1` 与"有无降水"100% 对应，与官方定义完全吻合。返回时每行会附带 `ptype_label`；
  出现 2/3/4（混合/降雪/冻雨）时，`summary` 里会专门加一句"降水相态提醒"。

> **`WW12`（12小时天气现象代码）不支持**：数据提供方确认这是提交国家局做「城镇报 vs 网格预报」
> 一致性检验用的内部字段，地市业务用不到——本工具、`agsz-sync` 同步脚本都已把它整个移除
> （不解析、不同步该文件），需要12小时/白天夜间粒度的天气现象，请自行用主序列的 `ww`（逐3小时）归纳。

## ⚠️ 生产环境请用 `DATA_SOURCE=local` + 定时同步，不要实时连 FTP

AGSZ 单个要素文件 70~170MB（一天全量约 1.2GB），如果工具服务每次请求都实时连 FTP
现拉，会有 socket 超时、同一批次被反复重复下载、并发请求内存暴涨等风险。生产环境
请用 [`sz_tools/agsz/sync/`](../sync/README.md) 里的 `agsz-sync` 定时任务把数据
镜像到本地磁盘，工具服务用 `DATA_SOURCE=local` 只读该目录（与 fengche 生产环境的
做法一致）。`DATA_SOURCE=ftp` 仍然支持，但只建议临时/调试用。

## 接口

### `POST /agsz_forecast`

请求体：

```json
{
  "lat": 31.2989,
  "lon": 120.5853,
  "location_name": "苏州",
  "variables": ["t2m", "ws", "tp", "ww"],
  "hours": 72,
  "request_time_iso": "2026-07-30T10:00:00+08:00"
}
```

- `lat` / `lon`：必填。请由上游地理编码工具（如高德 MCP）提供，**不要让模型自己编**。
- `location_name`：可选，仅用于摘要文案。
- `variables`：可选，见上方"主序列要素"列表。省略返回默认 10 项。
- `period_variables`：可选，`tmax`/`tmin`，仅逐3小时分辨率下生效。省略则全返回。
- `hours`：可选，1~240。省略默认 72（走逐时）。
- `resolution`：可选，`auto`（默认，按 hours/目标时刻自动判断）/ `hourly` / `3h`。
- `target_time_iso` / `target_lead_hours`：可选，查询具体时刻。
- `request_time_iso`：可选，仅用于复现/调试。

### 成功响应（节选）

```json
{
  "query": { "lat": 31.2989, "lon": 120.5853, "location_name": "苏州" },
  "forecast_source": {
    "issue_time": "2026-07-30T08:00:00+08:00",
    "resolution": "hourly",
    "step_hours": 1,
    "horizon_hours": 72,
    "file_uris": ["file:///.../GRID_JSQX_PUBC_TMP_..._000-072.nc", "..."],
    "fallback_days_back": 0,
    "data_source_kind": "local"
  },
  "grid_point": { "lat": 31.30, "lon": 120.58, "distance_km": 0.12 },
  "coverage": { "lat": [30.65, 35.25], "lon": [116.2, 122.0] },
  "labels": { "t2m": { "label": "2米气温", "unit": "℃" } },
  "weather_code_table": { "0": "晴", "1": "多云", "...": "..." },
  "ptype_code_table": { "-1": "无降水", "1": "降水", "2": "混合降水", "3": "降雪", "4": "冻雨" },
  "forecast": [
    { "lead_hour": 1, "valid_time": "2026-07-30T09:00:00+08:00",
      "values": { "t2m": 34.4, "ws": 1.52, "tp": 0.0, "ww": 0.0, "ptype": -1.0 },
      "ww_label": "晴", "ptype_label": "无降水" }
  ],
  "period_summary": null,
  "summary": "苏州（最近格点 31.30°N, 120.58°E，距查询点约 0.12 km）AGSZ 网格预报：…"
}
```

`period_summary`（仅 `resolution=3h` 时非空）：

```json
{
  "tmax": [{ "lead_start": 0, "lead_end": 24, "valid_time_end": "2026-07-31T08:00:00+08:00", "value": 40.0 }],
  "tmin": [{ "lead_start": 0, "lead_end": 24, "value": 29.4 }]
}
```

### 错误形式（结构化，便于模型自行纠正）

- 缺坐标：`{ "error": "missing_coordinates", "hint": "..." }`
- 越界：`{ "error": "out_of_coverage", "hint": "...", "coverage": {...} }`
- 要素名不识别：`{ "error": "unknown_variables", "hint": "..." }`
- 目标时刻超出该分辨率时效：`{ "error": "out_of_horizon", "hint": "..." }`
- 找不到任何起报批次：HTTP 404 `{ "error": "no_forecast_available", ... }`
- 数据源读取失败：HTTP 502 / `nc_parse_failed`

### `GET /health`

```json
{ "status": "ok", "version": "0.1.0", "data_source": "local", "timezone": "Asia/Shanghai", "issue_hour": 8 }
```

## 本地运行（开发/测试）

推荐用 `leadsee-webui` 这个 conda 环境，里面已经装好 `netCDF4`：

```bash
conda activate leadsee-webui
cd sz_tools/agsz/tool_server

# 复制环境文件，按需修改（默认 DATA_SOURCE=local，自动指向 sz_tools/data_samples/AGSZ/）
cp .env.example .env

pip install fastapi==0.115.5 "uvicorn[standard]==0.32.1" python-dotenv==1.0.1 pydantic==2.10.3

# 启动服务（在 sz_tools/agsz 目录运行）
cd ..
PYTHONPATH=tool_server python -m uvicorn app.main:app --host 0.0.0.0 --port 8767
```

测试：

```bash
# 苏州，72小时逐时（默认）
curl "http://localhost:8767/agsz_forecast?lat=31.2989&lon=120.5853&location_name=苏州&request_time_iso=2026-07-30T10:00:00%2B08:00"

# 未来100小时 -> 自动切到逐3小时分辨率
curl "http://localhost:8767/agsz_forecast?lat=31.2989&lon=120.5853&hours=100"

# 南京（省内但非苏州，仍在覆盖范围内）
curl "http://localhost:8767/agsz_forecast?lat=32.06&lon=118.80"

# 北京（越界）
curl "http://localhost:8767/agsz_forecast?lat=39.9042&lon=116.4074"

# OpenAPI 描述
curl "http://localhost:8767/openapi.json" | head -c 500
```

## Docker 部署

见 [`agsz/deploy/DEPLOY.md`](../deploy/DEPLOY.md)。

## 在 Open WebUI 中使用

同风掣工具的用法：聊天框同时勾选「高德地图 MCP」+「AGSZ 网格预报」，一句话即可：

> 查询无锡未来一周的天气

模型会自动：地理编码 → 判断需要 >72 小时 → 调用本工具并自动切到逐3小时分辨率 → 整理成中文回复。

## 覆盖范围参考

- 纬度：30.65°N ~ 35.25°N
- 经度：116.2°E ~ 122.0°E
- 分辨率：约 0.01°（≈1 km）

覆盖整个江苏省（南京、苏州、无锡、常州、镇江、扬州、南通、盐城、淮安、宿迁、徐州、连云港、泰州 等）。
范围外城市（会被拒绝）：上海（大部分、边界外一点点）、杭州、合肥、北京 等。

## 数据结构说明

每个起报批次由多份 `.nc` 文件组成（**一个要素一个文件**，不像风掣把所有要素放一个文件里），命名规则：

```
GRID_JSQX_PUBC_{要素代码}_AFJS_000_DT_{起报时间ymdHHMMSS}_{时效范围}.nc
```

例：`GRID_JSQX_PUBC_TMP_AFJS_000_DT_20260730080000_000-072.nc`

| 要素代码 | 逐时(000-072) | 逐3小时(000-240) | 说明 |
|---|---|---|---|
| TMP | ✓ | ✓ | 2米气温（℃） |
| RH2M | ✓ | ✓ | 2米相对湿度（%） |
| ECT | ✓ | ✓ | 总云量（%） |
| EDA | ✓ | ✓ | 内含 U/V 两个变量，10米风分量（m/s） |
| PPH | ✓ | ✓ | 内含 PTYPE 变量，降水相态代码 |
| WW | ✓ | ✓ | 天气现象代码 |
| TP1H | ✓ | — | 过去1小时降水量（mm） |
| TP3H | — | ✓ | 过去3小时降水量（mm） |
| TMAX / TMIN | — | ✓（逐24小时，10个时次） | 日最高/最低气温（℃） |

> FTP 上其实还有个 `WW12`（逐12小时天气现象代码）文件，但数据提供方确认它是提交国家局做
> 一致性检验用的内部字段，地市业务不用，本工具和 `agsz-sync` 都不解析/不同步它。

维度均为 `(time, lat, lon)`，`lat=461`、`lon=581`；`time` 变量的值就是相对起报时刻的
lead hours（如逐时文件里 `time=[1,2,...,72]`，逐3小时文件里 `time=[3,6,...,240]`）。

起报频率：每天一次，08:00（北京时）。

路径布局通过 `PATH_TEMPLATE` 环境变量配置，占位符见 [`.env.example`](.env.example)。
FTP 端已实测确认为年/年月/年月日三层分层（如 `2026/202607/20260730/GRID_JSQX_PUBC_TMP_..._000-072.nc`），
本地开发默认平铺（对应 `data_samples/AGSZ/` 样例），两者的默认模板会根据 `DATA_SOURCE` 自动选择。

## 故障排查

- **`/health` 返回 `data_source: local` 但找不到文件**：检查 `LOCAL_BASE_DIR` 是否为相对当前工作目录的正确路径，或改成绝对路径；确认目录下确实有当天/最近几天的 `.nc` 文件；如果是生产环境用 `agsz-sync` 同步的目录，先看 `journalctl -u agsz-sync.service` 确认同步任务本身是否正常。
- **FTP 模式连不上**：先用 `python -c "from ftplib import FTP; FTP().connect('IP', PORT, 30); print('ok')"` 确认网络可达；再用 FTP 客户端登录确认实际目录结构是否与 `PATH_TEMPLATE` 一致。
- **一直 404 `no_forecast_available`**：AGSZ 每天只在 08 时起报一次，若上游数据同步有延迟，当天数据可能要等一段时间才就绪；也可能是 `PATH_TEMPLATE` / `LOCAL_BASE_DIR` 配置与实际目录不符，或者 `agsz-sync` 没跑起来。
- **模型不调用本工具或乱编坐标**：确认聊天框两个工具都勾上了；系统提示词里强调"查天气先调地理编码、再调 AGSZ 网格预报"。
