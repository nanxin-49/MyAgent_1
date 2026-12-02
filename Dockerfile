# CartCare 智能客服系统 — Docker 多阶段构建
# 目标：生产镜像尽量精简，开发镜像包含调试工具

# ── 阶段 1：基础环境 ──────────────────────────────────────────────────────────
FROM python:3.12-slim AS base

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

# ── 阶段 2：安装 Python 依赖 ──────────────────────────────────────────────────
FROM base AS dependencies

COPY requirements.txt .
RUN pip install --upgrade pip && \
    pip install -r requirements.txt

# ── 阶段 3：生产镜像 ──────────────────────────────────────────────────────────
FROM base AS production

# 非 root 用户运行。先创建用户，后续 COPY 直接带 owner，避免 chown -R 复制出额外大层。
RUN useradd -m -u 1000 cartcare

# 从依赖阶段复制已安装的包
COPY --from=dependencies /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=dependencies /usr/local/bin /usr/local/bin
# 复制应用代码
COPY --chown=cartcare:cartcare actions/ actions/
COPY --chown=cartcare:cartcare agents/ agents/
COPY --chown=cartcare:cartcare api/ api/
COPY --chown=cartcare:cartcare core/ core/
COPY --chown=cartcare:cartcare memory/ memory/
COPY --chown=cartcare:cartcare mcp/ mcp/
COPY --chown=cartcare:cartcare monitor/ monitor/
COPY --chown=cartcare:cartcare policies/ policies/
COPY --chown=cartcare:cartcare providers/ providers/
COPY --chown=cartcare:cartcare skills/ skills/
COPY --chown=cartcare:cartcare demo/ demo/
COPY --chown=cartcare:cartcare config/ config/

# 创建必要目录，只调整运行期需要写入的目录权限，避免递归 chown 整个应用。
RUN mkdir -p /app/data/chroma /app/logs /app/config && \
    chown cartcare:cartcare /app/data /app/data/chroma /app/logs /app/config
USER cartcare

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/ready', timeout=5).read()"

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ── 阶段 4：开发依赖层 ─────────────────────────────────────────────────────────
# 生产镜像只继承 dependencies；pytest 等测试工具只进入 development。
FROM dependencies AS development-dependencies

COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt

# ── 阶段 5：开发镜像 ──────────────────────────────────────────────────────────
FROM development-dependencies AS development

COPY . .

RUN mkdir -p /app/data/chroma /app/logs /app/config /app/tests && \
    chmod -R 777 /app/data /app/logs

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
