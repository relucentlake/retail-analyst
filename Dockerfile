FROM python:3.14-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

ARG APP_USER=analyst
ARG APP_UID=10001
RUN test "$APP_UID" -gt 0 \
    && useradd --no-log-init --create-home --uid "$APP_UID" --gid users -- "$APP_USER" \
    && install -d -m 0700 -o "$APP_USER" -g users /var/lib/retail-analyst \
    && install -d -m 0755 /etc/retail-analyst

COPY retail/ ./retail/
USER ${APP_USER}
ENTRYPOINT ["python", "-m", "retail", "--state-dir", "/var/lib/retail-analyst"]
CMD ["--mode", "demo"]
