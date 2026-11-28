# Recipe Box

Self-hosted recipe box for phone and PC: save recipes from links, typed text or photos; index recipes you already have in Nextcloud or your browser bookmarks; log each time you cook something with the date, a star rating, notes and photos; keep a pantry inventory by scanning receipts or photographing items; and build a combined shopping list that stays in sync with a Tasks.org grocery list. Everything syncs to your home server over Tailscale.

```
RECIPE BOX — home server with sync
==================================

One recipe box on your Pop!_OS server, shared by your phone and PC. Each device also keeps a
local copy, so the app works offline and sends its changes when it reconnects.
Only devices signed in to your Tailscale account can reach it.

INSTALL (on the Pop!_OS server, about 2 minutes)
  1. On the server:  git clone https://github.com/teksentaa/RecipeBox.git ~/RecipeBox && cd ~/RecipeBox
  2. Run:   sudo ./install.sh
  3. It prints your address, e.g.  https://pop-os.tail1234.ts.net:8445
     (The seed planner uses 8443. To pick another port:  sudo HTTPS_PORT=8446 ./install.sh)

ON YOUR PHONE AND PC
  - Make sure the Tailscale app is on and signed in.
  - Open the address. On the phone, add it to the home screen
    (iPhone: Share > Add to Home Screen. Android: menu > Add to Home screen).
  - On Android, once it's on the home screen, Recipe Box appears in the Share menu:
    share a recipe page from your browser and it opens ready to save.

ADDING RECIPES (Recipes tab > + Add recipe)
  - Paste a link: the page's recipe (ingredients, steps, times, servings, photo) is read
    from the schema.org data most recipe sites publish. Check it over, then save.
    Pages without it are saved as a link you can fill in later.
  - Type or paste a recipe: headings like "Ingredients" and "Directions" split it up.
  - Photograph a recipe card: the photo becomes the recipe.

RECIPES YOU ALREADY HAVE (+ Add recipe > Bring in recipes you already have)
  - Nextcloud folder (needs the Nextcloud setup below). Browse to the folder and tap Index.
      Nextcloud Cookbook recipes (recipe.json + photo)   full recipe
      saved web pages (.html)                             full recipe, linked to the original site
      .url / .webloc link shortcuts                       the linked page is read
      .txt / .md                                          title, ingredients and steps
      .pdf .docx .odt .doc .rtf, photos                   an entry that links back to the file
    Files are only read, never changed. Indexing again only adds new files.
  - Saved links or bookmarks: paste links, or export your bookmarks from the browser
    (Chrome/Edge: Bookmarks > Bookmark manager > ⋮ > Export. Firefox: Bookmarks > Manage >
    Import and Backup > Export to HTML) and pick the folders that hold recipes.
    Links already in the box are skipped.

RECIPE PAGE
  Photo gallery (recipe photos and photos from each time you cooked it), a link back to the
  source, ingredients, directions, your notes, and "Times I made it": each entry has the date,
  1–5 stars, notes and photos. The list page shows ratings and when you last made each one,
  with search, filters (favorites, made it, not made yet, tags) and sorting.

SHOPPING LIST (List tab)
  - On a recipe, pick the servings and tap "Add to shopping list". Amounts are scaled, and the
    same ingredient from several recipes is added together (1 cup + 2 tbsp flour = 1 1/8 cups),
    then grouped by aisle.
  - Add your own items at the top. Check items off as you shop. "Clear checked" when done.
  - Things you always have (salt, pepper, water…) start checked off. Edit them in Settings.

PROFILES (the name button at the top)
  Each person gets their own recipe box: recipes, pantry, shopping list, meal plan and settings
  (including their own Tasks.org list and meal calendar). Tap the name to switch, add a person,
  rename or recolor. Each device remembers which box it last opened.
  Your existing recipes are in the first box, "Main"; rename it to your name.
  To copy recipes into a new box: Settings > Download backup in one box, Restore backup in the other.
  Each box is its own database: /var/lib/recipe-box/recipes.db for Main, profile-<name>.db for the others.
  A deleted box's file is renamed .deleted-<date>, not erased.

MEAL PLAN (Plan tab)
  A week at a time (Sunday or Monday start, in Settings). Add a meal to any day: pick Breakfast,
  Lunch, Dinner or Snack, then a recipe (search, favorites first) or just a note like "Leftovers".
  On a recipe, "Plan" puts it on the next free dinner. Past meals have "I made this", which opens
  the cook log with that date filled in.
  "Add this week to the shopping list" adds every planned recipe, with servings added up when a
  recipe is planned more than once.
  Calendar: Settings > Meal plan > Find my calendars, then pick or create a Nextcloud calendar
  ("Meal plan"). Meals appear at the meal times you set (or as all-day entries) with the
  ingredients and a link back to the recipe. Changes are sent a few seconds after you make them.
  The calendar shows on your phone through the calendar sync you already use with Nextcloud
  (DAVx5 on Android, or a CalDAV account on iPhone: Settings > Calendar > Accounts > Add > Other).
  Only entries the app made are changed, so a shared calendar is safe.

PANTRY (Pantry tab)
  An inventory of what you have, grouped into Pantry, Fridge, Freezer, Spice rack and Household.
  - Scan a receipt: photograph it (long receipts in parts, top to bottom). The server reads the
    items, expands store abbreviations ("BNLS SKNLS CHKN BRST" -> Boneless skinless chicken breast),
    skips totals, tax and coupons, and guesses where each thing goes. You check the list, fix any
    names, untick what you don't want to track, and add. Things you already have are added to.
  - Photo of an item: the barcode is read and looked up on Open Food Facts (free food database),
    then UPCitemdb. No barcode: type the name or tap a word read from the label. The photo is kept.
  - Add by hand. Use − / + as you use things up; used-up items have a "To list" button.
    Set a use-by date to see "Use within 2 days" badges and the "Use soon" filter.
  - Recipes mark the ingredients you have ("✓ in pantry"). When you add a recipe to the shopping
    list, ingredients in the pantry start checked off. After shopping, "Put checked in pantry"
    moves what you bought into the pantry.
  Reading engines (the first one set up is used):
    VISION_MODEL in /etc/recipe-box.env   local vision model through Ollama, best on receipts
    ANTHROPIC_API_KEY                     Claude, best on receipts; photos are sent to Anthropic
    Tesseract (installed by install.sh)   on your server, any CPU, a few seconds; fine on flat,
                                          well-lit receipts, names may need a fix now and then
  After changing the file:  sudo systemctl restart recipe-box

TASKS.ORG GROCERY LIST
  Tasks.org syncs with Nextcloud task lists over CalDAV. The server keeps a Nextcloud list
  (e.g. "Grocery") matching the shopping list. Checking off an item in either app checks it off
  in the other; items you add in Tasks.org appear in the app; clearing removes them from both.

  1. In Nextcloud: Settings > Security > Devices & sessions > Create new app password.
     (Install the Nextcloud "Tasks" app too if you want to see the list in Nextcloud's web page.)
  2. On the server:  sudo nano /etc/recipe-box.env
        NEXTCLOUD_URL=https://your-nextcloud-address      (no /remote.php…)
        NEXTCLOUD_USER=your user name
        NEXTCLOUD_PASSWORD=the app password
     If Nextcloud uses a self-signed certificate, also set NEXTCLOUD_INSECURE=1.
     Then:  sudo systemctl restart recipe-box
  3. In the app: Settings > Grocery list in Tasks.org > Find my task lists > create "Grocery"
     (or pick an existing list).
  4. In Tasks.org on your phone: Settings > Synchronization > Add account > CalDAV
        URL:  https://your-nextcloud-address/remote.php/dav/calendars/your-user/
        user and an app password (a second one for the phone is fine)
     The Grocery list appears in Tasks.org's side menu. Already use DAVx⁵? Enable the list there instead.
  The app sends changes as soon as the list changes ("Sync automatically", on by default) and
  picks up Tasks.org changes when you open the List tab or tap "Sync with Tasks.org".
  Using Tasks.org's own cloud sync or another CalDAV server instead? Set CALDAV_URL (its
  calendar home URL), CALDAV_USER and CALDAV_PASSWORD in /etc/recipe-box.env.

  Test from the server:
    sudo bash -c 'set -a; . /etc/recipe-box.env; RECIPE_DB=/tmp/rb-test.db python3 /opt/recipe-box/server.py --lists'
    sudo bash -c 'set -a; . /etc/recipe-box.env; RECIPE_DB=/tmp/rb-test.db python3 /opt/recipe-box/server.py --scan /Recipes'
    python3 /opt/recipe-box/server.py --import https://www.example.com/some-recipe

EVERYDAY COMMANDS
  Status / logs:   systemctl status recipe-box      journalctl -u recipe-box -n 50
  Update the app:  cd ~/RecipeBox && git pull && sudo ./install.sh   (data is kept)
  Back up data:    include /var/lib/recipe-box in your server backups: recipes.db (recipes,
                   cook log, list) and photos/ (one .jpg per photo). Settings > Download backup
                   saves the recipes as one JSON file.
  Stop sharing:    sudo tailscale serve --https=8445 off
```

## Files

| File | What it does |
|---|---|
| `server.py` | Web server, sync, photos, imports, shopping list (Python standard library) |
| `recipeparse.py` | Reads recipes from web pages (JSON-LD / microdata), text and files |
| `groceries.py` | Parses ingredient lines, scales, combines and sorts them into aisles |
| `nextcloud.py` | WebDAV file listing and CalDAV task-list sync for Tasks.org |
| `indexer.py` | Background imports from a Nextcloud folder or a list of links |
| `pantry.py` | Pantry inventory: reads receipts and item photos, barcode lookups |
| `public/` | The web app (one HTML file, works offline) |
| `tests/` | `python3 -m unittest discover -s tests` (includes a fake Nextcloud) |
