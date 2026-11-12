# WhatsApp MCP (browser)

Stesso server MCP dell'add-on **WhatsApp MCP**, ma invece di una libreria
di protocollo usa **WhatsApp Web** in un Chromium senza finestra, guidato
da Playwright.

> **Quando sceglierlo:** se preferisci usare il client web ufficiale. È
> più pesante (circa 400-700 MB di RAM, più spazio su disco) e più
> fragile: legge dati interni di WhatsApp Web che possono cambiare con un
> aggiornamento. Su un Raspberry Pi 4 da 4 GB è consigliato l'add-on
> normale.

## Differenze rispetto all'add-on normale

- **Nessun messaggio salvato**: il server legge dal vivo da WhatsApp Web solo quando l'assistente lo chiede.
- **Invio anche ai gruppi**: il gruppo va messo tra i destinatari consentiti con il suo id (`...@g.us`, lo trovi con `list_chats`).
- **Dopo ogni invio** la pagina si ricarica e la lettura si ferma per
  qualche secondo.
- **Abbinamento**: con `phone_number` l'add-on prova a ottenere il codice
  a 8 caratteri dall'interfaccia di WhatsApp Web. Se non ci riesce,
  mostra un QR nel log e lo salva in `/data/qr.png` (aprilo da un altro
  dispositivo, per esempio da *File editor* sul computer).
- **Dati**: in `/data/browser` c'è il profilo di Chromium con la sessione
  di WhatsApp Web.

## Configurazione, tunnel e assistente

Identici all'add-on normale: vedi la sua documentazione. Nel tunnel usa
il nome host di questo add-on (es. `http://local-whatsapp-mcp-browser:8099`).

## Se smette di leggere i messaggi

Il log mostra "WhatsApp Web non pronto" anche se il telefono risulta
collegato. Probabilmente WhatsApp ha cambiato i moduli interni letti dal
motore (`WAWebCollections`): serve un aggiornamento dell'add-on. Nel
frattempo puoi passare all'add-on normale.
