---
name: agentic-photo-declutter
description: Agentic decluttering for an Apple Photos library on a Mac, with a person approving every deletion. Finds look-alike, duplicate and accidental photos and the biggest videos, builds a local page to compare them side by side, and deletes only what the person commits and approves. Use when someone wants to remove duplicate or similar photos, clear out Photos, or free up iPhone or iCloud photo storage.
---

# Agentic Photo Declutter

`scripts/photo_declutter.py` does the work that has to be exact: indexing, grouping, checking exports and comparing the library before and after. Run it for those steps. Don't rebuild a batch, count items or judge a mismatch by hand.

The script never deletes anything and never writes to the Photos library. Deleting happens in Photos, after the person says so.

## Rules

- Delete only after the person has seen the review album and told you to delete that batch. Committing a page or sending an export is not that approval.
- Exit code 2 means a safety check failed. Stop, tell the person what it said, and don't work around it.
- Never edit an export, `state.json` or a generated script to get past a check.
- Favorites, hidden items and items in a shared library are left out by the script. Leave them out.
- Never empty Recently Deleted. It is the person's only way back.
- The review page and work folder hold private photos and where they were taken. Keep them on the person's computer. Don't publish or upload them, or commit them to a repository.
- You will see family photos and sometimes documents in the contact sheets. Don't describe or repeat personal details from them.

## Before you start

1. Say what deleting does: with iCloud Photos on, it removes items from every device and from iCloud. They stay in Recently Deleted for 30 days and use space until then.
2. If the goal is space on an iPhone, ask what Settings > General > iPhone Storage shows for Photos and Messages, and whether Optimize iPhone Storage is on. With it on, the phone already keeps small copies, so deleting photos may free little there. Say so before they spend hours on it.

## Setup

Set `T` to this skill's `scripts/photo_declutter.py`, then:

```
python3 -m pip install -r <scripts folder>/requirements.txt    # a virtual environment is fine
python3 "$T" doctor
```

If the library isn't readable, the app running the command needs access under System Settings > Privacy & Security (Photos, or Full Disk Access).

**When commands run in a sandbox linked to the Mac** (for example, a Claude desktop chat with connected folders):

- Ask for the Photos library folder read-only, and for Downloads.
- If the sandbox can't see this skill's folder, copy `scripts` and `assets`, side by side, into the sandbox's own home folder.
- Pass `--library` and `--out` with the sandbox's paths, and keep `--work` in one place for the whole cleanup. If the sandbox may be wiped, put it inside the review folder.
- If commands have a time limit, add `--seconds 100` to `scan` and `page`. Exit code 3 means run the same command again.

## Steps

**1. Scan.** `python3 "$T" scan`

**2. Look over accidental shots.** `python3 "$T" sheets` writes numbered contact sheets. View each one and note the numbers that are clearly accidents: blur, black frames, pockets, floors, fingers over the lens. The candidates also include whiteboards, documents, receipts, night skies and concerts. Leave those out, and leave out anything you're unsure of.

**3. Build the page.** `python3 "$T" page --accidental 3,8,12-15`

Tell the person to open `Review photos.html` in the output folder. Each set has a map of where it was taken, drawn offline. Click a picture to compare a set, commit a page at a time, and click **Export committed choices for Claude** when ready. Progress is saved in that browser.

**4. Check the export.** `python3 "$T" batch` reads the newest export in Downloads. Pass on what it left out, favorites by name.

**5. Gather.** `python3 "$T" gather` puts the batch in an album named "To delete N - review first". Where it can't run, have the person open the `gather-N.applescript` file it names in Script Editor and click Run. The first time, macOS asks whether to let the app control Photos.

**6. Wait for the OK.** Ask the person to look through the album, use **Remove from Album** (not Delete) for anything they want to keep, and tell you to delete the rest.

**7. Delete.**

1. Run `python3 "$T" check-album`. It must say ok. If the album changes afterward, run it again.
2. In Photos, open the album, choose Edit > Select All, then Image > Delete N Photos. N must equal the number `check-album` gave. If it doesn't, stop. Do this through computer use if you have it. Otherwise give the person these steps. Pressing Delete on its own only removes items from the album.
3. Run `python3 "$T" verify` and report the result. If it says items outside the album are gone, tell the person at once and point them to Recently Deleted.

**Next batches.** Repeat from step 4. Items from earlier batches are skipped. To pick up new photos, run `scan` and `page` again: reviewed sets stay done. `discard` drops a batch that was never deleted, and `status` shows progress.
