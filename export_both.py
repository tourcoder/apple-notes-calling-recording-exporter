#!/usr/bin/env python3
"""
Export both files Apple Notes keeps for every call recording.

    cd <a copy of the Notes container>      # folder name doesn't matter
    python3 export_both.py

Each recording is stored twice: a plain .m4a for playback, and a .mov holding
the same audio plus whatever timed metadata newer versions of Notes use. Both
are written to ./export_result/ under the same timestamp, so the pair sits
together:

    20251225163812.m4a
    20251225163812.mov

Both are named after the moment recording started, taken from the .m4a. (The
.mov's own creation date is when recording *finished*, so using it would put
the pair under two different names.) The source folder is only ever read.

Author:  Bin Hua <code@tourcoder.com>
Source:  https://github.com/tourcoder/apple-notes-calling-recording-exporter
Issues:  https://github.com/tourcoder/apple-notes-calling-recording-exporter/issues
License: MIT
"""

import csv
import shutil
import sqlite3
import struct
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

CORE_DATA_EPOCH = 978307200      # Core Data counts from 2001-01-01
QUICKTIME_EPOCH = 2082844800     # MPEG-4 counts from 1904-01-01
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".caf", ".aac", ".aiff", ".aif", ".amr",
             ".mov", ".mp4"}          # call recordings are not always .m4a
TITLES = {"call recording", "通话录音", "通話錄音", "録音", "grabación de llamada",
          "enregistrement d'appel", "anrufaufzeichnung", "gravação de chamada"}


def die(msg):
    sys.exit(f"\n{msg}\n")


def check_here():
    """The current folder must contain Accounts/ and NoteStore.sqlite."""
    here = Path.cwd()
    problems = []
    if not (here / "Accounts").is_dir():
        problems.append("  missing: Accounts/")
    if not (here / "NoteStore.sqlite").is_file():
        problems.append("  missing: NoteStore.sqlite")
    if problems:
        die("This folder is not an Apple Notes container.\n" + "\n".join(problems) +
            "\n\nCopy ~/Library/Group Containers/group.com.apple.notes somewhere,"
            "\ncd into that copy, and run this again.")
    if "Group Containers" in here.parts:
        die("This is the live Notes container, not a copy.\n"
            "Writing here could break syncing. Copy it out first, then run this\n"
            "from the copy.")
    return here


def read_mp4(path):
    """(time written inside the file, duration in seconds) from moov/mvhd."""
    try:
        with open(path, "rb") as f:
            buf = f.read(4 << 20)
    except OSError:
        return None, 0.0

    def walk(pos, end, depth=0):
        while pos + 8 <= end and depth < 4:
            try:
                size, kind = struct.unpack(">I4s", buf[pos:pos + 8])
            except struct.error:
                return None, 0.0
            body = pos + 8
            if size == 1:
                if pos + 16 > end:
                    return None, 0.0
                size = struct.unpack(">Q", buf[pos + 8:pos + 16])[0]
                body = pos + 16
            elif size == 0:
                size = end - pos
            if size < 8:
                return None, 0.0
            if kind == b"mvhd":
                try:
                    if buf[body] == 1:
                        made, _, scale, dur = struct.unpack(">QQIQ", buf[body + 4:body + 32])
                    else:
                        made, _, scale, dur = struct.unpack(">IIII", buf[body + 4:body + 20])
                except struct.error:
                    return None, 0.0
                when = None
                if made:
                    try:
                        when = datetime.fromtimestamp(made - QUICKTIME_EPOCH, tz=timezone.utc)
                    except (OSError, OverflowError, ValueError):
                        pass
                return when, (dur / scale if scale else 0.0)
            if kind == b"moov":
                got = walk(body, min(pos + size, end), depth + 1)
                if got[0] or got[1]:
                    return got
            pos += size
        return None, 0.0

    return walk(0, len(buf))


