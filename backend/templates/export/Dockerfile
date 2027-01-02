FROM python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d

ENV PYTHONUNBUFFERED=1

RUN useradd --system --create-home --uid 10001 pipeline \
    && mkdir -p /pipeline/work \
    && chown pipeline /pipeline/work

WORKDIR /pipeline

COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY project ./project
COPY scripts ./scripts
COPY dashboard.json ./

USER pipeline

CMD ["python", "scripts/run_pipeline.py"]
