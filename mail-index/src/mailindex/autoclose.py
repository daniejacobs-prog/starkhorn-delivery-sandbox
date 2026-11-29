"""Close 'needs reply' cards automatically when you have replied in the same thread.

Only cards the system created and you have not moved yourself are touched.
"""

from __future__ import annotations

import sqlite3

from .db import now_iso


def close_replied(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT t.id, m.conversation_id, m.received_at
        FROM tasks t JOIN messages m ON m.id = t.message_id
        WHERE t.type = 'needs_reply' AND t.status != 'done' AND t.status_source = 'auto'
          AND m.conversation_id IS NOT NULL AND m.is_from_me = 0
        """
    ).fetchall()
    closed = 0
    for r in rows:
        reply = conn.execute(
            """SELECT sent_at, subject FROM messages
               WHERE conversation_id = ? AND is_from_me = 1 AND deleted = 0
                 AND COALESCE(sent_at, received_at) > ?
               ORDER BY sent_at LIMIT 1""",
            (r["conversation_id"], r["received_at"]),
        ).fetchone()
        if reply:
            conn.execute(
                "UPDATE tasks SET status='done', done_reason=?, updated_at=? WHERE id=?",
                (f"Auto-closed: you replied on {(reply['sent_at'] or '')[:10]}", now_iso(), r["id"]),
            )
            closed += 1
    conn.commit()
    return closed
