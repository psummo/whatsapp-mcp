# Changelog

## 0.2.0

- Riscritto interamente in Python con neonize (binding di whatsmeow):
  un solo processo per bridge e server MCP.
- Stessa immagine per add-on Home Assistant e Docker; installabile anche
  con `pip`.
- Configurazione da `/data/options.json` (Home Assistant) o da variabili
  d'ambiente.
- Nuovo strumento `recent_messages`; mappatura LID -> numero di telefono.

## 0.1.0

- Prima versione: bridge Go (whatsmeow) + server MCP Python.
