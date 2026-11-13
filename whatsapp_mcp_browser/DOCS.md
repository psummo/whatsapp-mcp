# WhatsApp MCP (browser)

Server MCP che permette a un assistente (Grok, Claude, ...) di leggere i
tuoi messaggi WhatsApp e, con regole precise, di inviarne. Usa
**WhatsApp Web** in un Chromium senza finestra, guidato da Playwright.

- **Nessun messaggio salvato**: il server legge da WhatsApp Web solo
  quando l'assistente chiama uno strumento, e passa la risposta
  all'assistente. Su disco resta solo il profilo di Chromium.
- **Non letti** senza segnarli come letti.
- **Ricerca su una chat**, con lo storico caricato al momento (fino a
  365 giorni), a pagine, e con un filtro per le liste.
- **Peso**: circa 400-700 MB di RAM. Dipende da parti interne di
  WhatsApp Web che possono cambiare con un aggiornamento.

## Primo avvio

1. Nella scheda **Configurazione** imposta:
   - `mcp_token`: un segreto lungo e casuale (`openssl rand -hex 24`).
     Tienilo da parte: serve per collegare l'assistente.
   - `phone_number`: lascialo **vuoto** per usare il QR (consigliato).
     Il codice di abbinamento dall'interfaccia web è meno affidabile.
   - `auto_allow_recent`: le ultime N chat singole con persone in rubrica
     (default 10) possono ricevere messaggi. 0 = solo la lista.
   - `allowed_recipients`: numeri e **gruppi** a cui scrivere sempre. I
     gruppi non rientrano mai nel consenso automatico: nome e id di
     ciascuno sono nel log all'avvio.
2. Avvia l'add-on: la prima installazione costruisce l'immagine e scarica
   Chromium, può richiedere 20-30 minuti su un Raspberry Pi.
3. Apri il **Log**: compare un QR. Sul telefono: **WhatsApp → Dispositivi
   collegati → Collega un dispositivo** e inquadra l'**ultimo** QR del
   log (si rinnova ogni ~20 secondi). Il QR è salvato anche in
   `/data/qr.png`.
4. Quando il log dice **Connesso a WhatsApp Web**, è pronto. Ai riavvii
   successivi si ricollega da solo.

Se WhatsApp Web smette di proporre QR ("Ricarica il codice"), riavvia
l'add-on. Se dopo 30 secondi non compaiono né QR né chat, il log lo
segnala e salva una schermata in `/data/debug.png`.

## Esporlo con Cloudflare Tunnel

1. Installa l'add-on **Cloudflared**
   (repository `https://github.com/brenner-tobias/ha-addons`).
2. Aggiungi nelle sue opzioni:

   ```yaml
   additional_hosts:
     - hostname: wa.tuodominio.it
       service: http://NOME_HOST:8099
   ```

   `NOME_HOST` è nella pagina di questo add-on, alla voce *Hostname*
   (per un add-on installato da GitHub è del tipo
   `1a2b3c4d-whatsapp-mcp-browser`). Esponi solo questo servizio.
3. Verifica: `https://wa.tuodominio.it/health` risponde `ok`.

## Collegarlo all'assistente

- **Grok**: grok.com/connectors → *New Connector → Custom*, URL
  `https://wa.tuodominio.it/mcp?token=IL_TUO_TOKEN`.
- **Claude**: *Impostazioni → Connettori → Aggiungi connettore
  personalizzato*, stesso URL.

Strumenti: `unread_messages`, `list_chats`, `list_messages`,
`search_messages` (una chat alla volta; se non la dici, l'assistente la
chiede), `prepare_message` + `confirm_send`, `whatsapp_status`.

## Opzioni

| Opzione | Default | Descrizione |
|---|---|---|
| `mcp_token` | | Segreto obbligatorio, minimo 24 caratteri |
| `phone_number` | | Solo per tentare l'abbinamento con codice |
| `send_enabled` | `true` | `false` = solo lettura |
| `allowed_recipients` | `[]` | Numeri (`39333…`) o gruppi (`…@g.us`) |
| `auto_allow_recent` | `10` | Ultime N chat con persone in rubrica, consentite in automatico (0 = spento) |
| `light_browser` | `true` | Chromium alleggerito: niente immagini e modalità a basse risorse (meno RAM). Disattivalo se il QR non compare o WhatsApp Web si comporta male |
| `max_sends_per_hour` | `5` | Limite di invii |
| `log_level` | `INFO` | Dettaglio del log |

L'id dei gruppi (finisce con `@g.us`) compare nel log all'avvio, con il
nome; in alternativa chiedi all'assistente di usare `list_chats`.

## Sicurezza

- Il token dà accesso ai tuoi messaggi. Nell'URL finisce nei log del
  tunnel: cambialo se pensi sia uscito.
- I messaggi letti sono scritti da altri e possono contenere istruzioni
  per l'AI (prompt injection). Sono racchiusi tra marcatori di contenuto
  non fidato, ma la vera protezione sono i destinatari consentiti, la
  conferma prima di ogni invio e il limite orario.
- Il testo che l'assistente legge arriva ai server di chi lo gestisce
  (xAI per Grok, Anthropic per Claude).
- Per scollegare: WhatsApp → Dispositivi collegati → scollega il
  dispositivo. Per riabbinare da zero, disinstalla e reinstalla l'add-on
  (cancella `/data`).

## Se smette di leggere i messaggi

Il log mostra "WhatsApp Web non pronto" anche se il telefono risulta
collegato: probabilmente WhatsApp ha cambiato i moduli interni letti dal
motore (`WAWebCollections`) e serve un aggiornamento dell'add-on.
