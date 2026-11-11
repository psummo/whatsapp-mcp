# WhatsApp MCP

Server MCP che permette a un assistente AI (Grok, Claude, ...) di leggere
i tuoi messaggi WhatsApp e, con regole precise, di inviarne.

Funziona come **add-on di Home Assistant**, con **Docker** o direttamente
con **Python**, e ha due motori a scelta:

| | `neonize` (consigliato) | `browser` |
|---|---|---|
| Come parla con WhatsApp | libreria whatsmeow (Go) tramite neonize | WhatsApp Web in Chromium, guidato da Playwright |
| RAM | ~100-150 MB | ~400-700 MB |
| Invio ai gruppi | sì | no, solo ai numeri |
| Robustezza | buona, whatsmeow è molto mantenuto | fragile: dipende da parti interne di WhatsApp Web |
| Abbinamento | codice a 8 caratteri o QR | codice (tentativo) o QR |

> **Avvertenza.** Entrambi i motori usano WhatsApp in modo non previsto
> dai termini d'uso. Il numero può essere bloccato. Il rischio è più
> basso con un uso personale e a basso volume, ma non è zero. Ognuno lo
> usa sul proprio account e a proprio rischio.

## Come funziona

```
WhatsApp ⇄ motore (neonize | browser) → SQLite (messages.db, retention)
                     ↑ invio                    ↓ lettura
                     └──── server MCP :8099/mcp ←── tunnel HTTPS ←── Grok / Claude
```

Regole applicate dal codice, non lasciate all'AI:

- **Token** obbligatorio su ogni richiesta (`Authorization: Bearer` o `?token=`).
- **Destinatari consentiti**: si può scrivere solo a numeri o gruppi in lista.
- **Bozza e conferma**: `prepare_message` non invia; `confirm_send` invia
  una bozza una sola volta, entro 5 minuti.
- **Limite di invii** all'ora.
- **Contenuto non fidato**: i messaggi letti sono racchiusi tra marcatori
  con un id casuale diverso a ogni risposta, e i caratteri `<<<`/`>>>`
  vengono tolti dal testo, così un messaggio non può chiudere il blocco.

Strumenti MCP: `list_chats`, `list_messages`, `recent_messages`,
`search_messages`, `prepare_message`, `confirm_send`, `whatsapp_status`.

## Installazione

### Home Assistant

1. **Impostazioni → Componenti aggiuntivi → Store → ⋮ → Repository** e
   aggiungi l'URL di questo repository. Essendo privato, serve un token
   GitHub nell'URL: `https://<utente>:<token>@github.com/psummo/whatsapp-mcp`.
2. Installa **WhatsApp MCP** (oppure **WhatsApp MCP (browser)**).
3. Segui la guida nella scheda *Documentazione* dell'add-on
   ([whatsapp_mcp/DOCS.md](whatsapp_mcp/DOCS.md)).

### Docker

```bash
cp .env.example .env              # compila MCP_TOKEN, PHONE_NUMBER, ALLOWED_RECIPIENTS
docker compose up -d whatsapp-mcp             # motore neonize
# oppure: docker compose --profile browser up -d whatsapp-mcp-browser
docker compose logs -f                        # codice di abbinamento
```

Con `--profile tunnel` parte anche Cloudflare Tunnel (serve `TUNNEL_TOKEN`).

### Python

```bash
cd whatsapp_mcp
pip install ".[neonize]"           # oppure ".[browser]" e poi: playwright install chromium
export MCP_TOKEN=$(openssl rand -hex 24) PHONE_NUMBER=393331234567 \
       ALLOWED_RECIPIENTS=393339876543 DATA_DIR=./data
whatsapp-mcp                       # oppure WA_BACKEND=browser whatsapp-mcp
```

## Configurazione

| Variabile / opzione HA | Default | Descrizione |
|---|---|---|
| `MCP_TOKEN` / `mcp_token` | | Segreto obbligatorio, minimo 24 caratteri |
| `PHONE_NUMBER` / `phone_number` | | Il tuo numero, solo cifre, per l'abbinamento con codice |
| `ALLOWED_RECIPIENTS` / `allowed_recipients` | vuoto | Numeri o gruppi (`…@g.us`); vuoto = nessun invio |
| `SEND_ENABLED` / `send_enabled` | `true` | `false` = solo lettura |
| `MAX_SENDS_PER_HOUR` / `max_sends_per_hour` | `5` | Limite di invii |
| `RETENTION_DAYS` / `retention_days` | `7` | Cancella i messaggi più vecchi |
| `MAX_MESSAGES_PER_CHAT` / `max_messages_per_chat` | `300` | Messaggi conservati per chat |
| `WA_BACKEND` | `neonize` | `neonize` o `browser` (negli add-on è già impostato) |
| `DATA_DIR` | `./data` | Sessione e archivio messaggi |
| `PORT` | `8099` | Porta del server MCP |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

## Collegarlo a un assistente

Il server va raggiunto via HTTPS, senza aprire porte sul router: usa
Cloudflare Tunnel (o simili) verso la porta 8099.

- **Grok**: grok.com/connectors → *New Connector → Custom*, URL
  `https://wa.tuodominio.it/mcp?token=IL_TUO_TOKEN`. Il connettore
  dovrebbe comparire anche nel Grok della Tesla con lo stesso account.
- **Claude**: *Impostazioni → Connettori → Aggiungi connettore
  personalizzato*, stesso URL.

## Sviluppo

```
whatsapp_mcp/            add-on neonize + pacchetto Python (codice principale)
  wamcp/                 config, store, server MCP, motori wa.py (neonize) e browser.py
whatsapp_mcp_browser/    add-on browser: copia di wamcp + Dockerfile con Chromium
scripts/sync_addons.sh   copia wamcp nell'add-on browser (HA costruisce per cartella)
tests/                   test (pytest); test_browser_e2e usa Chromium con una finta WhatsApp Web
```

Modifica il codice solo in `whatsapp_mcp/wamcp`, poi esegui
`scripts/sync_addons.sh` e `pytest`.