def db_time(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value + CORE_DATA_EPOCH, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None


def find_files(root):
    """One pass over Accounts/*/Media/<id>/  ->  {id: {filename: path}}"""
    found = defaultdict(dict)
    for account in sorted((root / "Accounts").iterdir()):
        for media_dir in (account / "Media").iterdir() if (account / "Media").is_dir() else []:
            if media_dir.is_dir():
                for f in media_dir.rglob("*"):
                    if f.is_file() and not f.name.startswith("."):
                        found[media_dir.name][f.name] = f
    return found


def read_database(root, tmp):
    """Copy the database aside so its write-ahead log gets merged, then read it."""
    copy = Path(tmp) / "NoteStore.sqlite"
    shutil.copy2(root / "NoteStore.sqlite", copy)
    stale = True
    for suffix in ("-wal", "-shm"):
        side = root / ("NoteStore.sqlite" + suffix)
        if side.exists():
            shutil.copy2(side, Path(str(copy) + suffix))
            stale = False
    if stale:
        print("  note: no -wal file alongside the database; if this copy was made"
              "\n        while Notes was running, the newest recordings may be missing")
    conn = sqlite3.connect(str(copy))
    conn.row_factory = sqlite3.Row
    return conn


def gather(conn, files):
    table = "ZICCLOUDSYNCINGOBJECT"
    columns = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    if "ZFILENAME" not in columns or "ZMEDIA" not in columns:
        die("This database doesn't look like the Notes schema this script knows.\n"
            "Apple probably changed it in a macOS update.")

    # Each call recording is one "parent" audio attachment plus a derived child
    # (a .MOV carrying ZDURATION) that points back via ZPARENTATTACHMENT.
    # Counting both is what doubled the totals, so children are set aside here
    # and used only for their duration.
    media = {r["Z_PK"]: dict(r) for r in conn.execute(
        f'SELECT * FROM "{table}" WHERE ZFILENAME IS NOT NULL AND ZFILENAME != ""')}
    attachments = [dict(r) for r in conn.execute(
        f'SELECT * FROM "{table}" WHERE ZMEDIA IS NOT NULL')]
    notes = {r["Z_PK"]: dict(r) for r in conn.execute(
        f'SELECT Z_PK, ZTITLE, ZMARKEDFORDELETION FROM "{table}"')}

    child_of = {}
    if "ZPARENTATTACHMENT" in columns:
        for a in attachments:
            if a.get("ZPARENTATTACHMENT"):
                child_of.setdefault(a["ZPARENTATTACHMENT"], a)

    keep, skipped, labels = [], Counter(), Counter()
    for a in attachments:
        if a.get("ZPARENTATTACHMENT"):
            continue                      # derived child, not a recording of its own
        m = media.get(a.get("ZMEDIA"), {})
        media_id = m.get("ZIDENTIFIER") or a.get("ZIDENTIFIER")
        filename = m.get("ZFILENAME") or a.get("ZFILENAME") or ""
        if not media_id or not filename:
            skipped["no file attached"] += 1
            continue

        uti = (a.get("ZTYPEUTI") or m.get("ZTYPEUTI") or "").lower()
        if Path(filename).suffix.lower() not in AUDIO_EXT and "audio" not in uti:
            skipped["not an audio attachment"] += 1
            continue
        # ZMARKEDFORDELETION survives being restored from the trash, so it says
        # nothing reliable about whether a note still exists. Never filter on it;
        # just carry it through to the manifest.
        note = notes.get(a.get("ZNOTE"), {})
        flagged = bool(note.get("ZMARKEDFORDELETION")
                       or a.get("ZMARKEDFORDELETION") or m.get("ZMARKEDFORDELETION"))
        if a.get("ZISPASSWORDPROTECTED") or m.get("ZISPASSWORDPROTECTED"):
            skipped["inside a locked note"] += 1
            continue

        here = files.get(media_id)
        if here is None or filename not in here:
            skipped["not downloaded yet (still in iCloud)"] += 1
            continue
        path = here[filename]
        if path.stat().st_size == 0:
            skipped["not downloaded yet (still in iCloud)"] += 1
            continue

        # The parent's creation date is when recording started: the child is
        # created one duration later, and Apple writes that same start time into
        # the child's filename (moments_MM_DD_HH_MM_SS-audio.MOV).
        started = db_time(a.get("ZCREATIONDATE")) or db_time(m.get("ZCREATIONDATE"))
        if not started:
            skipped["no timestamp in the database"] += 1
            continue

        child = child_of.get(a["Z_PK"], {})
        duration = child.get("ZDURATION") or 0.0
        if not duration:
            duration = read_mp4(path)[1]

        # the child's file lives under its own media object
        child_path, child_state = None, "no second file in the database"
        if child:
            cm = media.get(child.get("ZMEDIA"), {})
            cname = cm.get("ZFILENAME") or ""
            cbucket = files.get(cm.get("ZIDENTIFIER"))
            if cbucket and cname in cbucket and cbucket[cname].stat().st_size:
                child_path, child_state = cbucket[cname], "ok"
            else:
                child_state = "not downloaded yet (still in iCloud)"

        labels[a.get("ZTITLE") or "(no title)"] += 1
        keep.append({"path": path, "started": started, "duration": float(duration),
                     "note": note.get("ZTITLE") or "",
                     "media_id": media_id, "original": filename,
                     "marked_deleted": flagged,
                     "child_path": child_path, "child_state": child_state})
    return keep, skipped, labels



def put(source, target, tally):
    """Copy one file unless an identical-sized one is already there."""
    if target.exists() and target.stat().st_size == source.stat().st_size:
        tally["already there"] += 1
        return False
    shutil.copy2(source, target)
    tally["copied"] += 1
    return True


def export(items, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    used, rows = set(), []
    audio, video, missing_child = Counter(), Counter(), Counter()

    for it in sorted(items, key=lambda x: x["started"]):
        local = it["started"].astimezone()

        # One stem per recording, so the two files sit next to each other.
        stem, n = local.strftime("%Y%m%d%H%M%S"), 2
        while stem in used:
            stem, n = f"{local:%Y%m%d%H%M%S}-{n}", n + 1
        used.add(stem)

        m4a_name = stem + (it["path"].suffix.lower() or ".m4a")
        put(it["path"], out_dir / m4a_name, audio)

        mov_name = ""
        if it["child_path"] is not None:
            mov_name = stem + (it["child_path"].suffix.lower() or ".mov")
            put(it["child_path"], out_dir / mov_name, video)
        else:
            missing_child[it["child_state"]] += 1

        minutes, seconds = divmod(int(it["duration"]), 60)
        second = f"+ {Path(mov_name).suffix[1:]}" if mov_name else "(no pair)"
        print(f"  {m4a_name:<22}{it['path'].stat().st_size / 1048576:>7.1f} MB"
              f"{minutes:>5}m{seconds:02d}s  {second:<9} {it['note'][:22]}")

        rows.append({"recorded": local.strftime("%Y-%m-%d %H:%M:%S"),
                     "utc_offset": local.strftime("%z"),
                     "duration_seconds": round(it["duration"]),
                     "audio_file": m4a_name, "second_file": mov_name,
                     "second_file_state": it["child_state"],
                     "note_title": it["note"], "original_name": it["original"],
                     "media_id": it["media_id"],
                     "marked_deleted": "yes" if it["marked_deleted"] else ""})

    if rows:
        with open(out_dir / "manifest.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return audio, video, missing_child


def main():
    root = check_here()
    files = find_files(root)
    with tempfile.TemporaryDirectory() as tmp:
        conn = read_database(root, tmp)
        try:
            items, skipped, labels = gather(conn, files)
        finally:
            conn.close()

    if not items:
        print("\nNo recordings found.")
        for reason, n in skipped.most_common():
            print(f"  {n:>4}  {reason}")
        return

    print(f"\nFound {len(items)} recording(s), named by the time recording started.")
    for label, n in labels.most_common():
        print(f"    {n:>5}  titled \"{label}\"")
    print()

    out_dir = root / "export_result"
    audio, video, missing_child = export(items, out_dir)

    def line(label, tally):
        parts = [f"{n} {k}" for k, n in tally.most_common()]
        print(f"  {label:<14} {', '.join(parts) if parts else 'none'}")

    print()
    line("audio files", audio)
    flagged = sum(1 for i in items if i["marked_deleted"])
    line("second files", video)
    for reason, n in missing_child.most_common():
        print(f"  {'':<14} {n} without a second file: {reason}")
    if flagged:
        print(f"  {'':<14} {flagged} still carry a stale deletion flag (exported anyway)")
    for reason, n in skipped.most_common():
        print(f"  {n:>4} skipped: {reason}")
    print(f"  {'-' * 40}\n  {len(items) + sum(skipped.values()):>4} recordings examined in total")
    print(f"\n-> {out_dir}")


if __name__ == "__main__":
    main()
