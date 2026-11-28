import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import groceries  # noqa: E402
import indexer  # noqa: E402
import mockdav  # noqa: E402
import nextcloud  # noqa: E402
import pantry  # noqa: E402
import shutil  # noqa: E402
import base64  # noqa: E402
import recipeparse  # noqa: E402


class ParseRecipes(unittest.TestCase):
    def test_json_ld_graph_with_sections(self):
        r = recipeparse.parse_html(mockdav.RECIPE_PAGE, "https://www.example.com/recipes/chili")
        self.assertEqual(r["found"], "recipe")
        self.assertEqual(r["title"], "Weeknight Chili")
        self.assertEqual(r["description"], "A & good chili.")
        self.assertEqual(r["servings"], 4)
        self.assertEqual((r["prepMin"], r["cookMin"], r["totalMin"]), (15, 60, 75))
        self.assertEqual(r["instructions"][0], "Brown:")
        self.assertEqual(len(r["instructions"]), 4)
        self.assertEqual(r["imageUrls"], ["https://www.example.com/img/chili.png"])
        self.assertIn("Dinner", r["tags"])
        self.assertIn("comfort food", r["tags"])
        self.assertEqual(r["author"], "Pat Cook")
        self.assertEqual(r["site"], "example.com")

    def test_string_instructions(self):
        r = recipeparse.parse_html(mockdav.PANCAKE_PAGE, "https://x.org/p")
        self.assertEqual(r["instructions"], ["Whisk dry ingredients.", "Add wet ingredients.", "Cook on a hot griddle."])
        self.assertEqual(r["yieldText"], "8 pancakes")
        self.assertEqual(r["servings"], 8)

    def test_page_without_recipe(self):
        r = recipeparse.parse_html(mockdav.PLAIN_PAGE, "https://blog.example/story")
        self.assertEqual(r["found"], "link")
        self.assertEqual(r["title"], "My Blog Post")
        self.assertEqual(r["ingredients"], [])

    def test_microdata(self):
        page = """<div itemscope itemtype="http://schema.org/Recipe"><h1 itemprop="name">Salsa</h1>
        <ul><li itemprop="recipeIngredient">4 tomatoes</li><li itemprop="recipeIngredient">1 <b>jalapeño</b></li></ul>
        <div itemprop="recipeInstructions"><p>Chop.</p><p>Mix.</p></div></div>"""
        r = recipeparse.parse_html(page, "https://s.example/")
        self.assertEqual(r["ingredients"], ["4 tomatoes", "1 jalapeño"])
        self.assertEqual(r["instructions"], ["Chop.", "Mix."])
        self.assertEqual(r["title"], "Salsa")

    def test_text_recipe(self):
        r = recipeparse.from_text("Lemonade\n\nIngredients:\n- 1 cup sugar\n- 6 lemons\n\nDirections\n1. Juice lemons.\n2. Stir.\n\nNotes\nGreat cold.")
        self.assertEqual(r["title"], "Lemonade")
        self.assertEqual(r["ingredients"], ["1 cup sugar", "6 lemons"])
        self.assertEqual(r["instructions"], ["Juice lemons.", "Stir."])
        self.assertEqual(r["notes"], "Great cold.")

    def test_durations(self):
        self.assertEqual(recipeparse.minutes("PT1H30M"), 90)
        self.assertEqual(recipeparse.minutes("P0DT0H20M"), 20)
        self.assertEqual(recipeparse.minutes("45 minutes"), 45)
        self.assertIsNone(recipeparse.minutes("soon"))
        self.assertIsNone(recipeparse.minutes(None))

    def test_shortcuts_and_filenames(self):
        self.assertEqual(recipeparse.url_from_shortcut("[InternetShortcut]\nURL=https://a.b/c\n"), "https://a.b/c")
        self.assertEqual(recipeparse.url_from_shortcut("<plist><dict><key>URL</key><string>https://a.b/d</string></dict></plist>"), "https://a.b/d")
        self.assertEqual(recipeparse.title_from_filename("aunt-mays_apple-pie.pdf"), "Aunt mays apple pie")


