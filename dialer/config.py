"""
Configurazione del Press-1 Batch Dialer.

Modifica questi valori dopo il deploy sulla VPS nuova.
I segreti (TOKEN, password AMI) vanno tenuti solo qui sulla VPS, MAI committati con valori reali.
"""
import os

# --- Percorsi ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "dialer.db")
SPOOL_DIR = "/var/spool/asterisk/outgoing"        # dove Asterisk raccoglie i .call
SPOOL_TMP_DIR = "/var/spool/asterisk/tmp"          # scriviamo qui e poi mv atomico

# --- Telegram (impostali via variabili d'ambiente o modifica qui sulla VPS) ---
TOKEN = os.environ.get("DIALER_BOT_TOKEN", "METTI_IL_TUO_TOKEN")
# chat_id degli admin autorizzati (interi). Il primo /start di un admin lo registra.
ADMIN_CHAT_IDS = [int(x) for x in os.environ.get("DIALER_ADMINS", "").split(",") if x.strip()]

# --- Asterisk / trunk ---
# endpoint PJSIP di default usato per originare (deve esistere in pjsip.conf)
DEFAULT_PROVIDER = os.environ.get("DIALER_PROVIDER", "italys-endpoint")
DIALPLAN_CONTEXT = "outbound-press1"

# --- Audio (nomi file senza estensione, dentro la cartella sounds della modalità) ---
# Modalità audio = sottocartella in /var/lib/asterisk/sounds/<mode>/
DEFAULT_MODE = "press1"
AUDIO_PRESS1 = "press1"        # "premi 1 per ..."
AUDIO_GOODBYE = "vm-goodbye"

# --- Timing chiamata (ms dove indicato) ---
PRESS1_TIMEOUT = 25000         # quanto attende il tasto 1 dopo l'audio (ms)
CALL_WAITTIME = 45             # secondi che Asterisk aspetta la risposta (.call WaitTime)

# --- Dialer a lotti ---
DEFAULT_CONCURRENCY = 10       # chiamate simultanee di default
MAX_CONCURRENCY = 20           # tetto massimo consentito
DIALER_TICK = 2                # ogni quanti secondi il worker rivaluta la coda (s)
# se una chiamata resta in stato non-terminale oltre questo, la consideriamo persa
# e liberiamo lo slot (risolve il bug "bloccata in calling" per numeri mai risposti).
STUCK_TIMEOUT = CALL_WAITTIME + 30   # secondi
