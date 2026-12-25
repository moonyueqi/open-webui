#!/bin/sh
# =====================================================================
# 离线安装 Docker 29.7.2 + Compose 插件（openEuler 24.03 x86_64）
#
# 用法：把本脚本和下面两个文件放在同一目录，用 root 执行：
#     sh install-docker.sh
#   - docker-29.7.2.tgz
#   - docker-compose-linux-x86_64
#
# 可以重复执行；只装 Docker，不导入镜像、不启动业务容器。
# =====================================================================
set -eu

DOCKER_TGZ=docker-29.7.2.tgz
DOCKER_TGZ_SIZE=85700518
COMPOSE_BIN=docker-compose-linux-x86_64
COMPOSE_BIN_SIZE=34442228

fail() { echo "[失败] $*" >&2; exit 1; }
step() { echo; echo "==> $*"; }

cd "$(dirname "$0")"

# ---------------------------------------------------------------------
step "1/6 检查环境和文件"
# ---------------------------------------------------------------------
[ "$(id -u)" = "0" ] || fail "请用 root 执行"
[ "$(uname -m)" = "x86_64" ] || fail "本机架构是 $(uname -m)，安装包是 x86_64 的，不能用"
command -v systemctl >/dev/null 2>&1 || fail "找不到 systemctl"
command -v iptables >/dev/null 2>&1 || fail "找不到 iptables（Docker 启动需要它）。请先从 openEuler 24.03 的安装 ISO 里装上 iptables 和 iptables-libs"

[ -f "$DOCKER_TGZ" ] || fail "当前目录 $(pwd) 下没有 $DOCKER_TGZ"
[ -f "$COMPOSE_BIN" ] || fail "当前目录 $(pwd) 下没有 $COMPOSE_BIN"

size=$(wc -c < "$DOCKER_TGZ" | tr -d ' ')
[ "$size" = "$DOCKER_TGZ_SIZE" ] || fail "$DOCKER_TGZ 大小是 $size 字节，应为 $DOCKER_TGZ_SIZE，文件没传完整，请重新上传"

size=$(wc -c < "$COMPOSE_BIN" | tr -d ' ')
if [ "$size" != "$COMPOSE_BIN_SIZE" ]; then
    echo "[警告] $COMPOSE_BIN 大小是 $size 字节，预期 $COMPOSE_BIN_SIZE，可能没下载或没传完整；继续安装，最后一步会实际验证"
fi
echo "环境和文件检查通过"

# ---------------------------------------------------------------------
step "2/6 解压 $DOCKER_TGZ"
# ---------------------------------------------------------------------
if command -v tar >/dev/null 2>&1; then
    tar -xzf "$DOCKER_TGZ"
elif command -v python3 >/dev/null 2>&1; then
    echo "系统没有 tar，改用 python3 解压"
    python3 -m tarfile -e "$DOCKER_TGZ"
else
    fail "系统既没有 tar 也没有 python3，无法解压"
fi
[ -f docker/dockerd ] || fail "解压后没有找到 docker/dockerd"

# ---------------------------------------------------------------------
step "3/6 安装 Docker 程序到 /usr/bin"
# ---------------------------------------------------------------------
install -m 755 docker/* /usr/bin/

# ---------------------------------------------------------------------
step "4/6 安装 Compose 插件"
# ---------------------------------------------------------------------
mkdir -p /usr/local/lib/docker/cli-plugins
install -m 755 "$COMPOSE_BIN" /usr/local/lib/docker/cli-plugins/docker-compose

# ---------------------------------------------------------------------
step "5/6 注册并启动 docker 服务（开机自启）"
# ---------------------------------------------------------------------
cat > /etc/systemd/system/docker.service <<'EOF'
[Unit]
Description=Docker Application Container Engine
After=network-online.target firewalld.service
Wants=network-online.target

[Service]
Type=notify
ExecStart=/usr/bin/dockerd
ExecReload=/bin/kill -s HUP $MAINPID
LimitNOFILE=infinity
LimitNPROC=infinity
LimitCORE=infinity
TimeoutStartSec=0
Delegate=yes
KillMode=process
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
if ! systemctl enable --now docker; then
    echo
    echo "------ docker 服务最近的日志 ------"
    journalctl -u docker --no-pager -n 30 || true
    echo "------ SELinux 状态 ------"
    getenforce 2>/dev/null || true
    fail "docker 服务启动失败，请把上面的日志发给开发人员"
fi

# ---------------------------------------------------------------------
step "6/6 验证"
# ---------------------------------------------------------------------
[ "$(systemctl is-active docker)" = "active" ] || fail "docker 服务没有处于 active 状态"
echo "Docker 服务端版本: $(docker version --format '{{.Server.Version}}')"
if ! docker compose version; then
    fail "Compose 插件不可用，多半是 $COMPOSE_BIN 没下载或没传完整（应为 $COMPOSE_BIN_SIZE 字节），请重新下载上传后再执行本脚本"
fi

echo
echo "[完成] Docker 安装成功。接下来在放镜像的目录里执行："
echo "    docker load -i leadsee-webui.tar.gz"
echo "    docker compose up -d --no-build"
