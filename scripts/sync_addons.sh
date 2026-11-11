#!/usr/bin/env bash
# Copia il codice in comune nell'add-on browser.
# Home Assistant costruisce ogni add-on solo dalla sua cartella, quindi il
# pacchetto wamcp deve esserci due volte. Modifica solo whatsapp_mcp/ e
# poi esegui questo script (il test test_addons_in_sync lo controlla).
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf whatsapp_mcp_browser/wamcp
cp -r whatsapp_mcp/wamcp whatsapp_mcp_browser/wamcp
cp whatsapp_mcp/pyproject.toml whatsapp_mcp_browser/pyproject.toml
cp whatsapp_mcp/translations/en.yaml whatsapp_mcp_browser/translations/en.yaml
find whatsapp_mcp_browser -name __pycache__ -prune -exec rm -rf {} +
echo "Add-on browser sincronizzato."