class Groceries(unittest.TestCase):
    def p(self, s):
        x = groceries.parse(s)
        return (x["qty"], x["unit"], x["name"])

    def test_parse(self):
        self.assertEqual(self.p("1 1/2 cups all-purpose flour, sifted"), (1.5, "cup", "all-purpose flour"))
        self.assertEqual(self.p("½ tsp kosher salt"), (0.5, "tsp", "kosher salt"))
        self.assertEqual(self.p("2 garlic cloves"), (2, "clove", "garlic"))
        self.assertEqual(self.p("a pinch of nutmeg"), (1, "pinch", "nutmeg"))
        self.assertEqual(self.p("1 (8 oz) cream cheese"), (8, "oz", "cream cheese"))
        self.assertEqual(self.p("Salt and pepper, to taste")[0], None)
        x = groceries.parse("2-3 tbsp olive oil")
        self.assertEqual((x["qty"], x["qty2"]), (2, 3))
        x = groceries.parse("2 (14.5 oz) cans diced tomatoes")
        self.assertEqual((x["qty"], x["unit"]), (2, "can"))
        self.assertIn("oz each", x["note"])

    def test_combine_and_convert(self):
        items = groceries.combine([(groceries.parse(l), t) for l, t in [
            ("1 cup flour", "A"), ("2 tbsp flour", "B"), ("1 onion", "A"), ("2 onions, chopped", "B"),
            ("3 cloves garlic", "A"), ("2 garlic cloves", "B"), ("8 oz cheddar", "A"), ("1 lb cheddar cheese", "B")]])
        texts = {i["key"]: i for i in items}
        self.assertEqual(texts["flour|vol"]["text"], "1 1/8 cups flour")
        self.assertEqual(texts["flour|vol"]["from"], ["A", "B"])
        self.assertEqual(texts["onion|each"]["text"], "3 onions")
        self.assertEqual(texts["garlic|clove"]["text"], "5 cloves garlic")
        self.assertEqual(texts["cheddar|wt"]["text"], "1 1/2 lb cheddar")
        self.assertEqual(texts["onion|each"]["aisle"], "Produce")

    def test_aisles(self):
        self.assertEqual(groceries.aisle("chicken broth"), "Pantry")
        self.assertEqual(groceries.aisle("chicken thighs"), "Meat & seafood")
        self.assertEqual(groceries.aisle("red bell pepper"), "Produce")
        self.assertEqual(groceries.aisle("black pepper"), "Spices")
        self.assertEqual(groceries.aisle("peanut butter"), "Pantry")
        self.assertEqual(groceries.aisle("coconut milk"), "Pantry")
        self.assertEqual(groceries.aisle("tomatoes", "can"), "Pantry")

    def test_rebuild_keeps_state_and_queues_removals(self):
        recipes = [{"id": "r-1", "title": "Chili", "servings": 4, "ingredients": ["1 lb ground beef", "1 onion", "1 tsp salt", "For serving:"]},
                   {"id": "r-2", "title": "Tacos", "servings": 2, "ingredients": ["1/2 lb ground beef", "8 tortillas"]}]
        shop = {"id": "shopping", "recipes": [{"id": "r-1", "servings": 8}, {"id": "r-2", "servings": 2}], "extra": [{"text": "2 lemons"}]}
        groceries.rebuild(shop, recipes, ["salt"])
        by = {i["key"]: i for i in shop["items"]}
        self.assertEqual(by["ground beef|wt"]["text"], "2 1/2 lb ground beef")  # 1 lb doubled + 1/2 lb
        self.assertTrue(by["salt|vol"]["checked"])  # staple
        self.assertFalse(by["lemon|each"]["checked"])
        self.assertNotIn("for serving|each", by)
        by["onion|each"]["checked"] = True
        by["tortilla|each"]["uid"] = "u-1"
        shop["recipes"] = [{"id": "r-1", "servings": 8}]
        groceries.rebuild(shop, recipes, ["salt"])
        by = {i["key"]: i for i in shop["items"]}
        self.assertTrue(by["onion|each"]["checked"])
        self.assertNotIn("tortilla|each", by)
        self.assertEqual(shop["removed"], [{"uid": "u-1", "href": None}])
        self.assertEqual(by["ground beef|wt"]["text"], "2 lb ground beef")

    def test_clear_checked_then_add_again(self):
        recipes = [{"id": "r-1", "title": "Toast", "servings": 1, "ingredients": ["2 slices bread", "1 tbsp butter"]}]
        shop = {"id": "shopping", "recipes": [{"id": "r-1"}]}
        groceries.rebuild(shop, recipes)
        for i in shop["items"]:
            if i["key"] == "bread|slice":
                i["checked"], i["uid"] = True, "u-b"
        groceries.clear_checked(shop)
        groceries.rebuild(shop, recipes)
        self.assertEqual([i["key"] for i in shop["items"]], ["butter|vol"])
        self.assertEqual(shop["removed"][-1]["uid"], "u-b")
        shop["done"] = [k for k in shop["done"] if k not in groceries.recipe_keys(recipes[0])]
        groceries.rebuild(shop, recipes)
        self.assertEqual(len(shop["items"]), 2)


