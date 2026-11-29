FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 NUMBA_NUM_THREADS=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE Dockerfile compose.yaml ./
COPY docs ./docs
COPY scripts/control_study.py ./scripts/control_study.py
COPY ltd ./ltd
RUN pip install --no-cache-dir '.[tls,sponsorship]' && mkdir /state && chown 10001:10001 /state
USER 10001:10001
CMD ["ltd", "serve", "--host", "0.0.0.0"]
