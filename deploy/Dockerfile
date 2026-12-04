# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.13-slim
ARG NGINX_IMAGE=nginx:stable-alpine

FROM ${PYTHON_IMAGE} AS dependencies
WORKDIR /build
COPY requirements-web.txt ./
RUN python -m pip install --no-cache-dir --prefix=/install -r requirements-web.txt

FROM ${PYTHON_IMAGE} AS rag-dependencies
RUN python -m venv /opt/rag
ENV PATH=/opt/rag/bin:$PATH
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch==2.15.0+cpu'
COPY requirements.txt requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-web.txt && pip check

FROM ${PYTHON_IMAGE} AS ui-build
WORKDIR /build
COPY scripts/build_ui_site.py ./scripts/build_ui_site.py
COPY design/hs-rule-ui ./design/hs-rule-ui
RUN python scripts/build_ui_site.py && rm .build/hs-rule-ui/_headers .build/hs-rule-ui/_redirects

FROM ${PYTHON_IMAGE} AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
COPY --from=dependencies /install /usr/local
COPY server.py index.html login.html upload.html HSU_logo.png ./
COPY routers ./routers
COPY hsrule_web ./hsrule_web
COPY hsrule/__init__.py hsrule/migrations.py ./hsrule/
COPY hsrule_crawler/*.py ./hsrule_crawler/
COPY deploy/bootstrap.py ./deploy/bootstrap.py
RUN python -c 'import server; from hsrule_web.documents import MIGRATIONS_DIR; assert (MIGRATIONS_DIR / "0003_rag_evaluations.sql").is_file()'
RUN install -d -m 0700 -o 65532 -g 65532 /data/uploads /data/collection-jobs
USER 65532:65532
EXPOSE 8000
CMD ["uvicorn", "server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=172.30.82.10", "--no-access-log"]

FROM api AS collection-worker
USER root
COPY hsrule/official_chunking.py ./hsrule/
RUN python -m pip install --no-cache-dir 'filelock==4.3.0' \
    && install -d -m 0700 -o 65532 -g 65532 /data/collection-staging
RUN python -c 'from hsrule_crawler.parser import boundary_warnings; assert not boundary_warnings("제1조(목적)", [{"kind": "article", "start": 0, "end": 7}])'
USER 65532:65532
CMD ["python", "-m", "hsrule_crawler.collection_worker", "--jobs-dir", "/data/collection-jobs", "--staging-dir", "/data/collection-staging"]

FROM api AS api-rag
ARG EMBEDDING_MODEL_REVISION=e8f8c211226b894fcb81acc59f3b34ba3efd5f42
ENV PATH=/opt/rag/bin:$PATH HF_HOME=/opt/huggingface HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 \
    EMBEDDING_MODEL_REVISION=$EMBEDDING_MODEL_REVISION OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false
USER root
COPY --from=rag-dependencies /opt/rag /opt/rag
COPY hsrule/embeddings.py ./hsrule/
RUN install -d -m 0755 -o 65532 -g 65532 "$HF_HOME"
USER 65532:65532
RUN python -c 'from hsrule.embeddings import LocalEmbeddings; LocalEmbeddings().embed_query("규정 임베딩 준비")'
ENV HF_HUB_OFFLINE=1
COPY hsrule ./hsrule
COPY hsrule_crawler/migrations ./hsrule_crawler/migrations
COPY deploy/rag_setup.py ./deploy/rag_setup.py

FROM ${NGINX_IMAGE} AS web
COPY deploy/nginx.conf /etc/nginx/nginx.conf
RUN rm -rf /usr/share/nginx/html/* /etc/nginx/conf.d/*
COPY --from=ui-build /build/.build/hs-rule-ui/ /usr/share/nginx/html/
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["nginx"]
CMD ["-g", "daemon off;"]