class TaskSync(unittest.TestCase):
    def setUp(self):
        self.store = mockdav.Store()
        self.srv, self.url = mockdav.start(self.store)
        self.client = nextcloud.Client(self.url, mockdav.USER, mockdav.PASSWORD)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_vtodo_roundtrip(self):
        ics = nextcloud.build_vtodo("u1", "2 cups flour, sifted; fine", "For: Bread\nline two " + "x" * 120, ["Baking"], True)
        self.assertTrue(all(len(l.encode()) <= 75 for l in ics.split("\r\n")))
        t = nextcloud.parse_vtodo(ics)
        self.assertEqual(t["summary"], "2 cups flour, sifted; fine")
        self.assertTrue(t["description"].startswith("For: Bread\nline two"))
        self.assertEqual(t["categories"], ["Baking"])
        self.assertTrue(t["completed"])

    def test_lists_and_create(self):
        self.assertEqual(self.client.task_lists(), [])
        l = self.client.create_list("Grocery")
        self.assertEqual(l["href"], "/remote.php/dav/calendars/sam/grocery/")
        names = [x["name"] for x in self.client.task_lists()]
        self.assertEqual(names, ["Grocery"])  # the Personal calendar has no tasks, so it isn't offered
        with self.assertRaises(nextcloud.DavError):
            nextcloud.Client(self.url, "sam", "wrong").task_lists()

    def test_two_way_sync(self):
        lst = self.client.create_list("Grocery")
        url = self.client.absolute(lst["href"])
        recipes = [{"id": "r-1", "title": "Chili", "servings": 4, "ingredients": ["1 lb ground beef", "1 onion", "1 tsp salt"]}]
        shop = {"id": "shopping", "recipes": [{"id": "r-1"}]}
        groceries.rebuild(shop, recipes, ["salt"])
        s = nextcloud.sync_shopping(shop, self.client, url, aisle_of=groceries.aisle)
        self.assertEqual(s["created"], 2)  # salt starts checked (on hand), so it isn't sent
        items = self.store.lists["grocery"]["items"]
        self.assertEqual(len(items), 2)
        self.assertTrue(any("CATEGORIES:Meat & seafood" in ics for _, ics in items.values()))
        # check off the onion in Tasks.org
        onion = next(i for i in shop["items"] if i["key"] == "onion|each")
        name = onion["href"].rsplit("/", 1)[-1]
        etag, ics = items[name]
        later = int(time.time() * 1000) + 60000
        items[name] = ('"e-remote"', nextcloud.build_vtodo(onion["uid"], "1 onion", "", [], True, modified=later))
        s = nextcloud.sync_shopping(shop, self.client, url)
        self.assertEqual(s["checked"], 1)
        self.assertTrue(onion["checked"])
        # uncheck in the app later than that -> pushed back as not done
        onion["checked"], onion["changed"] = False, later + 60000
        s = nextcloud.sync_shopping(shop, self.client, url)
        self.assertEqual(s["updated"], 1)
        self.assertFalse(nextcloud.parse_vtodo(items[name][1])["completed"])
        # a task added in Tasks.org joins the list; a task deleted there is checked off here
        items["milk.ics"] = ('"e-m"', nextcloud.build_vtodo("milk-1", "Milk", "", ["Dairy & eggs"]))
        beef = next(i for i in shop["items"] if i["key"] == "ground beef|wt")
        del items[beef["href"].rsplit("/", 1)[-1]]
        s = nextcloud.sync_shopping(shop, self.client, url, aisle_of=groceries.aisle)
        self.assertEqual(s["imported"], 1)
        self.assertTrue(beef["checked"])
        milk = next(i for i in shop["items"] if i.get("fromTasks"))
        self.assertEqual((milk["text"], milk["aisle"]), ("Milk", "Dairy & eggs"))
        # nothing changed -> nothing written
        before = len(self.store.log)
        nextcloud.sync_shopping(shop, self.client, url)
        self.assertEqual(len(self.store.log), before)
        # clearing the list deletes what the app put there, and the imported milk
        groceries.clear_all(shop)
        s = nextcloud.sync_shopping(shop, self.client, url)
        self.assertEqual(len(items), 0)


