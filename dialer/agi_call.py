#!/usr/bin/env python3
"""
Script AGI eseguito da Asterisk per ogni chiamata del dialer.

Flusso "solo press 1":
  - risponde alla chiamata;
  - riproduce l'audio "premi 1" attendendo il tasto;
  - se l'utente preme 1  -> stato 'completed'  (successo);
  - se non preme / preme altro -> 'no_press1' / 'invalid_key';
  - aggiorna sempre uno stato terminale così il dialer libera lo slot.
"""
import sys
import os
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from asterisk.agi import AGI
from config import PRESS1_TIMEOUT, AUDIO_PRESS1, AUDIO_GOODBYE, DEFAULT_MODE
from database import get_call, get_campaign, update_call


def main():
    agi = AGI()
    call_id = agi.env.get("agi_arg_1", "")
    agi.verbose(f"AGI press1 avviato per call_id: {call_id}")
    if not call_id:
        return

    call = get_call(call_id)
    if not call:
        agi.verbose(f"call {call_id} non trovata")
        return

    camp = get_campaign(call["campaign_id"]) or {}
    mode = camp.get("mode") or DEFAULT_MODE
    audio_press1 = f"{mode}/{AUDIO_PRESS1}"

    try:
        agi.answer()
    except Exception as e:
        agi.verbose(f"Errore answer: {e}")
        update_call(call_id, stato="failed", ended_at=int(time.time()))
        return

    inizio = time.time()
    update_call(call_id, stato="answered", started_at=int(inizio))

    # svuota eventuali digit residui
    try:
        while agi.wait_for_digit(100):
            pass
    except Exception:
        pass

    update_call(call_id, stato="waiting_press1")

    # riproduce l'audio interrompibile dal tasto 1
    try:
        digit = agi.stream_file(audio_press1, "1") or ""
    except Exception as e:
        agi.verbose(f"Errore stream press1: {e}")
        digit = ""

    # se non ha premuto durante l'audio, attende ancora
    if digit != "1":
        try:
            digit = agi.wait_for_digit(PRESS1_TIMEOUT) or ""
        except Exception:
            digit = ""

    durata = int(time.time() - inizio)
    if digit == "1":
        update_call(call_id, stato="completed", dtmf_inserito="1",
                    durata=durata, ended_at=int(time.time()))
    elif digit == "":
        update_call(call_id, stato="no_press1", durata=durata, ended_at=int(time.time()))
    else:
        update_call(call_id, stato="invalid_key", dtmf_inserito=digit,
                    durata=durata, ended_at=int(time.time()))

    try:
        agi.stream_file(AUDIO_GOODBYE)
        agi.hangup()
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        pass
    except Exception:
        try:
            with open("/tmp/agi_error.log", "a") as f:
                f.write(f"{time.ctime()}: {traceback.format_exc()}\n")
        except Exception:
            pass
        try:
            cid = sys.argv[1] if len(sys.argv) > 1 else ""
            if cid:
                update_call(cid, stato="error", ended_at=int(time.time()))
        except Exception:
            pass
