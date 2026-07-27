#!/usr/bin/env python3
"""
Worker del Press-1 Batch Dialer.

Gira come processo a sé (systemd). Per ogni campagna in stato 'running':
  1. libera gli slot delle chiamate mai risposte (watchdog anti-blocco);
  2. calcola quanti slot liberi ci sono (concurrency - chiamate attive);
  3. pesca dalla coda i prossimi numeri 'pending' e origina la chiamata,
     mantenendo sempre N chiamate contemporanee;
  4. quando la coda è vuota e non ci sono più chiamate attive, chiude la campagna.

Il refill è automatico: appena una chiamata termina, lo slot si libera e al
tick successivo parte il numero successivo in coda.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    SPOOL_DIR, SPOOL_TMP_DIR, DIALPLAN_CONTEXT, CALL_WAITTIME,
    DIALER_TICK, STUCK_TIMEOUT,
)
from database import (
    init_db, get_running_campaigns, update_campaign,
    claim_next_pending, count_active, count_pending,
    update_call, cleanup_stuck,
)


def write_call_file(call_id, numero, provider):
    """Scrive un .call in tmp e lo sposta atomico nello spool di Asterisk."""
    os.makedirs(SPOOL_TMP_DIR, exist_ok=True)
    content = (
        f"Channel: PJSIP/{numero}@{provider}\n"
        f"MaxRetries: 0\n"
        f"RetryTime: 30\n"
        f"WaitTime: {CALL_WAITTIME}\n"
        f"Context: {DIALPLAN_CONTEXT}\n"
        f"Extension: s\n"
        f"Priority: 1\n"
        f"Setvar: CALL_ID={call_id}\n"
        f"Setvar: NUMERO_CHIAMATO={numero}\n"
    )
    tmp_path = os.path.join(SPOOL_TMP_DIR, f"call_{call_id}.call")
    final_path = os.path.join(SPOOL_DIR, f"call_{call_id}.call")
    with open(tmp_path, "w") as f:
        f.write(content)
    # Asterisk origina in base al mtime; l'utente asterisk deve poter leggere il file.
    os.chmod(tmp_path, 0o644)
    os.rename(tmp_path, final_path)


def tick_campaign(camp):
    cid = camp["id"]
    concurrency = camp["concurrency"]

    freed = cleanup_stuck(cid, STUCK_TIMEOUT)
    if freed:
        print(f"[{cid[:8]}] liberati {freed} slot (numeri mai risposti)")

    active = count_active(cid)
    pending = count_pending(cid)

    # Campagna finita: niente in coda e nessuna chiamata viva
    if pending == 0 and active == 0:
        update_campaign(cid, status="done", ended_at=int(time.time()))
        print(f"[{cid[:8]}] campagna completata")
        return

    free_slots = max(0, concurrency - active)
    for _ in range(free_slots):
        call = claim_next_pending(cid)
        if not call:
            break  # coda esaurita
        try:
            write_call_file(call["id"], call["numero"], camp["provider"])
            update_call(call["id"], stato="calling")
        except Exception as e:
            # Se non riusciamo a originare, rimettiamo il numero in coda
            update_call(call["id"], stato="pending")
            print(f"[{cid[:8]}] errore originazione {call['numero']}: {e}")
            break


def main():
    init_db()
    print("Dialer worker avviato")
    while True:
        try:
            for camp in get_running_campaigns():
                tick_campaign(camp)
        except Exception as e:
            print(f"Errore worker: {e}")
        time.sleep(DIALER_TICK)


if __name__ == "__main__":
    main()
