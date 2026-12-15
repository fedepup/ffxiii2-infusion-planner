# docs

Local files only: apart from this README, nothing in this folder is published.

To extract the data from the guide again:

1. Open the guide's print version:
   https://gamefaqs.gamespot.com/xbox360/619314-final-fantasy-xiii-2/faqs/63731?print=1
2. Copy all of its text and paste it into a plain text file saved in this folder as `guide_full.txt` (UTF-8).
3. From the repository folder, run:

   ```sh
   python tools/extract_monsters.py   # data/*.csv
   python tools/extract_builds.py     # tests/guide_builds.json
   python build_db.py                 # data/infusion.db
   ```

The guide is the Monster Infusion FAQ by sakurayule, BMSirius and Taly932. Its authors do not allow re-hosting it,
so it is not part of this repository.
