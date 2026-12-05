# WhatsApp MCP

Server MCP che permette a un assistente AI (Grok, Claude, ...) di leggere
i tuoi messaggi WhatsApp e, con regole precise, di inviarne.

Funziona come **add-on di Home Assistant**, con **Docker** o direttamente
con **Python**, e ha due motori a scelta:

| | `neonize` (consigliato) | `browser` |
|---|---|---|
| Come parla con WhatsApp | libreria whatsmeow (Go) tramite neonize | WhatsApp Web in Chromium, guidato da Playwright |
| RAM | ~100-150 MB | ~0,5-1 GB: ~500-700 MB dopo l'avvio, poi sale nelle ore fino a ~1 GB e ogni tanto riscende (misurato su Raspberry Pi 4 con `light_browser`) |
| Invio ai gruppi | sì | sì (apre la chat del gruppo) |
| Messaggi salvati | archivio SQLite con retention | **nessuno**: legge dal vivo da WhatsApp Web |
| Non letti | no (mostra i ricevuti nelle ultime 12 ore) | sì, senza segnarli come letti |
| Robustezza | buona, whatsmeow è molto mantenuto | fragile: dipende da parti interne di WhatsApp Web |
| Abbinamento | codice a 8 caratteri o QR | codice (tentativo) o QR |
| Messaggi vocali | indicati come vocale | trascrizione locale opzionale con whisper.cpp (~+400 MB solo durante la trascrizione, modello `base`) |

> **Avvertenza.** Entrambi i motori usano WhatsApp in modo non previsto
> dai termini d'uso. Il numero può essere bloccato. Il rischio è più
> basso con un uso personale e a basso volume, ma non è zero. Ognuno lo
> usa sul proprio account e a proprio rischio.

## Come funziona

```
browser:  WhatsApp Web (Chromium) ⇄ server MCP :8099/mcp ←── tunnel HTTPS ←── Grok / Claude
          letto solo quando l'assistente chiama uno strumento, nulla viene salvato

neonize:  WhatsApp ⇄ whatsmeow → SQLite (messages.db, retention) → server MCP :8099/mcp ← ...
```

Con il motore browser il server non scrive messaggi su disco: li legge
dalla pagina al momento della richiesta e li passa all'assistente. Resta
solo il profilo di Chromium (`data/browser`), che contiene la sessione e
la cache locale di WhatsApp Web come su qualunque computer collegato.
La ricerca lavora su una chat alla volta e carica lo storico a richiesta
(`days`, fino a 365) anche a server già avviato.

Regole applicate dal codice, non lasciate all'AI:

- **Token** obbligatorio su ogni richiesta (`Authorization: Bearer` o `?token=`).
- **Destinatari consentiti**: si può scrivere solo a numeri o gruppi in
  lista, più le ultime N chat con persone *in rubrica* (mai sconosciuti: un
  messaggio malevolo non può rendere consentito il proprio mittente).
- **Bozza e conferma**: `prepare_message` non invia; `confirm_send` invia
  una bozza una sola volta, entro 5 minuti. Lo stesso testo alla stessa chat
  entro 15 minuti viene bloccato come doppione (salvo `ripeti=true`, su
  richiesta esplicita), e `sent_status` dice se una bozza è già partita.
- **Limite di invii** all'ora.
- **Contenuto non fidato**: i messaggi letti sono racchiusi tra marcatori
  con un id casuale diverso a ogni risposta, e i caratteri `<<<`/`>>>`
  vengono tolti dal testo, così un messaggio non può chiudere il blocco.

Strumenti MCP: `list_chats`, `unread_messages`, `list_messages`,
`search_messages` (su una chat; se l'utente non dice quale, l'assistente
la chiede), `listen_voice` (seguito dei vocali trascritti, solo browser),
`prepare_message`, `confirm_send`, `sent_status`, `whatsapp_status`.

## Installazione

### Home Assistant

1. **Impostazioni → Componenti aggiuntivi → Store → ⋮ → Repository** e
   aggiungi l'URL di questo repository. Essendo privato, serve un token
   GitHub nell'URL: `https://<utente>:<token>@github.com/psummo/whatsapp-mcp`.
2. Installa **WhatsApp MCP (browser)** (oppure **WhatsApp MCP** per il
   motore neonize).
