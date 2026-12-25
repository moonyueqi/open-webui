# agsz-sync —— AGSZ 数据 FTP → 本地目录 定时同步

## 解决什么问题

AGSZ 网格预报的原始数据在江苏省气象局 FTP 上，单个要素文件 70~170MB，一天全量约
1.2GB。如果 `agsz-forecast` 工具服务每次收到 HTTP 请求都实时连 FTP 现拉文件
（`DATA_SOURCE=ftp`），会有几个问题：

- socket 超时风险（网络稍卡，几百 MB 的传输容易撞上超时）。
- 同一个起报批次被反复重复下载——10 个用户问 10 个城市的天气，会被下载 10 遍同样的文件。
- 并发请求时内存占用叠加，小内存服务器容易被打爆。

本方案参照风掣（fengche）生产环境现在的做法：**另起一个轻量级定时任务，把 FTP
数据镜像到服务器本地目录，工具服务永远只读本地磁盘**（`DATA_SOURCE=local`），
彻底避开上面这些问题。同时自动清理超过保留天数的旧数据，避免磁盘被打满。

`sync_agsz.py` 不依赖任何第三方库（只用 Python 标准库），可以在任意一台能连
FTP 的机器/容器上直接跑，不需要装 fastapi / netCDF4 等工具服务本身的依赖。

## 目录布局

同步到本地后的目录结构，与 `agsz_tool_server` 的 `DATA_SOURCE=local` 默认路径
模板完全一致（`{Y}/{Ym}/{ymd}/...`），两边不用改任何 `PATH_TEMPLATE`：

```
/bigdata/agsz/
└── 2026/
    └── 202607/
        └── 20260730/
            ├── GRID_JSQX_PUBC_TMP_AFJS_000_DT_20260730080000_000-072.nc
            ├── GRID_JSQX_PUBC_TMP_AFJS_000_DT_20260730080000_000-240.nc
            └── ...（共 16 个要素文件，见 sync_agsz.py 里的 FILES_TO_SYNC）
```

只同步工具服务实际会用到的 16 份文件（跳过 `000-024` 那三份冗余文件、以及地市业务
不使用的 `WW12`），单天约 1.2GB；默认保留最近 3 天，总占用约 3.6GB。

## 一键安装（Linux，root 执行）

假设仓库已经在服务器上（比如通过 `sz_tools/agsz` 打包上传，或直接 git clone）。

```bash
# 0) 准备本地数据目录
mkdir -p /bigdata/agsz

# 1) 同步脚本（改成你实际的仓库路径，或者直接把 sync_agsz.py 拷到 /usr/local/bin/）
install -m 755 /path/to/sz_tools/agsz/sync/sync_agsz.py /usr/local/bin/sync_agsz.py

# 2) 环境变量文件（含密码，权限收紧到只有 root 可读）
cat > /etc/agsz-sync.env <<'EOF'
AGSZ_FTP_HOST=10.127.13.192
AGSZ_FTP_PORT=2121
AGSZ_FTP_USER=js_source
AGSZ_FTP_PASSWORD=填写实际密码
AGSZ_FTP_BASE_DIR=/
AGSZ_FTP_TIMEOUT=120
AGSZ_LOCAL_BASE_DIR=/bigdata/agsz
AGSZ_SYNC_LOOKBACK_DAYS=2
AGSZ_RETENTION_DAYS=3
AGSZ_ISSUE_HOUR=08
EOF
chmod 600 /etc/agsz-sync.env

# 3) systemd service（oneshot，跑一次就退出）
cat > /etc/systemd/system/agsz-sync.service <<'EOF'
[Unit]
Description=Sync AGSZ grid forecast data from FTP to local disk
[Service]
Type=oneshot
EnvironmentFile=/etc/agsz-sync.env
ExecStart=/usr/bin/python3 /usr/local/bin/sync_agsz.py
EOF

# 4) systemd timer（每 30 分钟跑一次；文件传输便宜的 SIZE 探测，命中已同步就
#    立刻跳过，实际只有新文件出现那次才会真正下载）
cat > /etc/systemd/system/agsz-sync.timer <<'EOF'
[Unit]
Description=Run agsz-sync every 30 minutes
[Timer]
OnBootSec=2m
OnUnitActiveSec=1800s
AccuracySec=1min
Unit=agsz-sync.service
[Install]
WantedBy=timers.target
EOF

# 5) 启用并立即跑一次
systemctl daemon-reload
systemctl enable --now agsz-sync.timer
systemctl start agsz-sync.service   # 立刻手动跑一次，不用等 30 分钟
```

## 配置 agsz-forecast 工具服务读本地目录

同步跑起来、确认 `/bigdata/agsz/` 下已经有数据后，把 `sz_tools/agsz/deploy/.env`
改成：

```env
DATA_SOURCE=local
LOCAL_BASE_DIR=/bigdata/agsz
```

`docker-compose.yml` 需要把该目录只读挂进容器（`agsz/deploy/docker-compose.yml`
里已经写好、取消注释即可），然后 `docker compose --env-file .env up -d --build`
重启工具服务。

## 验证

```bash
# 看这次同步的日志
journalctl -u agsz-sync.service --no-pager | tail -40

# 确认磁盘上确实有数据
ls -la /bigdata/agsz/$(date +%Y)/$(date +%Y%m)/$(date +%Y%m%d)/

# 手动跑一次、看详细日志（-v 打 DEBUG）。注意 systemd 的 EnvironmentFile 不能直接
# source 给普通 shell 用，手动跑时改用脚本自带的 --env-file 参数：
python3 /usr/local/bin/sync_agsz.py --env-file /etc/agsz-sync.env -v

# 确认 timer 在正常调度
systemctl list-timers agsz-sync.timer
```

## 查看日志

```bash
journalctl -u agsz-sync.service --no-pager | tail -50
```

## 卸载

```bash
systemctl disable --now agsz-sync.timer
rm -f /etc/systemd/system/agsz-sync.service \
      /etc/systemd/system/agsz-sync.timer \
      /usr/local/bin/sync_agsz.py \
      /etc/agsz-sync.env
systemctl daemon-reload
```

## 说明与权衡

- **同步延迟**：AGSZ 每天 08:00（北京时）起报一次，样例数据实测上游约 08:30~10:30
  之间陆续生成完毕；`OnUnitActiveSec=1800s`（每 30 分钟探测一次）在保证及时性
  和不过度打扰 FTP 之间取了个平衡，可以按需调小/调大。
- **幂等 / 断点续传**：每个文件同步前先 `SIZE` 探测远端大小，本地文件已存在且
  大小一致就跳过；不会重复下载。下载失败会留 `.part` 临时文件并在下次重试，
  不会污染正式文件名。
- **`AGSZ_RETENTION_DAYS` 别设成 1**：如果只保留"最新一天"，一旦当天同步失败
  （FTP 挂了、网络抖动），旧的一天又被删掉了，工具服务会直接完全查不到数据。
  默认 3 天（约 3.6GB）在大多数服务器上都不是负担，建议保持默认或至少 ≥2。
- **`AGSZ_SYNC_LOOKBACK_DAYS` 与 `AGSZ_RETENTION_DAYS` 是两件事**：前者是"每次
  运行往前补几天"（应对本次运行时上游还没出全、下次运行再补上），后者是"本地
  最多留几天"。
- **失败判定**：脚本只有在"一个文件都没同步成功、也没有任何已存在的"时才返回
  非 0 退出码，避免偶发单个文件下载失败就让 systemd 判定整个 timer 失败刷一堆
  告警（下一轮 30 分钟后会自动重试那个文件）。
