# radar_push — 雷达实况+外推 → 企业微信自动推送

独立的后台守护服务（与 fengche / OpenWebUI 完全解耦）。定时扫描雷达组合反射率
实况 nc，检测苏州市外 50km 缓冲区内的强回波块，结合外推产品推断未来 1 小时的
移动方向 / 受影响区县乡镇 / 强度等级，按预设话术生成文本 + 实况图，去重后推送到
企业微信群机器人。

## 工作流程

```
每 60s 扫描
  └─ 找最新实况 Cr (Mosaic{UTC时间戳}_Cr.nc)
       └─ 缓冲区内强回波块检测 (>=35dBZ 且四连通>=4格点)
            └─ 命中 → 读同名 TreRef (单文件 21 帧，取未来 1h 的 tick1~10)
                 └─ 外推: 方向 / 影响区县乡镇 / 强度极值 / 增强减弱 / 是否入市
                      └─ 去重判定 (首次/升级/跨边界25-10-5km-入市/>=45持续/新区县)
                           └─ 命中 → 渲染实况图 + 拼文本
                                → 企业微信推送 + FTP 落盘（可选）
                                → 拼装"短临提醒"卡片图落盘（供 open-webui 展示，可选）
```

## 目录结构

```
radar_push/
├── app/
│   ├── config.py          配置（SFTP / 阈值 / webhook）
│   ├── datasource.py      SFTP（生产）+ 本地（测试）数据源
│   ├── radar_finder.py    定位最新 Cr 与同名 TreRef
│   ├── nc_reader.py       解析 data/lat/lon/tss，屏蔽缺测(-32768/-128)
│   ├── geo.py             加载 geojson，生成网格掩膜 + 到市界距离
│   ├── echo_detect.py     强回波块检测（scipy 连通域）
│   ├── extrapolation.py   外推方向/影响/强度/趋势
│   ├── templates.py       推送话术文本
│   ├── plotter.py         渲染实况图 PNG
│   ├── card_render.py     拼装"短临提醒"卡片图（实况图+文案），供 ai_forecaster_alert_tool 使用
│   │                      （字体用 data/fonts/ 内置的 HarmonyOS Sans SC，与 open-webui 前端同款）
│   ├── ftp_uploader.py    推送结果（图+文案）上传到 FTP 目录（可选）
│   ├── archive.py         推送结果（图+文案）另存一份到本机产品目录
│   ├── notifier.py        企业微信群机器人 webhook
│   ├── dedup.py           去重状态机（state/dedup_state.json）
│   └── main.py            调度循环 + /health (FastAPI)
├── data/                  预生成 geojson（市界/缓冲区/区县/乡镇）
│   ├── fonts/             卡片用字体（HarmonyOS Sans SC ttf，由 scripts/convert_fonts.py 生成）
│   └── mascots/           卡片吉祥物素材（可选，见该目录 README.md）
├── scripts/build_geojson.py  从 shp 离线生成 data/*.geojson
├── deploy/                docker-compose.yml + .env.example
├── Dockerfile
├── requirements.txt       运行时依赖（无 geopandas/GDAL）
└── requirements-build.txt 离线生成 geojson 用
```

## 部署

```bash
cd radar_push/deploy
cp .env.example .env
# 编辑 .env：填 SFTP_PASSWORD 和 WECOM_WEBHOOK_URL
docker compose --env-file .env up -d --build
```

健康检查：`curl http://<宿主IP>:8770/health`（`runtime.last_card` 是最近一次卡片图生成结果）

## 产品输出位置（一次推送产出三份）

除了发企业微信，每次推送还会把结果落到下面三处。三者互相独立、也与企业微信解耦：
任一处失败只记日志，不影响推送和其余几处。

| 用途 | 宿主机目录 | 容器内目录 | 命名 | 保留 |
| --- | --- | --- | --- | --- |
| 本地产品归档（供其它系统取用） | `/root/opt/data/product/radar-push` | `/app/output/product` | `radar_YYYYMMDD_HHMM.txt` + `radar_YYYYMMDD_HHMM.png` | txt/png 各 1000 个，超出删最旧 |
| 卡片图（供 open-webui 工具展示） | `/root/opt/data/pic/radar-push` | `/app/output/ai_forecaster_demo` | `MMDDHHMM.png` | 300 个 |
| FTP 上传（外部服务器） | 远程 `data/image/radar` | — | `radar_YYYYMMDD_HHMM.txt` / `.png` | 不清理 |

时间戳一律是观测时刻（北京时）。举例：`radar_20260814_2112.txt`（推送文案）
+ `radar_20260814_2112.png`（雷达实况图），对应的卡片图是 `08142112.png`。

几点要留意：

- 卡片图的命名**不带年份、也没有前缀**，这是 `ai_forecaster_alert_tool` 约定的扫描
  格式（详见下面「"短临提醒"卡片图」一节），**不能改**；该目录同时以只读方式挂给
  open-webui 容器。
- FTP 的目标服务器与凭据在 `deploy/.env`（`FTP_HOST` / `FTP_PORT` / `FTP_REMOTE_DIR`），
  远程目录会逐级自动创建。
- 本地归档与 FTP 用的是同一套命名，便于两边对账。
- `/health` 里 `runtime.last_archive` / `last_ftp` / `last_card` 分别是三处最近一次的结果。

