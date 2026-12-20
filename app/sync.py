"""Applying a provider's current lineup to the database.

Rules for groups (categories):
  * First import of a provider: every group starts visible (hide-only model).
  * Later, a group the app has never seen before is decided like this:
      - an anchor group is set and present -> visible if it sits ABOVE the anchor,
        hidden if it sits below it;
      - no anchor (or the anchor disappeared) -> the provider's "new groups" default.
  * Groups you toggle yourself keep your choice forever, even if they vanish and return.
Channels inside a visible group are always included unless you hid them one by one.
"""
import sqlite3

from .db import log_event, now_iso


def _str(value) -> str:
    return "" if value is None else str(value).strip()


def apply_lineup(conn: sqlite3.Connection, provider, categories: list[dict], streams: list[dict]) -> dict:
    pid = provider["id"]
    now = now_iso()

    existing = conn.execute("SELECT * FROM groups WHERE provider_id=?", (pid,)).fetchall()
    first_import = len(existing) == 0
    by_cid = {g["category_id"]: g for g in existing}
    by_name: dict[str, sqlite3.Row] = {}
    for g in existing:
        by_name.setdefault(g["name"].casefold(), g)

    cat_ids = [_str(c.get("category_id")) for c in categories]
    anchor = provider["anchor_category_id"]
    anchor_pos = cat_ids.index(anchor) if anchor and anchor in cat_ids else None

    used: set[int] = set()
    new_groups: list[tuple[str, bool, str]] = []

    for pos, cat in enumerate(categories):
        cid = _str(cat.get("category_id"))
        if not cid:
            continue
        name = _str(cat.get("category_name")) or f"Category {cid}"
        row = by_cid.get(cid)
        if row is None or row["id"] in used:
            candidate = by_name.get(name.casefold())
            row = candidate if candidate is not None and candidate["id"] not in used else None

        if row is not None:
            used.add(row["id"])
            if row["category_id"] != cid:
                # Provider re-numbered this group; move our record (and its channels) over.
                conn.execute("DELETE FROM groups WHERE provider_id=? AND category_id=? AND id<>?", (pid, cid, row["id"]))
                conn.execute(
                    "UPDATE channels SET category_id=? WHERE provider_id=? AND category_id=?",
                    (cid, pid, row["category_id"]),
                )
            conn.execute(
                "UPDATE groups SET category_id=?, name=?, position=?, present=1, last_seen=? WHERE id=?",
                (cid, name, pos, now, row["id"]),
            )
            continue

        if first_import:
            enabled, decided = True, "initial"
        elif anchor_pos is not None:
            enabled = pos < anchor_pos
            decided = "above anchor" if enabled else "below anchor"
        else:
            enabled = provider["new_group_default"] == "show"
            decided = "new default"
        cur = conn.execute(
            "INSERT INTO groups(provider_id, category_id, name, position, enabled, decided_by, present, added_later,"
            " first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
            (pid, cid, name, pos, int(enabled), decided, 0 if first_import else 1, now, now),
        )
        used.add(cur.lastrowid)
        if not first_import:
            new_groups.append((name, enabled, decided))

    # Groups that are gone from the provider: keep them (and your choice), just mark absent.
    if used:
        placeholders = ",".join("?" * len(used))
        conn.execute(
            f"UPDATE groups SET present=0 WHERE provider_id=? AND id NOT IN ({placeholders})",
            (pid, *used),
        )
    else:
        conn.execute("UPDATE groups SET present=0 WHERE provider_id=?", (pid,))

    # Channels
    old = {r["stream_id"]: r for r in conn.execute(
        "SELECT id, stream_id, chno FROM channels WHERE provider_id=?", (pid,)
    )}
    max_chno = conn.execute(
        "SELECT MAX(chno) FROM channels WHERE provider_id=?", (pid,)
    ).fetchone()[0]
    next_chno = max(int(provider["chno_start"] or 1000), (max_chno or 0) + 1)

    seen: set[str] = set()
    updates, inserts = [], []
    for pos, s in enumerate(streams):
        sid = _str(s.get("stream_id"))
        if not sid or sid in seen:
            continue
        seen.add(sid)
        name = _str(s.get("name")) or f"Channel {sid}"
        logo = _str(s.get("stream_icon"))
        epg = _str(s.get("epg_channel_id"))
        cid = _str(s.get("category_id"))
        if sid in old:
            updates.append((name, logo, epg, cid, pos, now, old[sid]["id"]))
        else:
            inserts.append((pid, sid, cid, name, logo, epg, pos, next_chno, now, now))
            next_chno += 1

    conn.executemany(
        "UPDATE channels SET name=?, logo=?, epg_channel_id=?, category_id=?, position=?, present=1, last_seen=?"
        " WHERE id=?",
        updates,
    )
    conn.executemany(
        "INSERT INTO channels(provider_id, stream_id, category_id, name, logo, epg_channel_id, position, chno,"
        " present, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        inserts,
    )
    gone = [old[sid]["id"] for sid in old if sid not in seen]
    conn.executemany("UPDATE channels SET present=0 WHERE id=?", [(i,) for i in gone])

    conn.execute(
        "UPDATE groups SET channel_count=(SELECT COUNT(*) FROM channels c WHERE c.provider_id=groups.provider_id"
        " AND c.category_id=groups.category_id AND c.present=1) WHERE provider_id=?",
        (pid,),
    )
    conn.execute("UPDATE providers SET last_refresh=?, last_error=NULL WHERE id=?", (now, pid))

    pname = provider["name"]
    if first_import:
        log_event(conn, "import", f"{pname}: first import, {len(categories)} groups and {len(seen)} channels", pid)
    for name, enabled, decided in new_groups:
        state = "shown" if enabled else "hidden"
        log_event(conn, "new_group", f"{pname}: new group '{name}' ({decided}) → {state}", pid)
    if anchor and anchor_pos is None and not first_import:
        log_event(conn, "warning", f"{pname}: anchor group is missing from the provider's list", pid)

    return {
        "groups": len(categories),
        "channels": len(seen),
        "new_groups": new_groups,
        "new_channels": len(inserts),
        "removed_channels": len(gone),
    }