class Index(unittest.TestCase):
    def setUp(self):
        self.store = mockdav.Store()
        self.srv, self.url = mockdav.start(self.store)
        mockdav.seed_demo(self.store, self.url)
        self.client = nextcloud.Client(self.url, mockdav.USER, mockdav.PASSWORD)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_scan_folder(self):
        saved = []
        job = indexer.Job("nextcloud")
        indexer.scan_folder(self.client, "/Recipes", set(), set(), lambda r, p, o: saved.append((r, p, o)), job)
        self.assertEqual(job.failed, 0, job.messages)
        by = {r["title"]: (r, p, o) for r, p, o in saved}
        self.assertEqual(set(by), {"Grandma's Banana Bread", "Tomato Soup", "Thanksgiving stuffing", "Weeknight Chili", "Fluffy Pancakes", "Aunt mays pie"})
        bread, photos, origin = by["Grandma's Banana Bread"]
        self.assertEqual(len(bread["ingredients"]), 8)
        self.assertEqual(len(photos), 1)
        self.assertEqual(origin["path"], "/Recipes/Grandma's Banana Bread")
        self.assertTrue(bread["sourceUrl"].startswith(self.url + "/f/"))
        soup = by["Tomato Soup"][0]
        self.assertEqual(soup["ingredients"][0], "2 tbsp butter")
        self.assertEqual(len(soup["instructions"]), 3)
        self.assertEqual(by["Thanksgiving stuffing"][0]["sourceKind"], "file")
        self.assertEqual(by["Fluffy Pancakes"][0]["sourceUrl"], self.url + "/recipes/pancakes")
        self.assertEqual(len(by["Aunt mays pie"][1]), 1)
        # second run adds nothing
        job2 = indexer.Job("nextcloud")
        paths = {o["path"] for _, _, o in saved}
        urls = {indexer.norm_url(r.get("sourceUrl")) for r, _, _ in saved if r.get("sourceKind") != "file"}
        more = []
        indexer.scan_folder(self.client, "/Recipes", paths, urls, lambda *a: more.append(a), job2)
        self.assertEqual(more, [])

    def test_links(self):
        saved = []
        job = indexer.Job("links")
        urls = [self.url + "/recipes/chili", self.url + "/recipes/chili#top", self.url + "/blog/story", self.url + "/gone"]
        indexer.import_links(urls, set(), lambda r, p, o: saved.append((r, p)), job, pause=0)
        self.assertEqual(job.total, 3)
        self.assertEqual(job.added, 3)
        chili = saved[0]
        self.assertEqual(chili[0]["title"], "Weeknight Chili")
        self.assertEqual(len(chili[1]), 1)  # photo converted from PNG
        self.assertEqual(chili[1][0][:2], b"\xff\xd8")
        self.assertEqual(saved[2][0]["found"], "link")  # 404 kept as a link


