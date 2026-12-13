#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${1:-.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Error: $ENV_FILE not found." >&2
  exit 1
fi

# Generate a new prefixed alphanumeric key (48 random chars)
NEW_KEY="sk-ollama-$(openssl rand -base64 36 | tr -dc 'A-Za-z0-9' | head -c 48)"

# Replace existing OLLAMA_API_KEY line or append if missing
if grep -q '^OLLAMA_API_KEY=' "$ENV_FILE"; then
  sed -i "s|^OLLAMA_API_KEY=.*|OLLAMA_API_KEY=${NEW_KEY}|" "$ENV_FILE"
else
  echo "OLLAMA_API_KEY=${NEW_KEY}" >> "$ENV_FILE"
fi

chmod 600 "$ENV_FILE"

echo "Updated OLLAMA_API_KEY in $ENV_FILE:"
echo "$NEW_KEY"