本地归档的相关配置项（`deploy/.env`）：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ARCHIVE_ENABLED` | `true` | 是否归档，`false` 则完全跳过 |
| `ARCHIVE_OUTPUT_DIR` | `/app/output/product` | 容器内归档目录 |
| `ARCHIVE_MAX_KEEP` | `1000` | 每种后缀（txt/png）最多保留的文件数，超出按最旧优先清理 |
| `PRODUCT_ARCHIVE_HOST_DIR` | `/root/opt/data/product/radar-push` | 宿主机归档目录（compose 挂载用） |

open-webui 侧边栏的「短临提醒」页读的就是本地归档这一份（只读挂载到容器内
`/app/backend/data/product/radar-push`，见仓库根 `docker-compose.yaml` 的
`NOWCAST_PRODUCT_HOST_DIR`），两边配成同一宿主机路径即可打通。

## 补算历史过程（服务刚上线、产品目录还是空的时）

生产 worker 每轮只处理"当前最新的那一帧"，服务上线前的过程不会自动补出来。
`scripts/replay.py` 用历史 nc 逐帧重跑完整决策链（节流/去重按历史真实间隔推进），
命中推送的时次照常走归档，产品就会出现在「短临提醒」页：

```bash
# 补算 8月14日 20:00-21:00（北京时）。STATE_DIR 换成独立目录，避免污染实时去重状态；
# CARD_ENABLED=false 是不想让补算的卡片图混进 AI 预报员工具的目录，需要就去掉。
docker exec -e STATE_DIR=/app/state/replay -e CARD_ENABLED=false radar-push \
    python scripts/replay.py --from "2026-08-14 20:00" --to "2026-08-14 21:00"
```

回放不发企业微信、不传 FTP（脚本内部强制），但**归档照常写 `ARCHIVE_OUTPUT_DIR`**，
也就是产品目录。想先试跑看看效果，加 `--out /app/state/replay_out --show-text`
把文案和图另存一份到临时目录并打印（注意归档那一份仍会写，不想写就同时
`-e ARCHIVE_ENABLED=false`）。

## "短临提醒"卡片图（供 open-webui 展示）

每次触发企业微信推送时，`card_render.py` 会把同一份雷达实况 PNG + 推送文案，拼成一张完整的
"短临提醒"卡片图（标题条 + 雷达实况图 + 监测实况/AI预报/具体影响乡镇（街道）三段文字），
按 `MMDDHHMM.png` 命名（如 `08021536.png` = 8月2日15:36）写到 `CARD_OUTPUT_DIR`。

open-webui 侧的 `ai_forecaster_alert_tool.py` 工具就是按这个命名扫描目录、把最新/指定时刻
的图返回给用户的。两个服务需部署在**同一台宿主机**，并通过同一个宿主机目录共享：

- `radar_push` 这边（`deploy/docker-compose.yml`）：挂到容器内 `/app/output/ai_forecaster_demo`（可写）
- `open-webui` 那边（仓库根目录 `docker-compose.yaml`）：只读挂到 `/app/backend/data/ai_forecaster_demo`

两处 compose 都读同一个环境变量 `AI_FORECASTER_HOST_DIR`（默认 `/root/opt/data/pic/radar-push`），
只要两边 `.env` 里配成同一个路径即可自动打通，无需改代码。

相关配置项（`deploy/.env`）：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CARD_ENABLED` | `true` | 是否生成卡片图，`false` 则完全跳过（不影响企业微信/FTP） |
| `CARD_OUTPUT_DIR` | `/app/output/ai_forecaster_demo` | 容器内输出目录 |
| `CARD_MAX_KEEP` | `300` | 目录内最多保留的图片数，超出按最旧优先清理，避免磁盘无限增长 |
| `AI_FORECASTER_HOST_DIR` | `/root/opt/data/pic/radar-push` | 宿主机共享目录，需与 open-webui 主 compose 的同名变量一致 |

卡片里"AI预报员短临提醒"面板第一个分段左侧的吉祥物小人目前是占位的，把 PNG 放到
`data/mascots/avatar.png`（尺寸建议见该目录下 `README.md`）后重新构建镜像即可自动贴上；
没有文件时该分段和其余分段一样从左边距起排，不影响正常出图。

## 重新生成边界 geojson（仅当 shp 变化时）

需要 geopandas/GDAL 环境（如 conda）：

```bash
pip install -r requirements-build.txt
python scripts/build_geojson.py
```

源 shp 路径可用环境变量覆盖：`COUNTY_SHP` / `TOWNSHIP_SHP` / `RADAR_SHP_BASE`。

## 关键数据结构（实测）

- 文件名 `Mosaic{YYYYMMDDHHMMSS}_Cr.nc` / `_TreRef.nc`，时间戳为 UTC。
- 反射率变量 `data`：Cr 为 `(layer,lat,lon)` 取 `data[0]`；
  TreRef 为 `(tss=21,layer,lat,lon)` 单文件含 21 帧（6min/帧，tick 0~120min）。
- 网格 1000×1250、约 0.005°（≈500m）；缺测 `-32768`(超范围)/`-128`(无回波)。

## 待补充 / 已知简化

- 实况产品（≥20mm/h 短时强降水、≥7级雷暴大风）占位符暂未拼入文本（按文档要求）。
- 去重轨迹按"接近轨迹 + 各区县"建模，未做多回波团的独立 ID 追踪。
- 上游/局地来源判定按"当前市内是否已有强回波"近似。
