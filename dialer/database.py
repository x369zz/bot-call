"""
Livello dati del Press-1 Batch Dialer (SQLite in WAL mode).

WAL permette letture concorrenti mentre una scrittura è in corso: indispensabile
quando N processi agi_call.py aggiornano lo stato delle chiamate insieme al worker
del dialer. busy_timeout evita gli errori "database is locked" sotto carico.
"""
import sqlite3
import time
import uuid

from config import DB_PATH

# Stati che occupano uno "slot" di concorrenza (chiamata ancora viva)
ACTIVE_STATES = (
    "queued", "calling", "ringing", "answered", "waiting_press1",
    "press1", "dtmf_request", "dtmf_received", "validating",
)
# Stati terminali (chiamata conclusa, slot liberato)
TERMINAL_STATES = (
    "no_answer", "failed", "no_press1", "invalid_key",
    "completed", "timeout", "error", "stopped",
)


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT,
        updated_at INTEGER
    )""")

    c.execute("""
    CREATE TABLE IF NOT EXISTS campaigns (
        id TEXT PRIMARY KEY,
        owner_chat_id TEXT NOT NULL,
        name TEXT,
        provider TEXT NOT NULL,
        mode TEXT NOT NULL,
        concurrency INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',   -- draft|running|paused|done|stopped
        total INTEGER DEFAULT 0,
        created_at INTEGER NOT NULL,
        started_at INTEGER,
        ended_at INTEGER
    )""")

    c.execute("""
    CREATE TABLE IF NOT EXISTS calls (
        id TEXT PRIMARY KEY,
        campaign_id TEXT NOT NULL,
        numero TEXT NOT NULL,
        stato TEXT NOT NULL DEFAULT 'pending',  -- pending -> queued -> ... -> terminal
        dtmf_inserito TEXT,
        durata INTEGER,
        created_at INTEGER NOT NULL,
        started_at INTEGER,
        ended_at INTEGER,
        FOREIGN KEY (campaign_id) REFERENCES campaigns(id)
    )""")

    c.execute("CREATE INDEX IF NOT EXISTS idx_calls_campaign ON calls(campaign_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_calls_stato ON calls(stato)")

    conn.commit()
    conn.close()
    print("Database inizializzato (WAL)")


# ---------------- settings ----------------

def get_setting(key, default=None):
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = get_conn()
    conn.execute(
        """INSERT INTO settings(key, value, updated_at) VALUES(?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (key, str(value), int(time.time())),
    )
    conn.commit()
    conn.close()


# ---------------- campaigns ----------------

def create_campaign(owner_chat_id, name, provider, mode, concurrency):
    cid = str(uuid.uuid4())
    conn = get_conn()
    conn.execute(
        """INSERT INTO campaigns(id, owner_chat_id, name, provider, mode, concurrency, status, created_at)
           VALUES(?,?,?,?,?,?, 'draft', ?)""",
        (cid, str(owner_chat_id), name, provider, mode, concurrency, int(time.time())),
    )
    conn.commit()
    conn.close()
    return cid


def get_campaign(cid):
    conn = get_conn()
    row = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_campaign(cid, **kwargs):
    if not kwargs:
        return
    conn = get_conn()
    fields = ", ".join(f"{k}=?" for k in kwargs)
    conn.execute(f"UPDATE campaigns SET {fields} WHERE id=?", list(kwargs.values()) + [cid])
    conn.commit()
    conn.close()


def get_running_campaigns():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM campaigns WHERE status='running'").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_user_campaigns(owner_chat_id, limit=10):
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM campaigns WHERE owner_chat_id=? ORDER BY created_at DESC LIMIT ?",
        (str(owner_chat_id), limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------------- calls ----------------

def enqueue_numbers(campaign_id, numeri):
    """Inserisce una lista di numeri come chiamate 'pending'. Ritorna quanti inseriti."""
    now = int(time.time())
    conn = get_conn()
    c = conn.cursor()
    n = 0
    for numero in numeri:
        c.execute(
            "INSERT INTO calls(id, campaign_id, numero, stato, created_at) VALUES(?,?,?, 'pending', ?)",
            (str(uuid.uuid4()), campaign_id, numero, now),
        )
        n += 1
    c.execute("UPDATE campaigns SET total = total + ? WHERE id=?", (n, campaign_id))
    conn.commit()
    conn.close()
    return n


def get_call(call_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_call(call_id, **kwargs):
    if not kwargs:
        return
    conn = get_conn()
    fields = ", ".join(f"{k}=?" for k in kwargs)
    conn.execute(f"UPDATE calls SET {fields} WHERE id=?", list(kwargs.values()) + [call_id])
    conn.commit()
    conn.close()


def claim_next_pending(campaign_id):
    """
    Prende atomicamente il prossimo numero 'pending' e lo porta a 'queued'.
    Ritorna il dict della call, o None se la coda è vuota.
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute("BEGIN IMMEDIATE")
    row = c.execute(
        "SELECT * FROM calls WHERE campaign_id=? AND stato='pending' ORDER BY created_at LIMIT 1",
        (campaign_id,),
    ).fetchone()
    if not row:
        conn.commit()
        conn.close()
        return None
    c.execute("UPDATE calls SET stato='queued' WHERE id=?", (row["id"],))
    conn.commit()
    call = dict(row)
    conn.close()
    call["stato"] = "queued"
    return call


def count_active(campaign_id):
    placeholders = ",".join("?" * len(ACTIVE_STATES))
    conn = get_conn()
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM calls WHERE campaign_id=? AND stato IN ({placeholders})",
        (campaign_id, *ACTIVE_STATES),
    ).fetchone()
    conn.close()
    return row["n"]


def count_pending(campaign_id):
    conn = get_conn()
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM calls WHERE campaign_id=? AND stato='pending'",
        (campaign_id,),
    ).fetchone()
    conn.close()
    return row["n"]


def campaign_stats(campaign_id):
    conn = get_conn()
    rows = conn.execute(
        "SELECT stato, COUNT(*) AS n FROM calls WHERE campaign_id=? GROUP BY stato",
        (campaign_id,),
    ).fetchall()
    conn.close()
    return {r["stato"]: r["n"] for r in rows}


def cleanup_stuck(campaign_id, stuck_timeout):
    """
    Libera gli slot occupati da chiamate mai risposte: quelle in stato attivo ma
    MAI arrivate ad 'answered' (started_at IS NULL) e più vecchie di stuck_timeout.
    Le marca 'no_answer'. Ritorna quante ne ha chiuse.
    """
    now = int(time.time())
    limite = now - stuck_timeout
    placeholders = ",".join("?" * len(ACTIVE_STATES))
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute(
        f"""SELECT id FROM calls
            WHERE campaign_id=? AND started_at IS NULL
              AND stato IN ({placeholders}) AND created_at < ?""",
        (campaign_id, *ACTIVE_STATES, limite),
    ).fetchall()
    for r in rows:
        c.execute(
            "UPDATE calls SET stato='no_answer', ended_at=? WHERE id=?",
            (now, r["id"]),
        )
    conn.commit()
    conn.close()
    return len(rows)


if __name__ == "__main__":
    init_db()
