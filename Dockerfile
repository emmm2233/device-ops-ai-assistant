# 单阶段镜像：标准库足够，没有 requirements.txt 可装。
# 注意：本机（Windows 开发环境）没有安装 docker，这个文件**没有实际 build 过**，
# 只按「python:3.13-slim + 纯标准库」的常识写；第一次在有 docker 的机器上跑时请先验证。
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PYTHONIOENCODING=utf-8

WORKDIR /app
COPY app/ ./app/
COPY sql/ ./sql/

# 数据是合成的，首次启动自动建库；真实环境应挂卷或连 MySQL
RUN python -m app.db init

EXPOSE 8765

# 模型 key 通过环境变量注入，不进镜像
#   docker run -e DEEPSEEK_API_KEY=sk-... -p 8765:8765 device-ops-ai-assistant
CMD ["python", "-m", "app.web", "--host", "0.0.0.0", "--port", "8765"]
