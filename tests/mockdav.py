"""A small stand-in for Nextcloud (files over WebDAV, task lists over CalDAV) and for recipe websites, for tests."""
import base64
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USER, PASSWORD = "sam", "app-pass"

RECIPE_PAGE = """<!doctype html><html><head><title>Best Chili | Example Kitchen</title>
<meta property="og:image" content="/img/chili.png">
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"WebPage","name":"x"},
{"@type":["Recipe"],"name":"Weeknight Chili","description":"A &amp; good chili.","image":[{"@type":"ImageObject","url":"/img/chili.png"}],
"recipeYield":["4","4 servings"],"prepTime":"PT15M","cookTime":"PT1H","totalTime":"PT1H15M","recipeCategory":"Dinner","keywords":"beef, chili, comfort food",
"author":{"@type":"Person","name":"Pat Cook"},
"recipeIngredient":["1 lb ground beef","1 large onion, chopped","3 cloves garlic, minced","2 (14.5 oz) cans diced tomatoes","2 tbsp chili powder","1 tsp kosher salt"],
"recipeInstructions":[{"@type":"HowToSection","name":"Brown","itemListElement":[{"@type":"HowToStep","text":"Brown the beef with the onion."}]},
{"@type":"HowToStep","text":"Add garlic and chili powder; cook 1 minute."},{"@type":"HowToStep","text":"Add tomatoes and simmer 45 minutes."}]}]}</script>
</head><body><h1>Weeknight Chili</h1></body></html>"""

PANCAKE_PAGE = """<html><head><title>Pancakes</title><script type="application/ld+json">
{"@type":"Recipe","name":"Fluffy Pancakes","recipeYield":"8 pancakes","recipeIngredient":["1 1/2 cups flour","2 tbsp sugar","1 1/4 cups milk","1 large egg","3 tablespoons butter, melted","1/2 tsp salt"],
"recipeInstructions":"Whisk dry ingredients.\\nAdd wet ingredients.\\nCook on a hot griddle."}</script></head><body></body></html>"""

PLAIN_PAGE = "<html><head><title>My Blog Post</title><meta property='og:description' content='Just a story'></head><body>No recipe here.</body></html>"


def png():
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 80, 40)).save(b, "PNG")
    return b.getvalue()


class Store:
    def __init__(self):
        self.files = {}      # "/Recipes/a.txt" -> bytes ; folders implied
        self.lists = {}      # "grocery" -> {"name":..., "items": {name.ics: (etag, ics)}}
        self.etag = 0
        self.log = []

    def next_etag(self):
        self.etag += 1
        return f'"e{self.etag}"'


