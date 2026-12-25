#!/bin/bash
# =============================================================================
# docker-net-heal —— Docker 网络规则自愈脚本
#
# 背景：本机运维使用自定义 nftables 防火墙（/etc/nftables/*.nft）。运维重启/重载
#       防火墙时会执行 `nft flush ruleset`，把整张 nftables 表清空——连带 Docker
#       注入的规则（DOCKER / DOCKER-FORWARD 等链）一起被清掉，导致所有容器断网。
#
# 原理：Docker 29（iptables-nft 后端）在启动时会重建自己所需的全部规则。
#       本脚本检测 Docker 规则是否还在，若被清空则 `systemctl restart docker`
#       让其重建。所有容器的 restart 策略为 always/unless-stopped，会自动回来。
#
# 由 docker-net-heal.timer 每分钟触发一次。
# =============================================================================
set -u

log() { logger -t docker-net-heal "$*"; echo "$(date '+%F %T') $*"; }

# Docker 没运行就不用管（避免开机早期误触发）
if ! systemctl is-active --quiet docker; then
    exit 0
fi

# 判定“规则是否还在”：
# 检查 nftables 里是否存在 Docker 的转发链。Docker 29 用 iptables-nft，
# 规则最终落在 nftables 的 ip filter 表里，链名形如 DOCKER-FORWARD / DOCKER。
# 用 iptables 命令查询更稳（无论后端是 legacy 还是 nft 都适用）。
missing=0

if ! iptables -t filter -L DOCKER-FORWARD -n >/dev/null 2>&1; then
    missing=1
fi
if ! iptables -t nat -L DOCKER -n >/dev/null 2>&1; then
    missing=1
fi

if [ "$missing" -eq 1 ]; then
    log "检测到 Docker 网络规则缺失（疑似被防火墙 flush），执行 systemctl restart docker 重建。"
    systemctl restart docker
    rc=$?
    if [ "$rc" -eq 0 ]; then
        log "docker 已重启，网络规则重建完成。"
    else
        log "docker 重启失败（exit=$rc），请人工检查。"
    fi
else
    # 规则正常，静默退出（不刷日志）
    exit 0
fi
