# AGSZ 网格预报工具部署手册（Linux Docker）

把 `agsz-forecast`（AGSZ 网格预报查询）作为一个独立的 Docker sidecar 部署到已经在跑
OpenWebUI（可能还有 fengche）的 Linux 服务器上，**不影响现有容器**。

> 服务器：Linux + Docker；本地打包：Windows PowerShell。
> 仓库内源码位置（开发期参考）：`sz_tools/agsz/tool_server/`、同步任务 `sz_tools/agsz/sync/`、
> 本部署目录 `sz_tools/agsz/deploy/`。

**整体思路**（与 fengche 生产环境一致）：不让 `agsz-forecast` 容器实时连 FTP，而是
另起一个轻量定时任务（`agsz-sync`，跑在宿主机上，不用 Docker）把 FTP 数据镜像到
本地磁盘，`agsz-forecast` 只读该本地目录。原因见 [`sync/README.md`](../sync/README.md)
开头——AGSZ 单个要素文件 70~170MB，实时连 FTP 现拉有超时、重复下载、内存暴涨的风险。

---

## 0. 前提

- Linux + Docker Engine ≥ 20.10（`docker --version`）
- Docker Compose v2（`docker compose version` 能输出版本号）
- 服务器**能联网**访问 pip 清华源（Dockerfile 已换源；如果连不通见 §9 离线方案）
- 防火墙开放 **8767** 端口（OpenWebUI 容器要通过宿主机回调访问）
- AGSZ 的 FTP 账号密码（`10.127.13.192:2121`，用户名 `js_source`，密码找江苏省
  气象局数据提供方要）
- 本地磁盘至少留 **4~5GB** 给 `/bigdata/agsz`（默认保留3天数据，约3.6GB）
- 系统装了 `python3`（跑 `agsz-sync` 用，纯标准库无第三方依赖，装了 Python3 就够）

---

## 1. 本地打包（Windows）

在仓库根目录（PowerShell）执行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\pack_agsz.ps1
```

输出在 `dist\agsz_deploy_<时间戳>.zip`，里面同时包含 `agsz-forecast` 工具服务和
`agsz-sync` 同步脚本。

---

## 2. 上传 + 解压（Linux）

```bash
mkdir -p /opt/agsz
cd /opt/agsz
unzip agsz_deploy_<时间戳>.zip
cd agsz_deploy
ls
# docker-compose.yml  .env.example  DEPLOY.md  sync/  tool_server/
```

---

## 3. 先装 agsz-sync（同步 FTP 数据到本地磁盘）

**在 Docker 之外**，按 [`sync/README.md`](../sync/README.md) 的一键安装步骤（脚本
就是刚解压出来的 `agsz_deploy/sync/sync_agsz.py`），把它装成一个 systemd timer
（每 30 分钟同步一次，自动清理超过3天的旧数据）。

安装完手动跑一次确认数据落地：

```bash
systemctl start agsz-sync.service
journalctl -u agsz-sync.service --no-pager | tail -30
ls -la /bigdata/agsz/$(date +%Y)/$(date +%Y%m)/$(date +%Y%m%d)/
# 应该能看到 16 个 GRID_JSQX_PUBC_*.nc 文件
```

确认有数据之后，再继续下面的 Docker 部署。

---

## 4. 配置数据源

```bash
cp .env.example .env
vi .env
```

默认已经配好，**通常不用改**：

```env
DATA_SOURCE=local
LOCAL_BASE_DIR=/bigdata/agsz
PATH_TEMPLATE={Y}/{Ym}/{ymd}/GRID_JSQX_PUBC_{code}_AFJS_000_DT_{ymd}{HH}0000_{range}.nc
```

这是读 §3 `agsz-sync` 同步下来的本地目录，不需要额外配 FTP 账号；
`docker-compose.yml` 已经把这个目录以只读方式挂进容器。

如果暂时还没装好 `agsz-sync`、想先跑通验证，可以临时改回直连 FTP
（`.env.example` 里已经写好、注释掉了，取消注释即可）——**但不建议长期这样跑**，
大文件容易超时/慢：

```env
DATA_SOURCE=ftp
FTP_HOST=10.127.13.192
FTP_PORT=2121
FTP_USER=js_source
FTP_PASSWORD=填写实际密码
FTP_BASE_DIR=/
FTP_TIMEOUT=120
```

---

## 5. 起服务

```bash
cd /opt/agsz/agsz_deploy
docker compose --env-file .env up -d --build
```

第一次 build 会拉 `python:3.11-slim`、装 `libnetcdf-dev / libhdf5-dev` 与 Python 依赖，大约 3~8 分钟。

```bash
docker compose ps
docker compose logs -f
```

应能看到 `agsz-forecast` 是 `Up (healthy)`。

---

## 6. 防火墙开端口

**firewalld（RHEL / CentOS / Rocky）：**

```bash
sudo firewall-cmd --permanent --add-port=8767/tcp
sudo firewall-cmd --reload
```

**ufw（Ubuntu）：**

```bash
sudo ufw allow 8767/tcp
sudo ufw reload
```

---

## 7. 健康检查

```bash
curl http://localhost:8767/health
# {"status":"ok","version":"0.1.0","data_source":"local","timezone":"Asia/Shanghai","issue_hour":8}