3. Segui la guida nella scheda *Documentazione* dell'add-on:
   [browser](whatsapp_mcp_browser/DOCS.md) o [neonize](whatsapp_mcp/DOCS.md).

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
| `ALLOWED_RECIPIENTS` / `allowed_recipients` | vuoto | Facoltativo. Numeri o gruppi (`…@g.us`) sempre consentiti; vuoto = solo i recenti automatici (se anche quelli sono a 0, nessun invio) |
| `SEND_ENABLED` / `send_enabled` | `true` | `false` = solo lettura |
| `AUTO_ALLOW_RECENT` / `auto_allow_recent` | `10` | Ultime N chat singole con persone in rubrica, consentite in automatico (0 = spento; per i gruppi vedi sotto) |
| `AUTO_ALLOW_RECENT_GROUPS` / `auto_allow_recent_groups` | `0` | Ultimi N gruppi in cui si può scrivere, consentiti in automatico (0 = spento). Contano i sottogruppi delle comunità; esclusi bacheche e gruppi dove scrivono solo gli admin |
| `BROWSER_ENGINE` / `browser_engine` | `chromium` | Solo motore browser: `chromium`, `firefox` o `webkit` (profilo separato per ciascuno: cambiandolo va rifatto l'abbinamento) |
| `LIGHT_BROWSER` / `light_browser` | `true` | Solo motore browser: Chromium senza immagini e in modalità basse risorse |
| `BROWSER_IDLE_MINUTES` / `browser_idle_minutes` | `0` | Solo browser: chiude Chromium dopo N minuti senza richieste (l'account resta collegato, si riapre alla richiesta successiva); 0 = mai |
| `VOICE_TRANSCRIPTION` / `voice_transcription` | `false` | Solo browser: trascrive i vocali in locale con whisper.cpp |
| `WHISPER_MODEL` / `whisper_model` | `base` | Modello di trascrizione, da `tiny` a `large-v3` (anche compressi q5/q8) |
| `WHISPER_THREADS` / `whisper_threads` | `4` | Core usati durante una trascrizione |
| `VOICE_LANGUAGE` / `voice_language` | `it` | Lingua dei vocali, oppure `auto` |
| `VOICE_MAX_SECONDS` / `voice_max_seconds` | `120` | I vocali più lunghi non vengono trascritti |
| `VOICE_VOCABULARY` / `voice_vocabulary` | `Grok, Claude, MCP, ...` | Parole e nomi che whisper deve aspettarsi |
| `MAX_SENDS_PER_HOUR` / `max_sends_per_hour` | `5` | Limite di invii |
| `RETENTION_DAYS` / `retention_days` | `7` | Solo neonize: cancella i messaggi più vecchi |
| `MAX_MESSAGES_PER_CHAT` / `max_messages_per_chat` | `300` | Solo neonize: messaggi conservati per chat |
| `WA_BACKEND` | `neonize` | `neonize` o `browser` (negli add-on è già impostato) |
| `DATA_DIR` | `./data` | Sessione (e archivio messaggi con neonize) |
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
  wamcp/                 config, store, server MCP, motori wa.py (neonize) e browser.py,
                         transcribe.py (vocali con whisper.cpp)
whatsapp_mcp_browser/    add-on browser: copia di wamcp + Dockerfile con Chromium e whisper.cpp
scripts/sync_addons.sh   copia wamcp nell'add-on browser (HA costruisce per cartella)
tests/                   test (pytest); test_browser_e2e usa Chromium con una finta WhatsApp Web
```

Modifica il codice solo in `whatsapp_mcp/wamcp`, poi esegui
`scripts/sync_addons.sh` e `pytest`.

## Accesso da internet via Nabu Casa (componente HA)

Se usi Nabu Casa, non serve un tunnel o un dominio: copia
`custom_components/whatsapp_mcp_proxy` in `/config/custom_components/` e aggiungi
a `configuration.yaml`:

```yaml
whatsapp_mcp_proxy:
  target: http://<hostname-addon>:8099
```

(`<hostname-addon>` e' l'hostname mostrato nella pagina Info dell'add-on, es.
`29c9c1e8-whatsapp-mcp-browser`.) Dopo il riavvio di Home Assistant il server
risponde a `https://<tuo-id>.ui.nabu.casa/api/whatsapp_mcp/mcp?token=<mcp_token>`.
L'autenticazione resta quella dell'add-on: senza il token giusto non passa nulla.
