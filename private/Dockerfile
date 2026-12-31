FROM --platform=linux/amd64 python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# The chosen model roles: V Pro with medium reasoning. Positions on a screen still come from V Swift.
ENV TOMTIT_MODEL=v-pro TOMTIT_REASONING=medium
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /harness
COPY tomtit /harness/tomtit
