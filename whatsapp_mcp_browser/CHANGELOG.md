# Changelog

## 0.4.18

- Nuova opzione `auto_allow_recent_groups` (default 0 = spento): gli ultimi N gruppi
  con attività possono ricevere messaggi senza metterne l'id in `allowed_recipients`.
  Contano anche i sottogruppi delle comunità; restano esclusi i contenitori delle
  comunità, le bacheche e i gruppi dove scrivono solo gli admin. Bozza + conferma e
  limite di invii all'ora restano invariati.
- `allowed_recipients` ora è facoltativa anche nello schema dell'add-on: può mancare o
  restare vuota se bastano i contatti e i gruppi recenti.
- Il log all'avvio elenca anche i gruppi consentiti in automatico.

## 0.4.17

- Nuova opzione `browser_engine`: WhatsApp Web può girare in Chromium (predefinito),
  Firefox o WebKit, per confrontare la RAM sullo stesso Raspberry.
  - Firefox: un solo processo per le pagine, niente isolamento per sito, cache piccola,
    niente servizi di sfondo; con `light_browser` anche senza immagini.
  - WebKit (WPE): si presenta come Safari su macOS, perché WhatsApp Web non accetta
    WebKit su Linux. Su Linux l'audio è più limitato: i vocali vanno provati.
  - Ogni motore ha il suo profilo (`/data/browser-firefox`, `/data/browser-webkit`):
    cambiando motore va rifatto l'abbinamento; il profilo di Chromium resta dov'era.
  - Pulizia periodica della memoria e metriche JavaScript usano CDP, quindi solo Chromium.
  - Il rapporto sulla memoria riconosce i processi di Firefox e WebKit.
  - Se il motore scelto non è nell'immagine (installazione fallita sulla piattaforma)
    l'add-on lo scrive nel log e usa Chromium. L'immagine è più grande e la build
    più lunga, perché contiene tutti e tre i browser.

## 0.4.16

- Corretto: all'avvio l'elenco di gruppi, comunità e contatti consentiti non veniva più
  scritto nel log (il blocco era rimasto, per un'indentazione sbagliata, dopo il `return`
  della chiusura per inattività e non veniva mai eseguito).

## 0.4.15

- Play dei vocali: dopo lo scorrimento WhatsApp Web ridisegna la riga del messaggio e il
  segno lasciato per Playwright spariva, quindi il clic andava in timeout e si ripiegava
  sempre sul download. Ora si aspetta che la chat si fermi, si segna di nuovo il pulsante
  subito prima del clic e, se non basta, il clic lo fa la pagina stessa.

## 0.4.14

- Corretto: dopo il ricollegamento Grok fa anche l'accesso a Home Assistant (OAuth) e
  manda il token di HA in "Authorization: Bearer"; l'add-on guardava solo quello e
  ignorava il `?token=` dell'URL, quindi rifiutava tutto (nessuno strumento in Grok).
  Ora basta che uno dei due sia il token dell'add-on.
- Le richieste rifiutate (401) finiscono nel log con il motivo (token sbagliato o assente).

## 0.4.13

- La comunità resta solo una mappa: i sottogruppi si chiamano col loro nome
  (es. "Mercatino Gruppo tesla Puglia & Basilicata"); "(comunità …)" si aggiunge solo
  quando lo stesso nome compare in un'altra chat, per distinguerli.

## 0.4.12

- Comunità (es. Tesla Puglia & Basilicata): per l'assistente sono UNA chat. `list_chats`
  le mostra come una voce con i sottogruppi (principale, bacheca solo admin, altri); il
  nome della comunità, con qualunque maiuscolo, indica il gruppo principale (il
  sottogruppo scrivibile con lo stesso nome) per leggere e inviare, senza chiedere
  "quale dei due". La bacheca solo se si chiede "bacheca di …"; gli altri sottogruppi
  con il loro nome, mostrati come "Mercatino … (comunità …)".
