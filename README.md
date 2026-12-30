# Agentic Photo Declutter

An AI agent that finds similar, accidental and oversized items in an Apple Photos library, and deletes only what you approve. It's a plugin for Claude.

The agent runs the workflow: it calls the tools, reads their results, looks at the pictures that need judgment, and decides what to do next. Ordinary, tested code does everything that has to be exact, and a person approves every deletion.

![Three near-identical selfies side by side, two marked Delete and one marked Keep, with the rest of the set and a small map below](docs/compare-view.webp)

## What makes it agentic

- **It works toward a goal over many steps,** from indexing the library to confirming the result.
- **It uses tools:** command-line scripts, image viewing and, where available, the Photos app itself.
- **It adapts to what it finds,** such as resuming a scan that ran out of time or stopping when a check fails.
- **Its freedom is limited on purpose.** The safety rules sit in code instead of its prompt, and it's told to stop for a person before anything is deleted.

## Where AI is used, and where it isn't

| Step | Done by |
|---|---|
| Running the workflow, choosing the next step and explaining results | **AI agent** (Claude) |
| Telling an accidental shot from a whiteboard, a receipt or a night sky | **AI agent** (Claude, looking at thumbnails) |
| Grouping similar photos | Code: image fingerprints and time taken |
| Suggesting which photo to keep | Code, using quality and face scores that Apple Photos has already computed |
| Checking what may be deleted | Code |
| Confirming what was deleted | Code, comparing the library before and after |
| Deciding what goes | **You** |

## Why it's built this way

Deleting family photos is a bad place for a model to be confidently wrong. So the model never decides what is safe:

- **Hard rules live in code.** The script leaves out favorites, refuses to empty a set of similar photos, and ignores anything on a page you haven't committed. There's no option to switch these off.
- **The script can't delete.** It reads a copy of the library's catalog and puts approved photos in an album. Deleting is a separate step in Photos.
- **Every delete is checked.** The script records the library first, then confirms that exactly the approved photos left. Any mismatch stops the process.
- **AI is used where rules failed.** Simple measures of blur and brightness kept flagging whiteboards, documents and night skies as accidents. Telling those apart takes looking at the picture.

Two things still rely on the model following instructions: waiting for your OK before pressing Delete in Photos, and not editing the script or its files to get past a check. An agent with shell access could do either, which is why the review album and Recently Deleted matter.

## Install

You need a Mac with a Photos library and Python 3.9 or later.

**Claude app:** use the desktop app on that Mac. Go to Customize > Plugins > Add marketplace, enter `nasserqadri/agentic-photo-declutter`, then install **agentic-photo-declutter**.

**Claude Code:**

```
/plugin marketplace add nasserqadri/agentic-photo-declutter
/plugin install agentic-photo-declutter@agentic-photo-declutter
```

Then ask Claude: "Help me declutter my photo library." Claude will ask for access to the library folder.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.svg">
  <img src="docs/how-it-works-light.svg" alt="Diagram of the steps. 1: the script scans a copy of the library catalog. 2: Claude picks out accidental shots. 3: the script builds a review page. 4: you choose what to delete. 5: the script checks your choices and they go in a review album. 6: you look through the album and approve. 7: the script checks the album. 8: Claude, or you, presses Delete in Photos. 9: the script verifies that only those photos left. 10: Claude reports back.">
</picture>

![The review page: a set of 14 similar photos, 13 marked Delete and one marked Keep, beside a map of where they were taken](docs/review-page.webp)

The photos and location in these screenshots are real. The dates, file names and sizes are made up.

## Good to know

- **Deleting affects every device.** With iCloud Photos on, deleted items leave your iPhone and iCloud too. They stay in Recently Deleted for 30 days and use space until then.
- **Your iPhone may gain little.** If Optimize iPhone Storage is on, the phone already keeps small copies.
- **Claude sees some pictures.** It views contact sheets of small thumbnails to pick out accidents, and may see Photos on screen if it does the deleting for you. The review page stays on your Mac. To skip the contact sheets, tell Claude not to use them.
- **Some previews are small.** Photos whose full versions are only in iCloud show at low resolution. Videos show a still frame.
- **Maps are drawn on your Mac.** Locations are rounded to about 1 km and never sent to a map service. They are saved in the review folder, so don't share it.
- **Hidden and shared-library items are left out.**
- **Apple can change the catalog.** The script reads an undocumented database. If a macOS update breaks it, it stops with a message.

## Status

Version 1.1. The automated tests cover the safety rules on a made-up library, and the scan has been run on a real library of about 13,000 items. An earlier version of this workflow removed 637 photos and videos from that library in four reviewed batches, and each check found that only the approved items had gone. This packaged version hasn't yet been through a full delete on a real library, so start with a small batch.

## How this was built

This project was built with AI assistance. Nasser Qadri set the goal and the limits, used the tool on his own library, and directed the changes that came out of using it, including side-by-side comparison, committing a page at a time, and reviewing an album before each delete. Claude wrote the code, tests and documentation.

## Development

```
python3 -m pip install -r plugins/agentic-photo-declutter/skills/agentic-photo-declutter/scripts/requirements.txt
python3 -m unittest discover -s tests
```

The tests need no real photos. Don't commit review folders, exports or catalog copies. `.gitignore` covers the usual names.

## License

MIT. The map outlines in `assets/map.js` are from [Natural Earth](https://www.naturalearthdata.com/) (public domain), packaged by [world-atlas](https://github.com/topojson/world-atlas) (ISC license, Copyright 2013-2019 Michael Bostock).
