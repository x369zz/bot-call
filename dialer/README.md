# Press-1 Batch Dialer

Tool per campagne di chiamate **"premi 1"** con **N chiamate simultanee**
(configurabile, default 10, max 20) e **refill automatico**: appena una chiamata
si chiude, ne parte un'altra dalla coda finché la lista non è esaurita.

Ricostruito da zero prendendo spunto dal vecchio bot Asterisk, con due
miglioramenti chiave imparati sul campo:

- **SQLite in WAL mode + busy_timeout** → regge più chiamate concorrenti senza
  errori `database is locked`.
- **Watchdog anti-blocco** → i numeri mai risposti (che con i `.call` file non
  eseguono mai il dialplan) vengono chiusi a timeout e lo slot viene liberato,
  invece di restare per sempre in stato `calling`.

## Componenti

| File | Ruolo |
|------|-------|
| `config.py` | costanti e segreti (token, provider, timing, concorrenza) |
| `database.py` | schema SQLite (campagne + chiamate + settings), WAL |
| `dialer.py` | **worker**: mantiene N chiamate attive, rilancia dalla coda |
| `agi_call.py` | eseguito da Asterisk per ogni chiamata: answer + rileva "premi 1" |
| `bot.py` | bot Telegram: carica numeri, imposta concorrenza, avvia/ferma, stato live |
| `asterisk/extensions.conf` | dialplan del contesto `outbound-press1` |
| `asterisk/pjsip.sample.conf` | esempio di trunk PJSIP |
| `systemd/*.service` | avvio automatico di bot e worker |

## Come funziona il dialer a lotti

1. Nel bot: **Nuova campagna** → invii un file `.txt`/`.csv` con i numeri (uno
   per riga; il parser tiene solo le cifre, min 6, e deduplica).
2. Imposti la **concorrenza** (5/10/15/20 o un numero a mano, max 20).
3. **Avvia**: la campagna passa a `running`.
4. Il worker (`dialer.py`) ogni 2s, per ogni campagna running:
   - libera gli slot delle chiamate mai risposte (watchdog);
   - se `chiamate_attive < concorrenza`, pesca i prossimi numeri `pending` e
     origina la chiamata scrivendo un `.call` nello spool di Asterisk;
   - quando coda vuota **e** nessuna chiamata attiva → campagna `done`.
5. Nel bot, **Aggiorna** mostra lo stato: in coda / in corso / premuto 1 /
   nessun press-1 / nessuna risposta / falliti.

## Deploy sulla VPS nuova

```bash
# 1. codice
sudo mkdir -p /usr/local/bin/dialer
sudo cp -r dialer/* /usr/local/bin/dialer/
cd /usr/local/bin/dialer
sudo pip3 install -r requirements.txt

# 2. dialplan + trunk Asterisk
sudo cp asterisk/extensions.conf /etc/asterisk/extensions.conf
# modifica pjsip.conf col tuo provider (vedi asterisk/pjsip.sample.conf)
sudo asterisk -rx "dialplan reload"
sudo asterisk -rx "pjsip reload"

# 3. audio della modalità "press1"
#   metti i file in /var/lib/asterisk/sounds/press1/press1.<gsm|wav|ulaw>
#   (l'audio "premi 1 per ...")

# 4. segreti: modifica config.py OPPURE esporta le variabili nei .service
#   DIALER_BOT_TOKEN, DIALER_ADMINS (chat_id separati da virgola), DIALER_PROVIDER

# 5. inizializza il DB
python3 database.py

# 6. servizi
sudo cp systemd/dialer-bot.service /etc/systemd/system/
sudo cp systemd/dialer-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dialer-bot dialer-worker
```

## Note DTMF

Il "premi 1" viaggia via **RFC2833/RFC4733** (`dtmf_mode=rfc4733`). Se un provider
non inoltra i toni (verifica con `asterisk -rx "rtp set debug on"` → nessun
pacchetto `type 101` in arrivo alla pressione del tasto), il DTMF non arriverà:
è un limite lato provider, non della configurazione. Usa un trunk che supporti
RFC2833 in ingresso sulle chiamate outbound.

## Sicurezza

Non committare `config.py` con token reali. Tieni i segreti in variabili
d'ambiente (vedi i file `.service`) o in un `config.py` presente solo sulla VPS.
