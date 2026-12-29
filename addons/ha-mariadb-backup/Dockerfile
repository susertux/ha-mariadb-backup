FROM ghcr.io/home-assistant/base:3.24

ARG APP_VERSION=0.1.3-rc.1
LABEL org.opencontainers.image.version="${APP_VERSION}"

RUN apk add --no-cache python3 mariadb-client tzdata

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /opt/ha-mariadb-backup
COPY app/ /opt/ha-mariadb-backup/app/
COPY run.sh /run.sh
RUN chmod 0755 /run.sh

CMD ["/run.sh"]