curl "http://localhost:8767/agsz_forecast?lat=31.2989&lon=120.5853&location_name=苏州"
```

从其它机器或 OpenWebUI 容器内访问，把 `localhost` 换成宿主机内网 IP。

---

## 8. 在 OpenWebUI 接入

> Admin Settings → Settings → Tools → **+ Add Tool Server**

| 名称（自定） | OpenAPI URL |
|---|---|
| AGSZ 网格预报查询 | `http://<宿主机内网IP>:8767/openapi.json` |

> **不要写 `http://localhost:8767/...`**——OWUI 容器里的 `localhost` 是它自己。

保存后聊天框底部「工具」勾选后即可触发调用；建议和地理编码工具（高德 MCP）一起勾上。

---

## 9. 离线 / 内网环境（清华源也不通）

同 fengche 的处理方式：改 Dockerfile 里的镜像源，或在联网机器上 build 完镜像后 `docker save` 导出 tar 离线传输，详见 [`fengche/deploy/DEPLOY.md` §9](../../fengche/deploy/DEPLOY.md)（步骤通用，把镜像名换成 `agsz-forecast:latest`、compose 文件换成本目录的即可）。

---

## 10. 卸载

```bash
# 停 agsz-forecast 容器
cd /opt/agsz/agsz_deploy
docker compose --env-file .env down
docker image rm agsz-forecast:latest

# 停 agsz-sync 定时任务（见 sync/README.md 的卸载步骤）
systemctl disable --now agsz-sync.timer
rm -f /etc/systemd/system/agsz-sync.service /etc/systemd/system/agsz-sync.timer \
      /usr/local/bin/sync_agsz.py /etc/agsz-sync.env
systemctl daemon-reload

# 视情况决定是否删数据
rm -rf /bigdata/agsz
```

---

## 11. 常见问题

| 现象 | 处理 |
|---|---|
| `/health` 返回 `data_source: local` 但一直 404 `no_forecast_available` | 检查 `agsz-sync` 是否正常跑：`journalctl -u agsz-sync.service` 看有没有报错；`ls /bigdata/agsz/年/年月/年月日/` 确认本地有没有当天数据；AGSZ 每天08时起报，上游生成到齐一般要到10点半左右，之前查不到是正常的。 |
| `agsz-sync` 日志报 `连接 FTP 失败` / `SIZE ... 不存在/失败` | 前者是账号密码或网络问题；后者多数是正常的"文件还没生成"，不用管，下一轮会自动补上。 |
| 想临时验证 FTP 直连模式还能不能用 | `.env` 切回 `DATA_SOURCE=ftp`（见 §4），重启容器；确认能跑通后建议还是切回 `local` + `agsz-sync`。 |
| `/health` 正常但 OWUI 添加 Tool Server 超时 | 1) 防火墙没开 8767；2) URL 用了 `localhost`，需换宿主机内网 IP 或 `172.17.0.1`。 |
| build 时 apt/pip 卡死 | Dockerfile 里的清华镜像源换成 `mirrors.aliyun.com` 或公司内部镜像。 |
| 想直接看一次输出长什么样 | 浏览器打开 `http://<宿主IP>:8767/docs`（Swagger UI），点 `/agsz_forecast` → Try it out → Execute。 |
| `ww` 天气现象标签显示"未知编码(x)" | 该代码不在已确认的 QX/T 740 标准表范围内（比如雾/沙尘等其它现象分类的代码），不代表数据异常，详见 [`tool_server/README.md`](../tool_server/README.md)。 |
| 想要12小时天气现象/白天夜间预报 | 本工具不提供 `ww12`（数据提供方确认是内部字段，地市业务不用，已整个移除），直接用主序列的 `ww`（逐3小时）自己按时间段归纳即可。 |
| `/bigdata/agsz` 磁盘一直涨 | 检查 `agsz-sync` 的 `AGSZ_RETENTION_DAYS` 有没有生效（正常日志里每次都会打一行"清理过期目录 N 个"）；也可以手动 `du -sh /bigdata/agsz/*/*/*` 看看是不是有某天目录没被清理。 |
