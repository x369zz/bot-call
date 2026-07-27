#!/usr/bin/env python3
"""
Bot Telegram del Press-1 Batch Dialer.

Funzioni:
  - carica un file .txt/.csv con i numeri (uno per riga);
  - crea una campagna, imposta la concorrenza (max 20);
  - avvia/ferma la campagna;
  - mostra lo stato live (chiamate fatte, in corso, press-1, ecc.).

Il dialer vero e proprio gira in dialer.py (processo separato). Questo bot si
limita a preparare le campagne e a leggerne lo stato dal DB.
"""
import os
import sys
import time
import re

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    TOKEN, ADMIN_CHAT_IDS, DEFAULT_PROVIDER, DEFAULT_MODE,
    DEFAULT_CONCURRENCY, MAX_CONCURRENCY,
)
from database import (
    init_db, create_campaign, get_campaign, update_campaign,
    enqueue_numbers, get_user_campaigns, campaign_stats,
    count_pending, count_active, get_setting, set_setting,
)

API = f"https://api.telegram.org/bot{TOKEN}"

# stato conversazionale per chat: {"draft": campaign_id, "step": "..."}
SESSION = {}


# ---------------- Telegram helpers ----------------

def api(method, **params):
    try:
        r = requests.post(f"{API}/{method}", json=params, timeout=30)
        return r.json()
    except Exception as e:
        print(f"api {method} errore: {e}")
        return {}


def send(chat_id, text, keyboard=None):
    params = {"chat_id": chat_id, "text": text}
    if keyboard:
        params["reply_markup"] = {"inline_keyboard": keyboard}
    return api("sendMessage", **params)


def edit(chat_id, message_id, text, keyboard=None):
    params = {"chat_id": chat_id, "text": text}
    if keyboard:
        params["reply_markup"] = {"inline_keyboard": keyboard}
    return api("editMessageText", message_id=message_id, **params)


def answer_cb(cb_id, text=None):
    api("answerCallbackQuery", callback_query_id=cb_id, text=text or "")


def is_admin(chat_id):
    # se ADMIN_CHAT_IDS è vuota, il primo utente diventa admin di fatto (utile in setup)
    return (not ADMIN_CHAT_IDS) or (int(chat_id) in ADMIN_CHAT_IDS)


# ---------------- parsing numeri ----------------

def parse_numeri(testo):
    numeri = []
    visti = set()
    for riga in testo.splitlines():
        soltanto_cifre = re.sub(r"\D", "", riga)
        if len(soltanto_cifre) >= 6 and soltanto_cifre not in visti:
            visti.add(soltanto_cifre)
            numeri.append(soltanto_cifre)
    return numeri


# ---------------- menu ----------------

def main_menu():
    return [
        [{"text": "📞 Nuova campagna", "callback_data": "new"}],
        [{"text": "📊 Le mie campagne", "callback_data": "list"}],
    ]


def campaign_view(cid):
    camp = get_campaign(cid)
    if not camp:
        return "Campagna non trovata.", None
    st = campaign_stats(cid)
    pending = st.get("pending", 0)
    attive = count_active(cid)
    completate = st.get("completed", 0)
    no_press = st.get("no_press1", 0)
    no_answer = st.get("no_answer", 0)
    falliti = st.get("failed", 0) + st.get("error", 0)
    invalid = st.get("invalid_key", 0)

    testo = (
        f"📋 Campagna: {camp['name']}\n"
        f"Stato: {camp['status'].upper()}\n"
        f"Provider: {camp['provider']}\n"
        f"Chiamate simultanee: {camp['concurrency']}\n"
        f"—\n"
        f"Totale numeri: {camp['total']}\n"
        f"⏳ In coda: {pending}\n"
        f"📡 In corso: {attive}\n"
        f"✅ Premuto 1: {completate}\n"
        f"🔇 Nessun press-1: {no_press}\n"
        f"📵 Nessuna risposta: {no_answer}\n"
        f"⛔ Tasto errato: {invalid}\n"
        f"❌ Falliti: {falliti}\n"
    )

    kb = []
    if camp["status"] == "draft":
        kb.append([{"text": f"🔢 Concorrenza: {camp['concurrency']}", "callback_data": f"conc:{cid}"}])
        kb.append([{"text": "▶️ Avvia campagna", "callback_data": f"start:{cid}"}])
        kb.append([{"text": "🗑 Annulla", "callback_data": f"cancel:{cid}"}])
    elif camp["status"] == "running":
        kb.append([{"text": "🔄 Aggiorna", "callback_data": f"view:{cid}"}])
        kb.append([{"text": "⏹ Ferma campagna", "callback_data": f"stop:{cid}"}])
    else:
        kb.append([{"text": "🔄 Aggiorna", "callback_data": f"view:{cid}"}])
    kb.append([{"text": "⬅️ Menu", "callback_data": "menu"}])
    return testo, kb


# ---------------- handlers ----------------

def handle_message(msg):
    chat_id = msg["chat"]["id"]
    if not is_admin(chat_id):
        send(chat_id, "⛔ Non autorizzato.")
        return

    # file caricato?
    if "document" in msg:
        handle_document(chat_id, msg["document"])
        return

    text = (msg.get("text") or "").strip()
    sess = SESSION.get(chat_id, {})

    # in attesa di un numero di concorrenza digitato?
    if sess.get("step") == "concurrency" and text.isdigit():
        n = max(1, min(MAX_CONCURRENCY, int(text)))
        cid = sess["draft"]
        update_campaign(cid, concurrency=n)
        SESSION[chat_id] = {}
        testo, kb = campaign_view(cid)
        send(chat_id, f"✅ Concorrenza impostata a {n}.\n\n" + testo, kb)
        return

    if text.startswith("/start") or text == "menu":
        SESSION[chat_id] = {}
        send(chat_id,
             "🤖 Press-1 Batch Dialer\n\nInvia un file .txt/.csv con i numeri "
             "(uno per riga) oppure usa il menu.",
             main_menu())
        return

    # se sta creando una campagna, accetta anche numeri incollati nel testo
    if sess.get("step") == "await_numbers" and text:
        crea_campagna_da_testo(chat_id, text)
        return

    send(chat_id, "Usa il menu qui sotto.", main_menu())