def make(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def auth_ok(self):
            want = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            return self.headers.get("Authorization") == want

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""

        def reply(self, code, data=b"", ctype="application/xml; charset=utf-8", headers=None):
            if isinstance(data, str):
                data = data.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        # ---- web pages
        def do_GET(self):
            p = urllib.parse.urlparse(self.path).path
            if p == "/recipes/chili":
                return self.reply(200, RECIPE_PAGE, "text/html; charset=utf-8")
            if p == "/recipes/pancakes":
                return self.reply(200, PANCAKE_PAGE, "text/html")
            if p == "/blog/story":
                return self.reply(200, PLAIN_PAGE, "text/html")
            if p == "/img/chili.png":
                return self.reply(200, png(), "image/png")
            if p == "/gone":
                return self.reply(404, "nope", "text/plain")
            if not self.auth_ok():
                return self.reply(401, "", headers={"WWW-Authenticate": 'Basic realm="x"'})
            m = re.match(r"^/remote\.php/dav/files/sam(/.*)$", urllib.parse.unquote(p))
            if m and m.group(1) in store.files:
                return self.reply(200, store.files[m.group(1)], "application/octet-stream")
            return self.reply(404, "")

        def do_PROPFIND(self):
            if not self.auth_ok():
                return self.reply(401, "")
            self.body()
            p = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            m = re.match(r"^/remote\.php/dav/files/sam(/.*)?$", p)
            if m:
                folder = "/" + (m.group(1) or "/").strip("/")
                folder = folder.rstrip("/") or "/"
                kids = {}
                prefix = "" if folder == "/" else folder
                exists = folder == "/" or any(f.startswith(prefix + "/") for f in store.files)
                if not exists:
                    return self.reply(404, "")
                for f in store.files:
                    if f.startswith(prefix + "/"):
                        rest = f[len(prefix) + 1:]
                        name = rest.split("/", 1)[0]
                        kids[name] = "/" in rest
                out = [self._resp(f"/remote.php/dav/files/sam{prefix}/", True, 0, 1)]
                for i, (name, is_dir) in enumerate(sorted(kids.items())):
                    full = f"{prefix}/{name}"
                    size = 0 if is_dir else len(store.files[full])
                    out.append(self._resp(f"/remote.php/dav/files/sam{urllib.parse.quote(full)}{'/' if is_dir else ''}", is_dir, size, 100 + i))
                return self.reply(207, self._ms(out))
            if p.rstrip("/") == "/remote.php/dav/calendars/sam":
                out = [f"<d:response><d:href>/remote.php/dav/calendars/sam/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"]
                out.append("<d:response><d:href>/remote.php/dav/calendars/sam/personal/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/><cal:calendar/></d:resourcetype>"
                           "<d:displayname>Personal</d:displayname><cal:supported-calendar-component-set><cal:comp name=\"VEVENT\"/></cal:supported-calendar-component-set></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")
                for slug, l in store.lists.items():
                    out.append(f"<d:response><d:href>/remote.php/dav/calendars/sam/{slug}/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/><cal:calendar/></d:resourcetype>"
                               f"<d:displayname>{l['name']}</d:displayname><cal:supported-calendar-component-set><cal:comp name=\"{l.get('comp', 'VTODO')}\"/></cal:supported-calendar-component-set></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")
                return self.reply(207, self._ms(out))
            return self.reply(404, "")

        def _resp(self, href, is_dir, size, fileid):
            rt = "<d:collection/>" if is_dir else ""
            return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:resourcetype>{rt}</d:resourcetype>"
                    f"<d:getcontentlength>{size}</d:getcontentlength><oc:fileid>{fileid}</oc:fileid><d:getetag>\"x{fileid}\"</d:getetag></d:prop>"
                    "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")

        def _ms(self, parts):
            return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" xmlns:cal="urn:ietf:params:xml:ns:caldav">'
                    + "".join(parts) + "</d:multistatus>")

        def _list(self):
            m = re.match(r"^/remote\.php/dav/calendars/sam/([^/]+)/?([^/]*)$", urllib.parse.unquote(urllib.parse.urlparse(self.path).path))
            return (m.group(1), m.group(2)) if m else (None, None)

        def do_MKCALENDAR(self):
            if not self.auth_ok():
                return self.reply(401, "")
            b = self.body().decode()
            slug, _ = self._list()
            if slug in store.lists:
                return self.reply(405, "")
            name = re.search(r"<d:displayname>(.*?)</d:displayname>", b).group(1)
            comp = re.search(r'comp name="(\w+)"', b).group(1)
            store.lists[slug] = {"name": name, "items": {}, "comp": comp}
            return self.reply(201, "")

        def do_REPORT(self):
            if not self.auth_ok():
                return self.reply(401, "")
            self.body()
            slug, _ = self._list()
            if slug not in store.lists:
                return self.reply(404, "")
            out = []
            for name, (etag, ics) in store.lists[slug]["items"].items():
                esc = ics.replace("&", "&amp;").replace("<", "&lt;")
                out.append(f"<d:response><d:href>/remote.php/dav/calendars/sam/{slug}/{name}</d:href><d:propstat><d:prop><d:getetag>{etag}</d:getetag>"
                           f"<cal:calendar-data>{esc}</cal:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")
            return self.reply(207, self._ms(out))

        def do_PUT(self):
            if not self.auth_ok():
                return self.reply(401, "")
            slug, name = self._list()
            data = self.body().decode()
            if slug not in store.lists or not name:
                return self.reply(404, "")
            items = store.lists[slug]["items"]
            if self.headers.get("If-None-Match") == "*" and name in items:
                return self.reply(412, "")
            im = self.headers.get("If-Match")
            if im and (name not in items or items[name][0] != im):
                return self.reply(412, "")
            etag = store.next_etag()
            created = name not in items
            items[name] = (etag, data)
            store.log.append(("PUT", name))
            return self.reply(201 if created else 204, "", headers={"ETag": etag})

        def do_DELETE(self):
            if not self.auth_ok():
                return self.reply(401, "")
            slug, name = self._list()
            if slug in store.lists and name in store.lists[slug]["items"]:
                del store.lists[slug]["items"][name]
                store.log.append(("DELETE", name))
                return self.reply(204, "")
            return self.reply(404, "")

    return H


def start(store, port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make(store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def jpeg():
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (64, 48), (230, 190, 120)).save(b, "JPEG")
    return b.getvalue()


def seed_demo(store, web):
    """Sample Nextcloud files: a Cookbook recipe, a text recipe, a PDF, a link shortcut and a saved page."""
    cook = {"@context": "http://schema.org", "@type": "Recipe", "name": "Grandma's Banana Bread", "recipeYield": 1,
            "recipeIngredient": ["3 ripe bananas", "1/3 cup butter, melted", "3/4 cup sugar", "1 egg, beaten", "1 tsp vanilla",
                                 "1 tsp baking soda", "1 pinch salt", "1 1/2 cups all-purpose flour"],
            "recipeInstructions": ["Heat oven to 350F.", "Mash bananas and mix in butter.", "Stir in the rest.", "Bake 60 minutes."],
            "prepTime": "PT10M", "cookTime": "PT1H", "keywords": "baking,breakfast", "url": ""}
    store.files["/Recipes/Grandma's Banana Bread/recipe.json"] = json.dumps(cook).encode()
    store.files["/Recipes/Grandma's Banana Bread/full.jpg"] = jpeg()
    store.files["/Recipes/Grandma's Banana Bread/thumb.jpg"] = jpeg()
    store.files["/Recipes/soups/tomato-soup.md"] = (b"# Tomato Soup\n\nA quick soup.\n\n## Ingredients\n- 2 tbsp butter\n- 1 onion, diced\n"
                                                    b"- 2 (28 oz) cans whole tomatoes\n- 2 cups chicken broth\n\n## Directions\n1. Melt butter, cook onion.\n2. Add tomatoes and broth, simmer 20 min.\n3. Blend.\n")
    store.files["/Recipes/Thanksgiving stuffing.pdf"] = b"%PDF-1.4 fake"
    store.files["/Recipes/links/Chili.url"] = f"[InternetShortcut]\nURL={web}/recipes/chili\n".encode()
    store.files["/Recipes/saved/pancakes.html"] = ("<!-- saved from url=(0040)" + web + "/recipes/pancakes -->" + PANCAKE_PAGE).encode()
    store.files["/Recipes/cards/aunt-mays-pie.jpg"] = jpeg()
    store.files["/Documents/taxes.txt"] = b"not a recipe"


if __name__ == "__main__":
    import sys
    st = Store()
    srv, url = start(st, int(sys.argv[1]) if len(sys.argv) > 1 else 0)
    seed_demo(st, url)
    print(url, flush=True)
    threading.Event().wait()