class Pantry(unittest.TestCase):
    RECEIPT = """KROGER
11/26/26
GV WHL MLK GAL 007874235186 F 3.48
BANANAS 000000004011 F
2.31 lb @ 0.59 /lb 1.36 N
BNLS SKNLS CHKN BRST 0022222200000 F 9.87
KRO BLK BNS 15OZ 001111 F 1.25
KRO BLK BNS 15OZ 001111 F 1.25
PPR TWL 6PK 003700074 X 12.97
COUPON DISC 1.00-
SUBTOTAL 31.43
TAX 0.91
TOTAL 32.34
VISA TEND 32.34"""

    def test_receipt_text(self):
        r = pantry.parse_receipt_text(self.RECEIPT)
        self.assertEqual((r["store"], r["date"]), ("Kroger", "2026-11-26"))
        got = [(i["name"], i["qty"], i["unit"], i["size"]) for i in r["items"]]
        self.assertEqual(got, [("Whole milk", 1, "", "1 gallon"), ("Bananas", 2.31, "lb", ""),
                               ("Boneless skinless chicken breast", 1, "", ""), ("Black beans", 2, "", "15 oz"),
                               ("Paper towels", 1, "", "6 pack")])
        self.assertEqual([pantry.location_for(i["name"]) for i in r["items"]], ["Fridge", "Pantry", "Fridge", "Pantry", "Household"])

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract not installed")
    def test_receipt_photo(self):
        with open(os.path.join(HERE, "receipt.jpg"), "rb") as f:
            r = pantry.read_receipt([base64.b64encode(f.read()).decode()])
        names = [i["name"] for i in r["items"]]
        self.assertEqual(names, ["Whole milk", "Bananas", "Boneless skinless chicken breast", "Black beans", "Paper towels",
                                 "Eggs large", "Shredded cheddar cheese"])
        self.assertEqual(r["date"], "2026-11-26")

    def test_inventory_merge(self):
        stock = [pantry.new_item({"name": "Black beans", "qty": 1, "barcode": "0001"})]
        changed, merged = pantry.add_to_inventory(stock, [{"name": "black beans", "qty": 2}, {"name": "Milk", "qty": 1},
                                                          {"name": "Something else", "barcode": "0001"}])
        self.assertEqual(merged, 2)
        beans = next(x for x in changed if x["id"] == stock[0]["id"])
        self.assertEqual(beans["qty"], 4)
        milk = next(x for x in changed if x["name"] == "Milk")
        self.assertEqual(milk["location"], "Fridge")
        have = pantry.on_hand({x["id"]: x for x in stock + changed}.values())
        self.assertEqual(pantry.pantry_match("black bean|each", have), 4)
        self.assertEqual(pantry.pantry_match("bean|each", have), 4)
        self.assertEqual(pantry.pantry_match("flour|vol", have), 0)

    def test_barcode_lookup(self):
        calls = []

        def fake(url, timeout=12):
            calls.append(url)
            if "openfoodfacts" in url:
                return {"status": 1, "product": {"product_name": "Bush's Black Beans", "brands": "Bush's", "quantity": "15 oz",
                                                 "categories_tags": ["en:canned-foods", "en:black-beans"]}}
            return {}
        old = pantry._get_json
        pantry._get_json = fake
        try:
            r = pantry.read_item([], "0039400016090")
            self.assertEqual((r["name"], r["brand"], r["size"], r["location"]), ("Black Beans", "Bush's", "15 oz", "Pantry"))
            pantry.read_item([], "0039400016090")
            self.assertEqual(len(calls), 1)  # cached
        finally:
            pantry._get_json = old

    def test_shopping_uses_pantry(self):
        recipes = [{"id": "r-1", "title": "Beans", "servings": 2, "ingredients": ["1 can black beans", "1 onion"]}]
        shop = {"id": "shopping", "recipes": [{"id": "r-1"}]}
        have = pantry.on_hand([pantry.new_item({"name": "Black beans", "qty": 2})])
        groceries.rebuild(shop, recipes, in_pantry=lambda k: pantry.pantry_match(k, have))
        by = {i["key"]: i for i in shop["items"]}
        self.assertTrue(by["black bean|can"]["checked"])
        self.assertEqual(by["black bean|can"]["inPantry"], 2)
        self.assertFalse(by["onion|each"]["checked"])


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = mockdav.Store()
        cls.dav, cls.url = mockdav.start(cls.store)
        mockdav.seed_demo(cls.store, cls.url)
        cls.tmp = tempfile.mkdtemp()
        port = 18790 + os.getpid() % 500
        env = dict(os.environ, PORT=str(port), RECIPE_DB=os.path.join(cls.tmp, "r.db"), NEXTCLOUD_URL=cls.url,
                   NEXTCLOUD_USER=mockdav.USER, NEXTCLOUD_PASSWORD=mockdav.PASSWORD)
        cls.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cls.base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                urllib.request.urlopen(cls.base + "/api/state", timeout=1)
                break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.dav.shutdown()
        cls.dav.server_close()
        cls.proc.stdout.close()

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"content-type": "application/json"}, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            return {"status": e.code, **json.load(e)}

    def wait_job(self):
        for _ in range(100):
            j = self.call("/api/job")["job"]
            if not j["running"]:
                return j
            time.sleep(0.1)
        self.fail("job did not finish")

    def test_flow(self):
        st = self.call("/api/state")
        self.assertTrue(st["nextcloud"]["files"] and st["nextcloud"]["tasks"])
        # import from a link, then save it from the "device"
        imp = self.call("/api/import/url", {"url": self.url + "/recipes/chili"})
        self.assertEqual(imp["recipe"]["title"], "Weeknight Chili")
        ph = self.call("/api/photo-from-url", {"url": imp["recipe"]["imageUrls"][0]})
        self.assertTrue(ph["id"].startswith("p-"))
        rec = {"id": "r-chili1", "title": "Weeknight Chili", "servings": 4, "ingredients": imp["recipe"]["ingredients"],
               "sourceUrl": imp["recipe"]["sourceUrl"], "photos": [ph["id"]], "updatedAt": time.time() * 1000,
               "cooks": [{"id": "c-1", "date": "2026-11-20", "rating": 5, "notes": "Great", "photos": []}]}
        st = self.call("/api/sync", {"records": [rec]})
        self.assertEqual([r["title"] for r in st["recipes"]], ["Weeknight Chili"])
        self.assertEqual(self.call("/api/import/url", {"url": self.url + "/recipes/chili"})["duplicate"], "r-chili1")
        with urllib.request.urlopen(self.base + "/api/photos/" + ph["id"]) as r:
            self.assertEqual(r.read(2), b"\xff\xd8")
        # index the Nextcloud folder; the chili shortcut is recognised as already saved
        self.call("/api/index/nextcloud", {"folder": "/Recipes"})
        j = self.wait_job()
        self.assertEqual(j["added"], 5, j)
        self.assertEqual(self.call("/api/index/nextcloud", {"folder": "/Recipes"})["job"]["kind"], "nextcloud")
        self.assertEqual(self.wait_job()["added"], 0)
        # grocery list in Tasks.org
        lst = self.call("/api/tasks/lists", {"name": "Grocery"})["list"]
        settings = {"id": "settings", "tasksList": lst["href"], "tasksListName": "Grocery", "updatedAt": time.time() * 1000}
        self.call("/api/sync", {"records": [settings]})
        st = self.call("/api/shopping", {"op": "add", "recipe": "r-chili1", "servings": 8})
        self.assertIsNone(st.get("tasksError"))
        items = st["shopping"]["items"]
        beef = next(i for i in items if i["key"] == "ground beef|wt")
        self.assertEqual(beef["text"], "2 lb ground beef")
        self.assertTrue(beef.get("uid"))
        self.assertEqual(len(self.store.lists["grocery"]["items"]), sum(1 for i in items if not i["checked"]))
        # a device with an old copy (no task ids) checks the beef: the server keeps the task ids
        stale = json.loads(json.dumps(st["shopping"]))
        for i in stale["items"]:
            i.pop("uid", None)
            i.pop("href", None)
            if i["key"] == "ground beef|wt":
                i["checked"], i["changed"] = True, time.time() * 1000 + 5000
        stale["updatedAt"] = time.time() * 1000 + 5000
        st = self.call("/api/sync", {"records": [stale]})
        beef = next(i for i in st["shopping"]["items"] if i["key"] == "ground beef|wt")
        self.assertTrue(beef["checked"] and beef.get("uid"))
        st = self.call("/api/tasks/sync", {})
        self.assertEqual(st["tasks"]["updated"], 1)
        st = self.call("/api/shopping", {"op": "clear-all"})
        self.assertEqual(st["shopping"]["items"], [])
        self.assertEqual(self.store.lists["grocery"]["items"], {})
        # pantry: a receipt's items go in, the list skips what's on hand, bought items move in
        st = self.call("/api/pantry/add", {"items": [{"name": "Ground beef", "qty": 1, "unit": "lb"}, {"name": "Onions", "qty": 3}],
                                           "store": "Kroger", "date": "2026-11-26"})
        self.assertEqual(st["added"], 2)
        self.assertEqual({i["name"]: i["location"] for i in st["pantry"]}, {"Ground beef": "Fridge", "Onions": "Pantry"})
        self.assertEqual(self.call("/api/pantry/match?recipe=r-chili1")["have"][:2], [1, 3])
        st = self.call("/api/shopping", {"op": "add", "recipe": "r-chili1", "servings": 4})
        by = {i["key"]: i for i in st["shopping"]["items"]}
        self.assertTrue(by["onion|each"]["checked"] and by["onion|each"]["inPantry"] == 3)
        garlic = by["garlic|clove"]
        garlic["checked"], garlic["changed"] = True, time.time() * 1000 + 9000
        self.call("/api/sync", {"records": [st["shopping"]]})
        st = self.call("/api/shopping", {"op": "to-pantry"})
        self.assertEqual(st["moved"], 1)
        self.assertIn("Garlic", [i["name"] for i in st["pantry"]])
        self.assertNotIn("garlic|clove", [i["key"] for i in st["shopping"]["items"]])
        if shutil.which("tesseract"):
            with open(os.path.join(HERE, "receipt.jpg"), "rb") as f:
                r = self.call("/api/pantry/receipt", {"images": [base64.b64encode(f.read()).decode()]})
            self.assertEqual(len(r["items"]), 7)
            self.assertEqual(r["items"][0]["location"], "Fridge")
        # backup
        with urllib.request.urlopen(self.base + "/api/export") as r:
            b = json.load(r)
        self.assertEqual(b["app"], "recipe-box")
        self.assertGreaterEqual(len([x for x in b["records"] if x["id"].startswith("r-")]), 6)


