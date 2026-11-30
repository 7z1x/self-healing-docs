FROM python:3.11-slim

# Isolate untrusted PR content from the working tree.
ENV PYTHONSAFEPATH=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY src/ ./src/
COPY pyproject.toml README.md ./
RUN pip install --no-deps -e .

ENTRYPOINT ["python", "-m", "docheal.action"]
