# WhatsApp MCP

Collega il tuo WhatsApp come dispositivo aggiuntivo e lo espone come
server MCP per un assistente AI (Grok, Claude, ...). Motore: neonize
(whatsmeow), leggero, circa 100-150 MB di RAM.

> **Attenzione:** è un uso non previsto da WhatsApp e il numero potrebbe
> essere bloccato. Usalo a basso volume e solo sul tuo account.

## Primo avvio

1. Nella scheda **Configurazione** imposta:
   - `phone_number`: il tuo numero con prefisso, solo cifre
     (es. `393331234567`);
   - `mcp_token`: un segreto lungo (`openssl rand -hex 24`);
   - `allowed_recipients`: numeri o gruppi a cui l'AI può scrivere.
     Vuota = sola lettura.
2. Avvia l'add-on e apri il **Log**: compare un codice di 8 caratteri.
3. Sul telefono: **WhatsApp → Dispositivi collegati → Collega un
   dispositivo → Collega con numero di telefono** e inserisci il codice.

Senza `phone_number` nel log compare un QR da inquadrare. Il codice
scade dopo qualche minuto: se non fai in tempo, riavvia l'add-on.

## Esporlo con Cloudflare Tunnel

1. Installa l'add-on **Cloudflared**
   (repository `https://github.com/brenner-tobias/ha-addons`).
2. Aggiungi nelle sue opzioni:

   ```yaml
   additional_hosts:
     - hostname: wa.tuodominio.it
       service: http://local-whatsapp-mcp:8099
   ```

   Esponi solo questo servizio, non Home Assistant.

   Se hai aggiunto il repository da GitHub e non come add-on locale, il
   nome host è `<prefisso>-whatsapp-mcp`: lo trovi nella pagina
   dell'add-on, alla voce *Hostname*.
3. Verifica: `https://wa.tuodominio.it/health` risponde `ok`.

## Collegarlo all'assistente

- **Grok**: grok.com/connectors → *New Connector → Custom*, URL
  `https://wa.tuodominio.it/mcp?token=IL_TUO_TOKEN`.
- **Claude**: *Impostazioni → Connettori → Aggiungi connettore
  personalizzato*, stesso URL.

## Opzioni

| Opzione | Default | Descrizione |
|---|---|---|
| `phone_number` | | Numero per l'abbinamento con codice |
| `mcp_token` | | Segreto obbligatorio, minimo 24 caratteri |
| `send_enabled` | `true` | `false` = solo lettura |
| `allowed_recipients` | `[]` | Facoltativo: numeri (`39333…`) o gruppi (`…@g.us`) sempre consentiti |
| `auto_allow_recent` | `10` | Ultime N chat con persone in rubrica, consentite in automatico (0 = spento) |
| `auto_allow_recent_groups` | `0` | Ultimi N gruppi, consentiti in automatico (0 = spento) |
| `max_sends_per_hour` | `5` | Limite di invii |
| `retention_days` | `7` | Cancella i messaggi più vecchi |
| `max_messages_per_chat` | `300` | Messaggi conservati per chat |
| `log_level` | `INFO` | Dettaglio del log |

Per l'id di un gruppo chiedi all'assistente di usare `list_chats`: il
campo `id` dei gruppi finisce con `@g.us`.

## Sicurezza

- Il token dà accesso ai tuoi messaggi. Nell'URL finisce nei log del
  tunnel: cambialo se pensi sia uscito.
- I messaggi letti sono scritti da altri e possono contenere istruzioni
  per l'AI (prompt injection). Sono racchiusi tra marcatori di contenuto
  non fidato, ma la vera protezione sono i destinatari consentiti, la
  conferma e il limite di invii.
- Per scollegare: WhatsApp → Dispositivi collegati → scollega il
  dispositivo. Per riabbinare, disinstalla e reinstalla l'add-on (cancella
  `/data`).

## Dati salvati

In `/data`: `session.db` (chiavi del dispositivo collegato) e
`messages.db` (solo testo; per foto, vocali e documenti un segnaposto).
I messaggi più vecchi di `retention_days` vengono cancellati ogni ora.
