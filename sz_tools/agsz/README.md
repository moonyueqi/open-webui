# agsz 子项目

江苏省气象局 AGSZ 网格预报（EC 模式驱动）的 OpenWebUI 工具侧实现。与 [`fengche`](../fengche/README.md)
（苏州一带、逐小时0~24h）**完全独立**，互不依赖，只是接口设计风格保持一致。

## 目录结构

```
agsz/
├── README.md               ← 本文件（顶层导读）
├── deploy/                  部署套件（生产）
│   ├── docker-compose.yml
│   ├── .env.example
│   └── DEPLOY.md            完整的 Linux Docker 部署手册
├── sync/                    agsz-sync：FTP → 本地磁盘 定时同步（生产推荐，纯标准库无依赖）
│   ├── sync_agsz.py
│   ├── .env.example
│   └── README.md            systemd timer 一键安装 / 卸载 / 排障
└── tool_server/             服务：agsz-forecast（8767）
    ├── app/                 业务代码（FastAPI）
    ├── Dockerfile
    ├── requirements.txt
    ├── .env.example         单服务本地开发用
    └── README.md
```

数据样例位于仓库共享目录 `sz_tools/data_samples/AGSZ/`（不入库）。

**生产环境数据流**：`agsz-sync`（systemd timer，宿主机跑，不用 Docker）定时把 FTP
数据镜像到 `/bigdata/agsz/`，`agsz-forecast` 容器只读挂载该目录（`DATA_SOURCE=local`），
不实时连 FTP。原因见 [`sync/README.md`](sync/README.md)（AGSZ 单文件 70~170MB，实时拉
容易超时/重复下载/内存暴涨）。

## 快速开始

### 本地开发

```bash
conda activate leadsee-webui
cd agsz/tool_server && cp .env.example .env   # 默认 DATA_SOURCE=local，自动指向 ../../data_samples/AGSZ
cd ..
PYTHONPATH=tool_server python -m uvicorn app.main:app --host 0.0.0.0 --port 8767
```

详见 [`tool_server/README.md`](tool_server/README.md)。

### 生产部署（Linux Docker）

完整流程见 [`deploy/DEPLOY.md`](deploy/DEPLOY.md)。简要：

```bash
# 服务器：第1步，先装 agsz-sync 定时同步（见 sync/README.md），确认本地已有数据
```

```powershell
# 本地（仓库根目录）打包 agsz-forecast 工具服务
powershell -ExecutionPolicy Bypass -File scripts\pack_agsz.ps1
```

```bash
# 服务器：第2步，起 agsz-forecast 容器（读 agsz-sync 同步下来的本地目录）
unzip agsz_deploy_*.zip && cd agsz_deploy
cp .env.example .env   # 默认已指向本地目录，通常不用改
docker compose --env-file .env up -d --build
```

## 与 fengche 的差异一览

| | fengche | agsz |
|---|---|---|
| 覆盖范围 | 苏州一带（约 1.5°×1.8°） | 整个江苏省（约 4.6°×5.8°） |
| 起报频率 | 逐小时 | 每天 1 次（08:00 北京时） |
| 时效/分辨率 | 0~24h 逐时（单一） | 0~72h 逐时 + 0~240h 逐3小时（自动切换） |
| 文件组织 | 一个起报时刻一个 .nc（含全部要素） | 一个起报时刻多个 .nc（每要素一个文件） |
| 端口 | 8765（forecast）/ 8766（warning） | 8767 |

## 重要约定

1. **不要跨包 import fengche 的代码**：虽然 `datasource.py` 等模块实现相似，但两个服务独立部署、独立打包，各自保留一份副本。
2. **`data_samples/` 不入 git**，本地保留用于 `DATA_SOURCE=local` 调试。
3. AGSZ 的 `ww`（天气现象）、`ptype`（降水相态）编码含义均已获数据提供方确认。`ww12`（12小时天气现象代码）是提交国家局做一致性检验用的内部字段，地市业务不使用，已从工具服务和 `agsz-sync` 里整个移除（不解析、不同步）。详见 [`tool_server/README.md`](tool_server/README.md)。
4. **`sync/sync_agsz.py` 故意只用标准库**，不引入 fastapi / netCDF4 / python-dotenv 等依赖，方便脱离 Docker、脱离工具服务的虚拟环境单独跑在宿主机上（systemd timer）。修改时不要往里加第三方依赖。
5. `sync/sync_agsz.py` 里的 `FILES_TO_SYNC` 要和 `tool_server/app/var_meta.py` 里各要素的 `file_code` 保持同步：工具服务要用的要素目录如果改了，这两处都要改。
