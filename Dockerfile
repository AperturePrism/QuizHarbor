FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai \
    OCS_DATA_DIR=/data

WORKDIR /app

# 依赖单独一层，改动代码时不必重装
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir waitress==3.0.0

# config.example.json 作为首次启动的配置种子（config.json 含密钥不进仓库；
# entrypoint 会把种子复制到 /data，数据卷里没有时 config.py 也会兜底生成）
COPY main.py config.example.json ./
COPY api/ ./api/
COPY utils/ ./utils/
COPY webui/ ./webui/
COPY tests/ ./tests/
# test_api.py 被 tests/test_answer_validity.py 读取（校验测试不删真实数据），
# 不复制进去会导致该测试在容器内报 FileNotFoundError
COPY test_api.py ./
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# 题库数据与配置持久化到 /data（compose 里挂载）。
# 不在此处固定 config.json：由 entrypoint 在首次启动时写入数据卷，
# 之后 WebUI 的修改都落在数据卷，重建容器不丢配置。
RUN mkdir -p /data \
 && ln -sf /data/question_bank.db /app/question_bank.db \
 && chmod +x /usr/local/bin/docker-entrypoint.sh \
 && useradd -r -u 1000 -m -d /home/ocs ocs \
 && chown -R ocs:ocs /app

# 容器以 root 启动，entrypoint 修正 /data 属主后降权到 ocs 运行
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; \
        sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5000/api/query?title=__health__', timeout=4).status==200 else 1)"

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
# waitress 是生产级 WSGI 服务器，替代 Flask 开发服务器。
# --call 表示按工厂函数调用 main:create_app()，否则会被当成 WSGI app 传入 (environ, start_response)。
CMD ["waitress-serve", "--call", "--host=0.0.0.0", "--port=5000", "--threads=8", "main:create_app"]
