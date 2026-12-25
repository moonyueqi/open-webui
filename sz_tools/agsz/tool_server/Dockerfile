FROM python:3.11-slim

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    TZ=Asia/Shanghai \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /app

# 1) 换 Debian APT 源为国内清华镜像，再装 netCDF/HDF5 头文件
RUN set -eux; \
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources; \
    fi; \
    if [ -f /etc/apt/sources.list ]; then \
        sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list; \
    fi; \
    apt-get update \
 && apt-get install -y --no-install-recommends \
        libnetcdf-dev \
        libhdf5-dev \
        gcc \
        tzdata \
 && rm -rf /var/lib/apt/lists/*

# 2) pip 走清华源装 Python 依赖
#    构建上下文为 agsz/，所以这里写 tool_server/...
COPY tool_server/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir \
        -i https://pypi.tuna.tsinghua.edu.cn/simple \
        --trusted-host pypi.tuna.tsinghua.edu.cn \
        -r requirements.txt

# 3) 服务自身代码
COPY tool_server/app /app/agsz_tool_server/app

# 4) 顶层 __init__.py，保证 agsz_tool_server 作为 package 可被 import
RUN python -c "open('/app/agsz_tool_server/__init__.py','a').close()"

EXPOSE 8767

CMD ["uvicorn", "agsz_tool_server.app.main:app", "--host", "0.0.0.0", "--port", "8767"]
