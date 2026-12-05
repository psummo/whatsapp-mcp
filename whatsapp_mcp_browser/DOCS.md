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
   - `auto_allow_recent_groups`: gli ultimi N gruppi con attività
     (default 0 = spento) possono ricevere messaggi senza copiarne l'id.
     Contano anche i sottogruppi delle comunità (nominando la comunità si
     scrive nel sottogruppo principale); esclusi bacheche e gruppi dove
     scrivono solo gli admin. Chi ti aggiunge a un gruppo nuovo lo fa
     entrare tra i recenti: tieni N basso.
   - `allowed_recipients` (facoltativo): numeri e gruppi a cui scrivere
     **sempre**, anche se non recenti. Può restare vuoto. Nome e id di
     ogni gruppo sono nel log all'avvio.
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

**Vedere cosa mostra Chromium:** apri l'interfaccia web dell'add-on (pulsante
**Apri interfaccia web** o voce nella barra laterale) e segui il link
**Schermo di WhatsApp Web**: uno screenshot preso al momento, aggiornato ogni
5 secondi e scaricabile. La pagina mostra le tue chat, per questo è
raggiungibile solo dall'interfaccia di Home Assistant (con il tuo login),
mai dall'indirizzo pubblico con il token.

**Memoria:** dalla stessa interfaccia web, il link **Memoria usata
dall'add-on** mostra quanto occupa ogni parte (server Python, processi di
Chromium, driver di Playwright, whisper) e quanta memoria JavaScript e quanti
messaggi tiene WhatsApp Web. Lo stesso rapporto finisce nel log 10 minuti
dopo l'avvio e poi ogni 30 minuti.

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
chiede), `listen_voice` (seguito dei vocali trascritti), `prepare_message` +
`confirm_send` (+ `sent_status`), `whatsapp_status`.

## Opzioni

| Opzione | Default | Descrizione |
|---|---|---|
| `mcp_token` | | Segreto obbligatorio, minimo 24 caratteri |
| `phone_number` | | Solo per tentare l'abbinamento con codice |
| `send_enabled` | `true` | `false` = solo lettura |
| `allowed_recipients` | `[]` | Facoltativo: numeri (`39333…`) o gruppi (`…@g.us`) sempre consentiti |
| `auto_allow_recent` | `10` | Ultime N chat con persone in rubrica, consentite in automatico (0 = spento) |
| `auto_allow_recent_groups` | `0` | Ultimi N gruppi in cui si può scrivere, consentiti in automatico (0 = spento) |
| `browser_engine` | `chromium` | Browser che fa girare WhatsApp Web: `chromium`, `firefox` o `webkit`, per confrontarne la RAM (il rapporto di memoria nel log e nella pagina dell'add-on vale per tutti). Ogni motore ha il suo profilo: cambiandolo va rifatto l'abbinamento. Pulizia periodica della memoria e metriche JavaScript solo con Chromium. Se il motore scelto non è installato nell'immagine si usa Chromium (lo dice il log) |
| `light_browser` | `true` | Chromium alleggerito: niente immagini e modalità a basse risorse (meno RAM). Disattivalo se il QR non compare o WhatsApp Web si comporta male |
| `browser_idle_minutes` | `0` | Chiude Chromium dopo N minuti senza richieste per liberare RAM (circa 600 MB). L'account resta collegato; alla richiesta successiva WhatsApp Web si riapre da solo (circa un minuto di attesa). `0` = sempre aperto |
| `max_sends_per_hour` | `5` | Limite di invii |
| `voice_transcription` | `false` | Trascrive i messaggi vocali in locale con whisper.cpp (vedi sotto) |
| `whisper_model` | `base` | Modello di trascrizione: più grande = più preciso ma più lento e più RAM |
| `whisper_threads` | `4` | Core della CPU usati durante una trascrizione |
| `voice_language` | `it` | Lingua dei vocali (codice di whisper, es. `en`), oppure `auto` |
| `voice_max_seconds` | `120` | I vocali più lunghi non vengono trascritti |
| `voice_vocabulary` | `Grok, Claude, MCP, ...` | Parole e nomi che whisper deve aspettarsi (il mittente viene aggiunto da solo) |
| `log_level` | `INFO` | Dettaglio del log |

L'id dei gruppi (finisce con `@g.us`) compare nel log all'avvio, con il
nome; in alternativa chiedi all'assistente di usare `list_chats`.

## Messaggi vocali

Con `voice_transcription: true` i vocali vengono trascritti sul dispositivo
che fa girare l'add-on, con [whisper.cpp](https://github.com/ggml-org/whisper.cpp):
nessun servizio esterno, nessun abbonamento.

- Un vocale viene trascritto solo quando l'assistente lo legge. L'add-on apre la
  chat in WhatsApp Web e preme play, come faresti tu: **il vocale risulta
  ascoltato** (microfono blu) e la chat letta. Se il play non riesce, ripiega sul
  download diretto (che non lascia tracce).
- La trascrizione procede a pezzi di circa 10 secondi, tagliati nelle pause: il
  primo pezzo arriva subito all'assistente, che lo riferisce e chiede il seguito
  (strumento `listen_voice`) mentre l'add-on trascrive i pezzi successivi.
- La trascrizione automatica sbaglia qualche parola: l'assistente riceve
  l'indicazione di riferire il messaggio che il mittente voleva dire,
  correggendo le parole capite male in base al contesto (senza inventare); se
  gli chiedi il testo esatto, te lo dà così com'è. Per sbagliare meno già in
  partenza, whisper riceve come contesto `voice_vocabulary`, il nome del
  mittente e la fine del pezzo precedente.
- La trascrizione resta solo in memoria (si perde al riavvio dell'add-on);
  l'audio passa da file temporanei cancellati subito.
- Al primo uso il modello scelto viene scaricato da Hugging Face in
  `/data/whisper/` (cambiando modello, il vecchio viene cancellato).
- La prima installazione compila whisper.cpp: su Raspberry Pi 4 l'aggiornamento
  dura 10-15 minuti in più.

Modelli (solo multilingua; i suffissi `-q5_*`/`-q8_0` sono versioni compresse,
più leggere e veloci, con poca perdita di precisione):

| Modello | File | RAM durante la trascrizione | Indicazione |
|---|---|---|---|
| `tiny` | 75 MB | ~250 MB | Velocissimo, italiano impreciso |
| `base` | 142 MB | ~400 MB | Raspberry Pi 4: buon compromesso |
| `small` / `small-q5_1` | 466 / 181 MB | ~850 / ~500 MB | Più preciso; sul Pi 4 lento |
| `medium` / `medium-q5_0` | 1,5 GB / 514 MB | ~2,1 / ~1 GB | Mini PC o NUC |
| `large-v3-turbo` / `-q5_0` / `-q8_0` | 1,6 GB / 547 / 834 MB | ~2 / ~1 GB | Il più accurato per i computer potenti |
| `large-v3` / `large-v3-q5_0` | 2,9 GB / 1 GB | ~4 / ~1,5 GB | Massima qualità, molto lento senza GPU |

Le RAM indicate sono approssimative. Il log riporta per ogni vocale il modello
usato e i secondi impiegati: utile per confrontare i modelli.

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