class ProfilesAndMeals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = mockdav.Store()
        cls.dav, cls.url = mockdav.start(cls.store)
        cls.tmp = tempfile.mkdtemp()
        port = 19300 + os.getpid() % 500
        env = dict(os.environ, PORT=str(port), RECIPE_DB=os.path.join(cls.tmp, "recipes.db"), NEXTCLOUD_URL=cls.url,
                   NEXTCLOUD_USER=mockdav.USER, NEXTCLOUD_PASSWORD=mockdav.PASSWORD)
        cls.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cls.base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                urllib.request.urlopen(cls.base + "/api/state", timeout=1)
                break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.proc.stdout.close()
        cls.dav.shutdown()
        cls.dav.server_close()

    def call(self, path, body=None, profile="main"):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"content-type": "application/json", "X-Profile": profile}, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            return {"status": e.code, **json.load(e)}

    def test_profiles_are_separate(self):
        now = time.time() * 1000
        self.call("/api/sync", {"records": [{"id": "r-a", "title": "Main's soup", "updatedAt": now}]})
        prof = self.call("/api/profiles", {"op": "create", "name": "Sarah"})["profile"]
        self.assertEqual(prof["id"], "sarah")
        self.assertEqual(self.call("/api/profiles", {"op": "create", "name": "sarah"})["status"], 400)
        st = self.call("/api/state", profile="sarah")
        self.assertEqual(st["recipes"], [])
        self.assertEqual([p["name"] for p in st["profiles"]], ["Main", "Sarah"])
        self.call("/api/sync", {"records": [{"id": "r-b", "title": "Sarah's salad", "updatedAt": now}]}, profile="sarah")
        self.assertNotIn("Sarah's salad", [r["title"] for r in self.call("/api/state")["recipes"]])
        self.assertIn("Main's soup", [r["title"] for r in self.call("/api/state")["recipes"]])
        self.assertEqual([r["title"] for r in self.call("/api/state", profile="sarah")["recipes"]], ["Sarah's salad"])
        self.call("/api/profiles", {"op": "rename", "id": "main", "name": "Patrick", "color": "#2f5d8a"})
        self.assertEqual(self.call("/api/profiles")["profiles"][0], {"id": "main", "name": "Patrick", "color": "#2f5d8a"})
        self.assertEqual(self.call("/api/state", profile="nobody")["status"], 404)
        tmp = self.call("/api/profiles", {"op": "create", "name": "Guest"})["profile"]
        self.call("/api/sync", {"records": [{"id": "r-c", "title": "x", "updatedAt": now}]}, profile=tmp["id"])
        self.call("/api/profiles", {"op": "delete", "id": tmp["id"]})
        self.assertTrue(self.call("/api/state", profile=tmp["id"]).get("profileGone"))
        self.assertTrue(any(".deleted-" in f for f in os.listdir(self.tmp)))

    def test_meal_plan_calendar_and_week_list(self):
        now = time.time() * 1000
        recipe = {"id": "r-chili", "title": "Chili", "servings": 4, "totalMin": 75, "sourceUrl": "https://x.example/chili",
                  "ingredients": ["1 lb ground beef", "1 onion"], "updatedAt": now}
        cal = self.call("/api/tasks/lists", {"name": "Meal plan", "kind": "events"}, profile="main")["list"]
        self.assertEqual([l["name"] for l in self.call("/api/tasks/lists?kind=events")["lists"]], ["Personal", "Meal plan"])
        settings = {"id": "settings", "mealCalendar": cal["href"], "mealCalendarName": "Meal plan", "appUrl": "https://box.example/",
                    "mealTimes": {"Dinner": "18:30"}, "updatedAt": now}
        meals = [{"id": "m-1", "date": "2026-11-30", "slot": "Dinner", "recipe": "r-chili", "servings": 6, "updatedAt": now},
                 {"id": "m-2", "date": "2026-12-01", "slot": "Lunch", "text": "Leftovers", "updatedAt": now},
                 {"id": "m-3", "date": "2026-12-02", "slot": "Dinner", "recipe": "r-chili", "updatedAt": now}]
        self.call("/api/sync", {"records": [recipe, settings] + meals})
        st = self.call("/api/meals/sync", {})
        self.assertEqual(st["meals_sync"], {"written": 3, "deleted": 0})
        events = self.store.lists["meal-plan"]["items"]
        self.assertEqual(len(events), 3)
        chili = events["recipebox-meal-m-1.ics"][1]
        self.assertIn("SUMMARY:Dinner: Chili", chili)
        self.assertIn("DTSTART:20261130T183000", chili)
        self.assertIn("DTEND:20261130T194500", chili)
        self.assertIn("Serves 6", chili.replace("\r\n ", ""))
        self.assertIn("https://box.example/#r-r-chili", chili.replace("\r\n ", ""))
        self.assertIn("SUMMARY:Lunch: Leftovers", events["recipebox-meal-m-2.ics"][1])
        # nothing changed: nothing written; a removed meal is deleted from the calendar
        before = len(self.store.log)
        self.assertEqual(self.call("/api/meals/sync", {})["meals_sync"], {"written": 0, "deleted": 0})
        self.assertEqual(len(self.store.log), before)
        self.call("/api/sync", {"records": [{"id": "m-2", "deleted": True, "updatedAt": now + 1000}]})
        self.assertEqual(self.call("/api/meals/sync", {})["meals_sync"], {"written": 0, "deleted": 1})
        # all-day setting rewrites the events
        self.call("/api/sync", {"records": [{**settings, "mealAllDay": True, "updatedAt": now + 2000}]})
        self.assertEqual(self.call("/api/meals/sync", {})["meals_sync"]["written"], 2)
        self.assertIn("DTSTART;VALUE=DATE:20261130", self.store.lists["meal-plan"]["items"]["recipebox-meal-m-1.ics"][1])
        # changes sent automatically a few seconds after a sync
        self.call("/api/sync", {"records": [{"id": "m-4", "date": "2026-12-03", "slot": "Breakfast", "text": "Pancakes", "updatedAt": now + 3000}]})
        for _ in range(60):
            if "recipebox-meal-m-4.ics" in self.store.lists["meal-plan"]["items"]:
                break
            time.sleep(0.1)
        self.assertIn("recipebox-meal-m-4.ics", self.store.lists["meal-plan"]["items"])
        # the week's recipes go to the shopping list with planned servings added up (6 + 4)
        st = self.call("/api/shopping", {"op": "add-many", "entries": [{"recipe": "r-chili", "servings": 10}]})
        beef = next(i for i in st["shopping"]["items"] if i["key"] == "ground beef|wt")
        self.assertEqual(beef["text"], "2 1/2 lb ground beef")
        # another profile has its own calendar setting and plan
        self.assertEqual(self.call("/api/state", profile="main")["meals"][0]["id"][:2], "m-")


if __name__ == "__main__":
    unittest.main()