def handle_document(chat_id, doc):
    file_id = doc["file_id"]
    info = api("getFile", file_id=file_id)
    path = info.get("result", {}).get("file_path")
    if not path:
        send(chat_id, "❌ Impossibile scaricare il file.")
        return
    try:
        url = f"https://api.telegram.org/file/bot{TOKEN}/{path}"
        contenuto = requests.get(url, timeout=30).content.decode("utf-8", errors="ignore")
    except Exception as e:
        send(chat_id, f"❌ Errore lettura file: {e}")
        return
    crea_campagna_da_testo(chat_id, contenuto, nome=doc.get("file_name", "campagna"))


def crea_campagna_da_testo(chat_id, testo, nome=None):
    numeri = parse_numeri(testo)
    if not numeri:
        send(chat_id, "❌ Nessun numero valido trovato (servono almeno 6 cifre per riga).")
        return
    nome = nome or f"campagna_{int(time.time())}"
    provider = get_setting("provider", DEFAULT_PROVIDER)
    conc = int(get_setting("concurrency", DEFAULT_CONCURRENCY))
    cid = create_campaign(chat_id, nome, provider, DEFAULT_MODE, conc)
    n = enqueue_numbers(cid, numeri)
    SESSION[chat_id] = {}
    testo_v, kb = campaign_view(cid)
    send(chat_id, f"✅ Caricati {n} numeri.\n\n" + testo_v, kb)


def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    message_id = cb["message"]["message_id"]
    data = cb.get("data", "")
    cb_id = cb["id"]

    if not is_admin(chat_id):
        answer_cb(cb_id, "Non autorizzato")
        return
    answer_cb(cb_id)

    if data == "menu":
        SESSION[chat_id] = {}
        edit(chat_id, message_id, "🤖 Press-1 Batch Dialer\n\nScegli un'azione:", main_menu())
        return

    if data == "new":
        SESSION[chat_id] = {"step": "await_numbers"}
        edit(chat_id, message_id,
             "📎 Invia ora un file .txt/.csv con i numeri (uno per riga),\n"
             "oppure incolla direttamente la lista dei numeri in un messaggio.",
             [[{"text": "⬅️ Menu", "callback_data": "menu"}]])
        return

    if data == "list":
        camps = get_user_campaigns(chat_id)
        if not camps:
            edit(chat_id, message_id, "Nessuna campagna.", [[{"text": "⬅️ Menu", "callback_data": "menu"}]])
            return
        kb = [[{"text": f"{c['name']} [{c['status']}]", "callback_data": f"view:{c['id']}"}] for c in camps]
        kb.append([{"text": "⬅️ Menu", "callback_data": "menu"}])
        edit(chat_id, message_id, "📊 Le tue campagne:", kb)
        return

    if ":" in data:
        azione, cid = data.split(":", 1)

        if azione == "view":
            testo, kb = campaign_view(cid)
            edit(chat_id, message_id, testo, kb)

        elif azione == "conc":
            SESSION[chat_id] = {"step": "concurrency", "draft": cid}
            kb = [[{"text": str(n), "callback_data": f"setconc:{cid}:{n}"}]
                  for n in (5, 10, 15, 20)]
            kb.append([{"text": "⬅️ Indietro", "callback_data": f"view:{cid}"}])
            edit(chat_id, message_id,
                 f"🔢 Quante chiamate contemporanee? (max {MAX_CONCURRENCY})\n"
                 "Scegli un valore o digita un numero.", kb)

        elif azione == "start":
            camp = get_campaign(cid)
            if camp and camp["status"] == "draft":
                update_campaign(cid, status="running", started_at=int(time.time()))
            testo, kb = campaign_view(cid)
            edit(chat_id, message_id, "▶️ Campagna avviata!\n\n" + testo, kb)

        elif azione == "stop":
            update_campaign(cid, status="stopped", ended_at=int(time.time()))
            # i 'pending' restano tali ma non essendo 'running' il dialer li ignora
            testo, kb = campaign_view(cid)
            edit(chat_id, message_id, "⏹ Campagna fermata.\n\n" + testo, kb)

        elif azione == "cancel":
            update_campaign(cid, status="stopped", ended_at=int(time.time()))
            edit(chat_id, message_id, "🗑 Campagna annullata.", main_menu())

    if data.startswith("setconc:"):
        _, cid, n = data.split(":")
        update_campaign(cid, concurrency=int(n))
        SESSION[chat_id] = {}
        testo, kb = campaign_view(cid)
        edit(chat_id, message_id, f"✅ Concorrenza: {n}\n\n" + testo, kb)


# ---------------- main loop ----------------

def main():
    init_db()
    print("Bot avviato!")
    offset = None
    while True:
        try:
            resp = requests.get(
                f"{API}/getUpdates",
                params={"offset": offset, "timeout": 30},
                timeout=40,
            ).json()
        except Exception as e:
            print(f"getUpdates errore: {e}")
            time.sleep(3)
            continue

        for upd in resp.get("result", []):
            offset = upd["update_id"] + 1
            try:
                if "message" in upd:
                    handle_message(upd["message"])
                elif "callback_query" in upd:
                    handle_callback(upd["callback_query"])
            except Exception as e:
                print(f"handler errore: {e}")


if __name__ == "__main__":
    main()
