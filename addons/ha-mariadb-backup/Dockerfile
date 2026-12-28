FROM ghcr.io/home-assistant/base:3.24

RUN apk add --no-cache python3 mariadb-client tzdata

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /opt/ha-mariadb-backup
COPY app/ /opt/ha-mariadb-backup/app/
COPY run.sh /run.sh
RUN chmod 0755 /run.sh

CMD ["/run.sh"]
