# docker-net-heal —— Docker 网络规则自愈

## 解决什么问题

本机运维使用自定义 nftables 防火墙（`/etc/nftables/*.nft`）。运维重启/重载防火墙时
会执行 `nft flush ruleset`，清空整张 nftables 表——连带 Docker 注入的规则
（`DOCKER` / `DOCKER-FORWARD` 等链）一起被清掉，导致所有容器断网，直到人工
`systemctl restart docker` 才恢复。

本方案让系统**每分钟自动检测** Docker 规则是否还在，一旦被清空就自动 `restart docker`
重建规则。容器 restart 策略为 `always`/`unless-stopped`，会自动回来。恢复延迟 ≤ 1 分钟。

## 一键安装（Rocky/RHEL 系，root 执行）

```bash
# 1) 自愈脚本
cat > /usr/local/bin/docker-net-heal.sh <<'EOF'
#!/bin/bash
set -u
log() { logger -t docker-net-heal "$*"; echo "$(date '+%F %T') $*"; }
if ! systemctl is-active --quiet docker; then exit 0; fi
missing=0
if ! iptables -t filter -L DOCKER-FORWARD -n >/dev/null 2>&1; then missing=1; fi
if ! iptables -t nat -L DOCKER -n >/dev/null 2>&1; then missing=1; fi
if [ "$missing" -eq 1 ]; then
    log "检测到 Docker 网络规则缺失（疑似被防火墙 flush），执行 systemctl restart docker 重建。"
    systemctl restart docker && log "docker 已重启，网络规则重建完成。" || log "docker 重启失败，请人工检查。"
fi
EOF

# 2) 加固脚本权限：仅 root 可读写执行
chown root:root /usr/local/bin/docker-net-heal.sh
chmod 700 /usr/local/bin/docker-net-heal.sh

# 3) systemd service
cat > /etc/systemd/system/docker-net-heal.service <<'EOF'
[Unit]
Description=Heal Docker network rules if flushed by host firewall
After=docker.service
Wants=docker.service
[Service]
Type=oneshot
ExecStart=/usr/local/bin/docker-net-heal.sh
EOF

# 4) systemd timer（每分钟检查）
cat > /etc/systemd/system/docker-net-heal.timer <<'EOF'
[Unit]
Description=Run docker-net-heal every minute
[Timer]
OnBootSec=30s
OnUnitActiveSec=60s
AccuracySec=5s
Unit=docker-net-heal.service
[Install]
WantedBy=timers.target
EOF

# 5) 收紧单元文件权限
chmod 644 /etc/systemd/system/docker-net-heal.service /etc/systemd/system/docker-net-heal.timer

# 6) 启用并启动
systemctl daemon-reload
systemctl enable --now docker-net-heal.timer

# 7) 确认
systemctl status docker-net-heal.timer --no-pager
```

## 验证（可选，会真的清一次规则再自愈）

```bash
# 模拟运维 flush（会清空规则，紧接着必须跑自愈恢复）
nft flush ruleset 2>/dev/null
/usr/local/bin/docker-net-heal.sh
docker ps
```

## 查看日志

```bash
journalctl -t docker-net-heal --no-pager | tail -20
```

## 卸载

```bash
systemctl disable --now docker-net-heal.timer
rm -f /etc/systemd/system/docker-net-heal.service \
      /etc/systemd/system/docker-net-heal.timer \
      /usr/local/bin/docker-net-heal.sh
systemctl daemon-reload
```

## 说明与权衡

- **恢复延迟 ≤ 1 分钟**（timer 间隔）。要更快可把 `OnUnitActiveSec` 改小。
- **副作用**：自愈时 `restart docker`，容器短暂重启（十几秒），但都会自动回来。
- **安全**：脚本只读查询规则，不新增放行规则/端口；已 `chmod 700` 防篡改。
- **治本（可选）**：让运维在防火墙脚本加载完自有规则后追加 `systemctl reload docker`，
  或不用 `flush ruleset`，即可从源头避免清掉 Docker 规则。