- Mai più letto l'elenco dei partecipanti dei gruppi (non serve: i messaggi dicono
  già chi scrive); tolto il conteggio dal log e la misura prima/dopo della 0.4.11.
- Elenco nel log all'avvio organizzato per comunità: gruppo principale con l'id da
  mettere in allowed_recipients, poi bacheca e sottogruppi.

## 0.4.11

- Le letture normali dell'elenco chat (fatte a ogni lettura e invio, anche per i contatti
  consentiti) non toccano più i dati dei gruppi: prima, per contare i partecipanti, si
  accedeva all'elenco dei membri di ogni gruppo, che WhatsApp Web può dover caricare
  (migliaia di contatti con i gruppi grandi). I dati dei gruppi servono solo all'elenco
  nel log all'avvio.
- Nel log all'avvio: contatti in WhatsApp Web prima e dopo l'elenco dei gruppi, per
  misurare quanto pesa leggerli.

## 0.4.10

- Niente più doppi invii. Una conferma vale per un solo invio: se Grok
  richiama `confirm_send` su una bozza già usata, la risposta dice chiaramente
  "GIÀ INVIATA alle HH:MM" (prima diceva "inesistente o scaduta" e Grok ne
  preparava un'altra da solo). Viene bloccata anche una seconda conferma mentre
  il primo invio è ancora in corso.
- Doppioni bloccati: lo stesso testo alla stessa chat entro 15 minuti non viene
  né preparato né inviato. Per rimandarlo davvero serve `prepare_message` con
  `ripeti=true`, solo su richiesta esplicita dell'utente.
- Nuovo strumento `sent_status(draft_id)`: dice se una bozza è da inviare, in
  invio o già inviata, così Grok controlla invece di riprovare quando non riceve
  la risposta.
- Risposta più rapida all'invio: l'attesa della spunta di WhatsApp scende da 20
  a 5 secondi (prima un invio durava circa 25 secondi e Grok smetteva di
  aspettare). Se la spunta non è ancora arrivata la risposta dice che il
  messaggio è partito ed è in consegna.
- Nel log l'invio riporta anche il draft_id e le conferme rifiutate.

## 0.4.9

- Pulizia della memoria di Chromium: 2 minuti dopo il collegamento (finito il caricamento
  iniziale) e poi ogni 10 minuti, garbage collection di V8 e segnale di "memoria critica"
  che fa svuotare a Chromium le sue cache. Le prime tre pulizie scrivono nel log la memoria
  delle pagine prima e dopo.
- V8 con `--optimize-for-size` e generazione giovane più piccola (`--max-semi-space-size=2`).
- Finestra di Chromium 1024×720 invece di 1280×900: meno memoria per disegnare la pagina
  (anche gli screenshot dell'interfaccia web sono più piccoli).

## 0.4.8

- Nuova opzione `browser_idle_minutes` (0 = mai, come prima): dopo N minuti senza richieste
  chiude Chromium e il driver Playwright per liberare RAM (circa 600 MB sul Raspberry).
  L'account resta collegato (il profilo resta su disco); alla prima lettura o invio
  WhatsApp Web si riapre da solo e la richiesta attende che sia pronto (circa un minuto).
  Nessuna chiusura durante una lettura, un invio o il download di un vocale.
- `whatsapp_status` dice se WhatsApp Web è chiuso per inattività; l'interfaccia web lo
  mostra nel rapporto memoria e nella pagina dello schermo.

## 0.4.7

- Tolto `--in-process-gpu`: sul Raspberry il processo principale di Chromium cresceva
  (da ~50 a ~110 MB) piu' di quanto si risparmiava togliendo il processo GPU (~26 MB).

## 0.4.6

- Meno memoria con `light_browser`: pagina, frame di altri siti e service worker di
  WhatsApp Web nello stesso processo di Chromium (niente isolamento dei siti né renderer
  "di scorta"), GPU software dentro il processo principale (niente processo GPU separato).
- Le schede in più (ripristinate dal profilo o aperte da WhatsApp Web) vengono chiuse.
- Rapporto sulla memoria: nuova riga "Chromium, aperti" con schede, service worker e frame
  di altri siti, per capire cosa occupa i renderer.

## 0.4.5

- Rapporto sulla memoria: quanto occupa ogni parte dell'add-on (server Python, processo
  principale, pagine, GPU e servizi di Chromium, driver di Playwright, whisper; RAM e swap)
  e, per WhatsApp Web, memoria JavaScript, chat e messaggi caricati ed elementi della pagina.
  Nel log 10 minuti dopo l'avvio e poi ogni 30 minuti; nella pagina "Memoria usata
  dall'add-on" dell'interfaccia web (solo ingress).

## 0.4.4

- Vocali: l'assistente riceve l'istruzione di riferire il messaggio che il mittente voleva
  dire, correggendo le parole capite male dalla trascrizione automatica (senza inventare;
  testo esatto solo se richiesto).
- whisper riceve un contesto (`--prompt`): nuova opzione `voice_vocabulary` con le parole
  attese, piu' il nome del mittente e la fine del pezzo precedente, per riconoscere meglio
  nomi e termini e mantenere il filo tra i pezzi.

## 0.4.3

- Nuova pagina "Schermo di WhatsApp Web" nell'interfaccia web dell'add-on: screenshot di
  Chromium preso al momento, aggiornato ogni 5 secondi e scaricabile. Solo dall'ingress di
  Home Assistant (mostra le chat), mai dall'indirizzo pubblico.

## 0.4.2

- Vocali: rileggendo la chat la trascrizione va avanti di un pezzo (ripiego per gli assistenti
  che non vedono ancora lo strumento listen_voice).
- Play: se qualcosa copre il pulsante, clic forzato invece di fallire dopo 5 secondi.

## 0.4.1

- Vocali: se nella riga c'e' il pulsante di download (vocale non ancora scaricato), lo preme
  e poi preme play; il play si riconosce anche dall'icona.
- Se il pulsante non si trova, il log mostra la struttura della riga (solo tag, ruoli,
  etichette e icone, nessun testo) per adattare la ricerca.
- Ripiego di download come fa oggi whatsapp-web.js: la normale funzione "scarica" del
  messaggio e il file gia' decifrato dalla cache di WhatsApp Web (corregge "Unexpected
  mimetype application/octet-stream for media type ptt"); la decifratura diretta resta
  come ultima prova.

## 0.4.0

- Vocali "ascoltati" come una persona: l'add-on apre la chat, preme play e prende l'audio
  dal lettore di WhatsApp Web, senza chiamare le sue funzioni interne di download (che
  restano solo come ripiego). Il vocale risulta ascoltato e la chat letta.
- Trascrizione a pezzi di circa 10 secondi, tagliati nelle pause: l'assistente riceve
  subito il primo pezzo e legge il seguito con il nuovo strumento `listen_voice` mentre
  l'add-on continua a trascrivere.
- Chromium con autoplay consentito (serve al play dei vocali; l'audio resta muto).

## 0.3.9

- Vocali: corretto il download dell'audio da WhatsApp Web, che falliva con
  "Cannot read properties of undefined (reading 'addAnnotations')" (manca il parametro
  downloadQpl richiesto dalle versioni recenti; stessa correzione di whatsapp-web.js).

## 0.3.8

- Vocali: riconoscimento piu' robusto (anche dal tipo di file audio) e id del messaggio
  con ripiego (alcune versioni di WhatsApp Web non danno l'id completo): prima il vocale
  restava "[messaggio vocale]" e non veniva mai trascritto.
- Se la trascrizione e' spenta nelle opzioni, l'assistente lo legge accanto al vocale.
- Log: all'avvio dice se la trascrizione e' attiva e con quale modello; in modalita' debug
  dice quanti vocali trova in ogni lettura; segnala i vocali saltati perche' troppo lunghi.

## 0.3.7

- Trascrizione locale dei messaggi vocali con whisper.cpp (opzione `voice_transcription`,
  spenta di default): nessun servizio esterno. Il vocale viene scaricato da WhatsApp Web
  senza segnarlo come ascoltato, trascritto quando l'assistente lo legge e tenuto solo in memoria.
- Opzioni `whisper_model` (da `tiny` a `large-v3`, anche nelle versioni compresse q5/q8),
  `whisper_threads`, `voice_language`, `voice_max_seconds`.
- I vocali mostrano la durata, es. "[messaggio vocale 1:23]".
- L'installazione compila whisper.cpp (su Raspberry Pi 4 circa 10-15 minuti in piu').

## 0.3.6

- Corretto l'invio bloccato per 30 secondi da una finestra di WhatsApp Web (novita'/avvisi)
  che copriva la casella di testo: ora viene chiusa prima di scrivere, e il clic ha un
  timeout breve con ripiego sul focus.
- Controllo della chat aperta sempre sull'id della chat attiva, anche quando il gruppo
  viene aperto cercandolo per nome (prima si confrontava l'intestazione, che per i gruppi
  delle comunita' contiene i partecipanti o un nome quasi uguale, es. "Tesla Puglia & Basilicata").
- Apertura della chat piu' robusta: prova le diverse forme del comando interno e attende
  che la chat diventi davvero attiva.

## 0.3.5

- Nuova opzione `light_browser` (attiva di default): Chromium senza immagini, in modalita'
  a basse risorse, con servizi in background disattivati, per ridurre la RAM.

## 0.3.4

- Invio piu' veloce: le chat si aprono dentro WhatsApp Web senza ricaricare la pagina
  (prima ogni invio a una persona ricaricava tutto e richiedeva decine di secondi).
- L'invio attende la spunta di WhatsApp prima di dichiarare il messaggio inviato.
- Corretto il controllo "chat aperta diversa": ora confronta l'id della chat attiva
  invece del testo dell'intestazione (che per i gruppi puo' contenere i partecipanti).
- Log dei gruppi: partecipanti, data dell'ultimo messaggio, sottogruppi/solo admin,
  segnalazione dei nomi ripetuti e gruppi contenitore delle comunita' nascosti.

## 0.3.3

- Pulsante "Apri interfaccia web" (ingress): mostra il QR di abbinamento anche da fuori casa,
  tramite Nabu Casa, senza aprire porte ne' usare il token. Il server MCP resta protetto dal token.

## 0.3.2

- Pagina `/qr?token=…` con il QR di abbinamento ben leggibile (si ricarica da sola),
  utile quando il QR nel log di Home Assistant e' deformato. Per aprirla pubblica
  la porta 8099 nella scheda Rete dell'add-on e usa `http://homeassistant.local:8099/qr?token=…`.

## 0.3.1

- `auto_allow_recent` (default 10): le ultime N chat singole con persone
  in rubrica possono ricevere messaggi senza essere in `allowed_recipients`.
  Gli sconosciuti e i gruppi restano esclusi.
- Nel log all'avvio: elenco dei contatti automatici e dei gruppi (nome e id,
  fino a 40) da copiare in `allowed_recipients`.

## 0.3.0

- Lettura dal vivo da WhatsApp Web: nessun messaggio salvato.
- `unread_messages`: non letti senza segnarli come letti.
- `search_messages` su una chat, storico caricato a richiesta (fino a
  365 giorni), risultati a pagine e filtro `only_lists`.
- Invio anche ai gruppi.
- Opzioni `retention_days` e `max_messages_per_chat` rimosse (non servono).
- Dockerfile: installa `libatomic1`, necessaria a Playwright su ARM (Raspberry).

## 0.2.0

- Prima versione del motore browser: WhatsApp Web in Chromium headless
  guidato da Playwright, stesso server MCP e stesse regole di sicurezza
  dell'add-on normale.
