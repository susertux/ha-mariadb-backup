#!/command/with-contenv bashio
set -e

cd /opt/ha-mariadb-backup
exec python3 -m app
