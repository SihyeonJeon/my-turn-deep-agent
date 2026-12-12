"""Local review, digest and outbox records."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    run_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, body TEXT NOT NULL,
    status TEXT NOT NULL, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    run_id TEXT PRIMARY KEY REFERENCES cards(run_id), event_id TEXT NOT NULL,
    body TEXT NOT NULL, queued_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_dispatch_per_event ON outbox(event_id);
"""


@contextmanager
def database(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(root / "journal.sqlite", timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
        with db:
            yield db
    finally:
        db.close()


def save(root, run_id, card):
    review = card["outcome"] in {"approval", "settle"}
    status = "pending" if review else card["outcome"]
    with database(root) as db:
        db.execute("INSERT INTO cards VALUES (?, ?, ?, ?, NULL)",
                   (run_id, card["event"], json.dumps(card, ensure_ascii=False), status))
    return status


def review(root, run_id, accepted):
    status = "approved" if accepted else "rejected"
    at = datetime.now(timezone.utc).isoformat()
    with database(root) as db:
        changed = db.execute(
            "UPDATE cards SET status = ?, decided_at = ? WHERE run_id = ? AND status = 'pending'",
            (status, at, run_id),
        ).rowcount
        if changed != 1:
            raise ValueError("검토 대기 중인 회신을 찾을 수 없습니다.")
        row = db.execute("SELECT * FROM cards WHERE run_id = ?", (run_id,)).fetchone()
        body = json.loads(row["body"])["worker_draft"]
        if accepted:
            queued = db.execute(
                "INSERT INTO outbox VALUES (?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING",
                (run_id, row["event_id"], body, at),
            ).rowcount
            if queued != 1:
                raise ValueError("이 이벤트의 회신이 발송함에 있습니다.")
    return {"run_id": run_id, "status": status, "queued_locally": accepted, "at": at}


def entries(root, kind, through=None):
    with database(root) as db:
        if kind == "outbox":
            return [dict(row) for row in db.execute("SELECT * FROM outbox ORDER BY queued_at")]
        if kind == "reviews":
            return [dict(row) for row in db.execute(
                "SELECT run_id, event_id, status, decided_at FROM cards "
                "WHERE decided_at IS NOT NULL ORDER BY decided_at"
            )]
        rows = db.execute("SELECT * FROM cards WHERE status = ? ORDER BY rowid", (kind,))
        cards = [{"run_id": row["run_id"], **json.loads(row["body"])} for row in rows]
    if through and kind == "digest":
        return [item for item in cards if datetime.fromisoformat(item["digest_at"]) <= through]
    return cards
