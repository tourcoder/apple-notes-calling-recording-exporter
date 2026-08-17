# Apple Notes Call Recording Exporter

Bulk-export call recordings from Apple Notes, named by when they were recorded.

```
20251225163812.m4a
20260103091032.m4a
20260214203457.m4a
```

Since iOS 18.1, call recordings land in Notes. There's no bulk export, they often
show as broken placeholders on macOS, and every tool that does export them writes
several hundred files all called `Call Recording.m4a`. This reads the database
directly and names each file by its recording time.

Python 3.8+, standard library only.

## Setup

Notes stores its data in `~/Library/Group Containers/group.com.apple.notes`, which is TCC-protected — the terminal can't read it, but Finder can. Copy it out:

1. Finder → `Cmd+Shift+G` → `~/Library/Group Containers/`
2. Drag `group.com.apple.notes` to your Desktop or somewhere

**Before running, open Notes and scroll through your recordings**, especially old
ones. Attachments download on demand; a note existing doesn't mean its audio is on disk. A large `not downloaded yet` count means this step needs another pass.

## Usage

```bash
cd ~/Desktop/group.com.apple.notes
python3 export_recordings.py
```

No arguments. Results land in `./export_result/`.

| Script | Exports |
|---|---|
| `export_recordings.py` | `.m4a` only — this is the recording you want |
| `export_both.py` | `.m4a` plus its paired `.mov` (see below) |

`export_both.py` names both files with the same timestamp, so pairs sit together:
`20250411160600.m4a`, `20250411160600.mov`.

## Output

```
Found 807 recording(s), named by the time recording started.
      748  titled "Call Recording"
       59  titled "Recording in Phone Call"

  20251225163812.m4a        4.2 MB    8m00s   Supplier pricing call
  ...

807 copied
----------------------------------
807 attachments examined in total
```

**The total is there so you can check the arithmetic.** Copied plus skipped must
equal it, and it should match the recording count in your Notes sidebar. If it
doesn't, that's a bug — please open an issue.

`export_result/manifest.csv` maps each timestamped file back to its note, with
duration, UTC offset, original name, and database ID. Since filenames are pure
timestamps, this is how you tell which call is which.

Skip reasons are self-explanatory except `not downloaded yet (still in iCloud)`,
which means go back to the Setup step. A `no -wal file` warning means the copy
missed `NoteStore.sqlite-wal`; copy the whole folder rather than picking files, or your newest recordings will be missing.

Re-running only copies what's new.

## What this had to figure out

Undocumented details, in case you're writing something similar:

**Each recording is two attachments, not one.** A parent `.m4a` titled `Call Recording`, and a child `moments_MM_DD_HH_MM_SS-audio.MOV` that points back via `ZPARENTATTACHMENT`. Iterating over rows with a `ZFILENAME` counts everything twice. Select on **audio UTI + null `ZPARENTATTACHMENT`** instead.

**Don't match on title.** There are at least two (`Call Recording`, `Recording in Phone Call`) and they change with system language.

**The parent's `ZCREATIONDATE` is when recording started.** Three independent confirmations: the child is created exactly one duration later; Apple writes that same local time into the child's filename; and it matches what Notes displays. Add 978307200 to convert from the Core Data epoch.

**Copy `-wal` and `-shm` alongside the database.** Opening the `.sqlite` alone silently returns a stale snapshot missing your most recent recordings.

**`ZMARKEDFORDELETION` is unreliable.** It survives restoration from the trash, on both note and attachment rows. Filtering on it silently drops recordings that still exist. These scripts export regardless and just flag it in the manifest.

**The `.mov` is probably a compatibility pair** — informed speculation, not documented. `ZMINIMUMSUPPORTEDNOTESVERSION = 15` appears only on the child, so the `.m4a` looks like the universally playable fallback and the `.mov` like the richer version for newer clients. A QuickTime container can carry timed metadata tracks that an `.m4a` can't, which would explain how transcripts highlight in sync during playback. Bitrates fit: the `.m4a` sits at a steady 192 kbps, the `.mov` varies between 141–214. To check:

```bash
find Accounts -name "*.MOV" | head -1 | xargs ffprobe -v error \
  -show_entries stream=index,codec_type -of csv
```

An extra `data` track would confirm it.

## Caveats

- The Notes schema is private and Apple may change it in any major macOS release. The scripts fail loudly on an unfamiliar schema rather than producing wrong output.
- Source files are only ever read. The scripts refuse to run from inside the live container so they can't disturb syncing.
- Filenames use your system timezone at the time you run the script. For calls made in another timezone, see the `utc_offset` column in the manifest.

## Issues

Include your macOS version, the full script output, and the recording count from
your Notes sidebar.

## License

[MIT](/LICENSE), 2026-Present, TOURCODER.COM
