#!/usr/bin/env bash
set -euo pipefail

# Ensure the script runs from its own directory (where docker-compose.yml lives)
cd "$(dirname "${BASH_SOURCE[0]}")"

usage() {
  echo "Usage: $0 {start|stop|restart|status|logs|rebuild}"
  exit 1
}

if [[ $# -lt 1 ]]; then
  usage
fi

case "$1" in
  start)
    echo "Starting containers..."
    sudo docker compose up -d
    sudo docker compose ps
    ;;
  stop)
    echo "Stopping containers..."
    sudo docker compose down
    ;;
  restart)
    echo "Restarting containers..."
    sudo docker compose down
    sudo docker compose up -d
    sudo docker compose ps
    ;;
  rebuild)
    echo "Rebuilding images and starting containers..."
    sudo docker compose up -d --build
    sudo docker compose ps
    ;;
  status)
    sudo docker compose ps
    ;;
  logs)
    sudo docker compose logs -f --tail=50
    ;;
  *)
    usage
    ;;
esac
