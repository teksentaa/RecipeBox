#!/usr/bin/env python3
"""Recipe Box sync server.

Serves the web app and keeps recipes, cook notes, photos and the shopping list in SQLite so every
device sees the same data. Python standard library only (Pillow, if installed, converts recipe
photos from websites to JPEG). Listens on 127.0.0.1; Tailscale Serve provides HTTPS and limits
access to your own devices.

Environment (set in /etc/recipe-box.env):
  PORT                  default 8790
  RECIPE_DB             database path, default ./recipes.db
  NEXTCLOUD_URL         e.g. https://pop-os.tail1234.ts.net  (for the recipe folder and the grocery list)
  NEXTCLOUD_USER        your Nextcloud user name
  NEXTCLOUD_PASSWORD    a Nextcloud app password (Settings > Security > Devices & sessions)
  NEXTCLOUD_INSECURE    1 to accept a self-signed Nextcloud certificate
  CALDAV_URL            optional: another CalDAV server's home URL for the grocery list
  CALDAV_USER / CALDAV_PASSWORD   optional, when CALDAV_URL needs a different login
"""
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import groceries
import indexer
import nextcloud
import pantry
import recipeparse

BASE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(BASE, "public")
DB_PATH = os.environ.get("RECIPE_DB", os.path.join(BASE, "recipes.db"))
PHOTO_DIR = os.environ.get("RECIPE_PHOTOS", os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "photos"))
PHOTO_ID = re.compile(r"^p-[a-z0-9]{4,40}$")
MAX_PHOTO = 8 * 1024 * 1024
MAX_BODY = 12 * 1024 * 1024
PORT = int(os.environ.get("PORT", "8790"))
DEFAULT_STAPLES = ["water", "salt", "black pepper", "salt and pepper", "ice"]

_lock = threading.Lock()        # database writes
_shop_lock = threading.RLock()  # the shopping list, while it syncs with Tasks.org
_job = {"job": None}


def env(k, d=""):
    return os.environ.get(k, d).strip()


def make_clients():
    files = nextcloud.Client(env("NEXTCLOUD_URL"), env("NEXTCLOUD_USER"), env("NEXTCLOUD_PASSWORD"),
                             insecure=env("NEXTCLOUD_INSECURE") == "1")
    if env("CALDAV_URL"):
        tasks = nextcloud.Client(env("NEXTCLOUD_URL"), env("CALDAV_USER") or env("NEXTCLOUD_USER"),
                                 env("CALDAV_PASSWORD") or env("NEXTCLOUD_PASSWORD"), caldav_url=env("CALDAV_URL"),
                                 insecure=env("NEXTCLOUD_INSECURE") == "1")
    else:
        tasks = files
    return files, tasks


FILES, TASKS = make_clients()


# ---------------------------------------------------------------- database

def connect():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, updated REAL NOT NULL, body TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, fetched REAL NOT NULL, body TEXT NOT NULL)")
    return con


def cache_get(k, ttl=90 * 86400):
    con = sqlite3.connect(DB_PATH, timeout=15)
    try:
        row = con.execute("SELECT fetched, body FROM cache WHERE k=?", (k,)).fetchone()
    finally:
        con.close()
    return row[1] if row and time.time() - row[0] < ttl else None


def cache_put(k, body):
    with _lock:
        con = sqlite3.connect(DB_PATH, timeout=15)
        try:
            con.execute("INSERT OR REPLACE INTO cache (k, fetched, body) VALUES (?, ?, ?)", (k, time.time(), body))
            con.commit()
        finally:
            con.close()


def all_pantry(con):
    return [json.loads(b) for (b,) in con.execute("SELECT body FROM records WHERE id LIKE 'k-%'")]


def pantry_lookup(con):
    have = pantry.on_hand(all_pantry(con))
    return lambda key: pantry.pantry_match(key, have)


def get_record(con, rid):
    row = con.execute("SELECT body FROM records WHERE id=?", (rid,)).fetchone()
    return json.loads(row[0]) if row else None


def put_record(con, rec):
    """Server-side write: always newer than what's stored."""
    old = con.execute("SELECT updated FROM records WHERE id=?", (rec["id"],)).fetchone()
    rec["updatedAt"] = max(time.time() * 1000, (old[0] if old else 0) + 1)
    con.execute("INSERT OR REPLACE INTO records (id, updated, body) VALUES (?, ?, ?)", (rec["id"], rec["updatedAt"], json.dumps(rec)))


def all_recipes(con):
    out = []
    for (body,) in con.execute("SELECT body FROM records WHERE id LIKE 'r-%'"):
        out.append(json.loads(body))
    return out


def settings_of(con):
    s = get_record(con, "settings") or {"id": "settings"}
    if "staples" not in s:
        s["staples"] = DEFAULT_STAPLES
    return s


def read_state(con):
    recipes, settings, shopping, items = [], None, None, []
    for (body,) in con.execute("SELECT body FROM records ORDER BY updated DESC"):
        rec = json.loads(body)
        if rec.get("id") == "settings":
            settings = rec
        elif rec.get("id") == "shopping":
            shopping = rec
        elif str(rec.get("id")).startswith("k-"):
            items.append(rec)
        else:
            recipes.append(rec)
    job = _job["job"]
    return {
        "recipes": recipes, "settings": settings, "shopping": shopping, "pantry": items, "time": time.time() * 1000,
        "reader": pantry.status(),
        "nextcloud": {"files": FILES.files_ready, "tasks": TASKS.tasks_ready, "url": FILES.base,
                      "server": "custom" if env("CALDAV_URL") else "nextcloud"},
        "job": job.as_dict() if job else None,
        "photos": photo_support(),
    }


def photo_support():
    try:
        import PIL  # noqa: F401
        return "pillow"
    except ImportError:
        return "jpeg-only"


def merge_shopping(server, client):
    """The server owns the list's structure (recipes, items, tasks). From a device it takes check marks and aisle edits."""
    if not server:
        return client
    by_id = {it.get("id"): it for it in client.get("items") or [] if isinstance(it, dict)}
    changed = False
    for it in server.get("items") or []:
        c = by_id.get(it.get("id"))
        if not c:
            continue
        if (c.get("changed") or 0) > (it.get("changed") or 0) and bool(c.get("checked")) != bool(it.get("checked")):
            it["checked"], it["changed"] = bool(c.get("checked")), c["changed"]
            it.pop("staple", None)
            changed = True
        if c.get("aisleSet") and c.get("aisle") != it.get("aisle"):
            it["aisle"], it["aisleSet"] = c["aisle"], True
            changed = True
    return server if changed else None


def merge(con, records):
    """Newest updatedAt wins, per record. Deleted recipes stay as {id, deleted, updatedAt} markers."""
    for rec in records:
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("id", ""))
        if not rid or len(rid) > 80 or not (rid in ("settings", "shopping") or rid.startswith(("r-", "k-"))):
            continue
        try:
            updated = float(rec.get("updatedAt") or 0)
        except (TypeError, ValueError):
            continue
        if rid == "shopping":
            with _shop_lock:
                cur = get_record(con, "shopping")
                out = merge_shopping(cur, rec)
                if out is not None:
                    if cur is None:
                        con.execute("INSERT OR REPLACE INTO records (id, updated, body) VALUES (?, ?, ?)", (rid, updated, json.dumps(out)))
                    else:
                        put_record(con, out)
            continue
        if rid.startswith("k-") and not rec.get("deleted"):
            rec["key"] = pantry.item_key(rec.get("name", ""))
        row = con.execute("SELECT updated FROM records WHERE id=?", (rid,)).fetchone()
        if row is None or updated > row[0]:
            con.execute("INSERT OR REPLACE INTO records (id, updated, body) VALUES (?, ?, ?)", (rid, updated, json.dumps(rec)))
    con.commit()


# ---------------------------------------------------------------- photos

def new_photo_id():
    return "p-" + secrets.token_hex(8)


def save_photo(data, pid=None):
    pid = pid or new_photo_id()
    os.makedirs(PHOTO_DIR, exist_ok=True)
    path = os.path.join(PHOTO_DIR, pid + ".jpg")
    if not os.path.exists(path):  # photos never change; first upload wins
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    return pid


# ---------------------------------------------------------------- recipes made on the server (imports)

def new_recipe(fields, photo_ids, origin):
    now = time.time() * 1000
    r = {
        "id": "r-" + secrets.token_hex(6), "createdAt": now, "title": (fields.get("title") or "Untitled recipe")[:200],
        "description": fields.get("description", ""), "ingredients": fields.get("ingredients") or [],
        "instructions": fields.get("instructions") or [], "servings": fields.get("servings"),
        "yieldText": fields.get("yieldText", ""), "prepMin": fields.get("prepMin"), "cookMin": fields.get("cookMin"),
        "totalMin": fields.get("totalMin"), "tags": fields.get("tags") or [], "author": fields.get("author", ""),
        "sourceUrl": fields.get("sourceUrl", ""), "site": fields.get("site", ""), "sourceKind": fields.get("sourceKind", "web"),
        "notes": fields.get("notes", ""), "photos": photo_ids, "cooks": [], "origin": origin,
    }
    if fields.get("found") == "link":
        r["linkOnly"] = True
    return r


def known_sets(con):
    paths, urls = set(), set()
    for r in all_recipes(con):
        o = r.get("origin") or {}
        if o.get("path"):
            paths.add(o["path"])
        if r.get("sourceUrl") and r.get("sourceKind") != "file" and not r.get("deleted"):
            urls.add(indexer.norm_url(r["sourceUrl"]))
    return paths, urls


def saver():
    def save(fields, photos, origin):
        ids = [save_photo(p) for p in photos if p]
        rec = new_recipe(fields, ids, origin)
        with _lock:
            con = connect()
            try:
                put_record(con, rec)
                con.commit()
            finally:
                con.close()
    return save


def start_job(kind, fn):
    j = _job["job"]
    if j and j.running:
        raise RuntimeError("Another import is still running")
    job = indexer.Job(kind)
    _job["job"] = job

    def run():
        try:
            fn(job)
        except Exception as e:
            job.error = str(e)[:300]
        finally:
            job.running, job.finished, job.current = False, time.time(), ""

    threading.Thread(target=run, daemon=True).start()
    return job


# ---------------------------------------------------------------- shopping list

def shopping_op(body):
    op = body.get("op")
    with _shop_lock, _lock:
        con = connect()
        try:
            shop = get_record(con, "shopping") or {"id": "shopping", "recipes": [], "extra": [], "items": [], "removed": [], "done": []}
            recipes = all_recipes(con)
            settings = settings_of(con)
            if op == "add":
                rid, servings = body.get("recipe"), body.get("servings")
                r = next((x for x in recipes if x.get("id") == rid and not x.get("deleted")), None)
                if not r:
                    raise ValueError("Recipe not found")
                entry = next((e for e in shop["recipes"] if e.get("id") == rid), None)
                if entry:
                    entry["servings"] = servings or entry.get("servings")
                else:
                    shop["recipes"].append({"id": rid, "servings": servings or r.get("servings")})
                keys = groceries.recipe_keys(r)
                shop["done"] = [k for k in shop.get("done") or [] if k not in keys]
            elif op == "remove":
                shop["recipes"] = [e for e in shop["recipes"] if e.get("id") != body.get("recipe")]
            elif op == "extra":
                lines = [l.strip() for l in re.split(r"[\n]+", str(body.get("text", ""))) if l.strip()][:50]
                for l in lines:
                    shop.setdefault("extra", []).append({"text": l[:200]})
                    p = groceries.parse(l)
                    k = f"{groceries.key_name(p['name'])}|{groceries.family(p['unit'])}"
                    shop["done"] = [d for d in shop.get("done") or [] if d != k]
            elif op == "delete-item":
                key = body.get("key")
                it = next((i for i in shop.get("items") or [] if i.get("key") == key), None)
                if it:
                    shop.setdefault("done", []).append(key)
                    if it.get("uid"):
                        shop.setdefault("removed", []).append({"uid": it["uid"], "href": it.get("href")})
                    if it.get("fromTasks"):
                        shop["items"] = [i for i in shop["items"] if i.get("key") != key]
            elif op == "clear-checked":
                groceries.clear_checked(shop)
            elif op == "to-pantry":
                bought = []
                for it in shop.get("items") or []:
                    if it.get("checked") and not it.get("staple") and not it.get("inPantry") and not it.get("dismissed"):
                        qty, unit, size = 1, "", ""
                        if it.get("unit") in ("lb", "kg"):
                            qty, unit = it.get("qty") or 1, it["unit"]
                        elif it.get("unit") in (None, "") and it.get("qty"):
                            qty = max(1, round(it["qty"]))
                        elif it.get("qty") and it.get("unit"):
                            size = groceries.text_of({"qty": it["qty"], "qty2": None, "unit": it["unit"], "name": ""}).strip()
                        name = it.get("name") or it.get("text")
                        bought.append({"name": name[:1].upper() + name[1:], "qty": qty, "unit": unit, "size": size, "boughtAt": time.strftime("%Y-%m-%d")})
                changed, _ = pantry.add_to_inventory(all_pantry(con), bought)
                for r in changed:
                    put_record(con, r)
                groceries.clear_checked(shop)
                body["_moved"] = len(bought)
            elif op == "clear-all":
                groceries.clear_all(shop)
            elif op != "rebuild":
                raise ValueError("Unknown list action")
            groceries.rebuild(shop, recipes, settings.get("staples"), in_pantry=pantry_lookup(con))
            put_record(con, shop)
            con.commit()
        finally:
            con.close()
    if settings.get("tasksList") and settings.get("tasksAuto", True) and TASKS.tasks_ready:
        return tasks_sync()
    return None


def tasks_sync():
    with _lock:
        con = connect()
        try:
            settings = settings_of(con)
        finally:
            con.close()
    list_url = settings.get("tasksList")
    if not TASKS.tasks_ready:
        raise nextcloud.DavError("Add your Nextcloud details to /etc/recipe-box.env first (see the README).")
    if not list_url:
        raise nextcloud.DavError("Pick a grocery list in Settings first.")
    with _shop_lock:
        with _lock:
            con = connect()
            try:
                shop = get_record(con, "shopping") or {"id": "shopping", "recipes": [], "extra": [], "items": [], "removed": []}
            finally:
                con.close()
        stats = nextcloud.sync_shopping(shop, TASKS, TASKS.absolute(list_url), settings.get("tasksCategories", True), groceries.aisle)
        with _lock:
            con = connect()
            try:
                put_record(con, shop)
                con.commit()
            finally:
                con.close()
    return stats


def annotate(items):
    """Adds where each item would go and how many are already on hand."""
    with _lock:
        con = connect()
        try:
            stock = [x for x in all_pantry(con) if not x.get("deleted")]
        finally:
            con.close()
    for it in items:
        it.setdefault("location", pantry.location_for(it.get("name", "")))
        if it.get("location") not in pantry.LOCATIONS:
            it["location"] = pantry.location_for(it.get("name", ""))
        k = pantry.item_key(it.get("name", ""))
        m = next((x for x in stock if (it.get("barcode") and x.get("barcode") == it["barcode"]) or (x.get("key") == k and x.get("location") == it["location"])), None)
        if m:
            it["have"], it["match"] = m.get("qty"), m["id"]


# ---------------------------------------------------------------- HTTP

class Handler(SimpleHTTPRequestHandler):
    server_version = "RecipeBox/1"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=PUBLIC, **kw)

    def log_request(self, code="-", size="-"):
        try:
            if int(code) >= 400:
                super().log_request(code, size)
        except (TypeError, ValueError):
            pass

    def end_headers(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html", "/sw.js", "/manifest.webmanifest") or (path.startswith("/api/") and not path.startswith("/api/photos/")):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            raise ValueError("bad length")
        return json.loads(self.rfile.read(n))

    def state(self, extra=None):
        with _lock:
            con = connect()
            try:
                st = read_state(con)
            finally:
                con.close()
        if extra:
            st.update(extra)
        return self.send_json(st)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/api/state":
            return self.state()
        if url.path == "/api/job":
            j = _job["job"]
            return self.send_json({"job": j.as_dict() if j else None})
        if url.path == "/api/pantry/match":
            rid = (urllib.parse.parse_qs(url.query).get("recipe") or [""])[0]
            with _lock:
                con = connect()
                try:
                    r = get_record(con, rid)
                    look = pantry_lookup(con)
                finally:
                    con.close()
            if not r:
                return self.send_json({"error": "not found"}, 404)
            out = []
            for line in r.get("ingredients") or []:
                pr = groceries.parse(line) if isinstance(line, str) and not line.strip().endswith(":") else None
                out.append(look(groceries.key_name(pr["name"])) if pr and pr["name"] else 0)
            return self.send_json({"have": out})
        if url.path == "/api/tasks/lists":
            try:
                return self.send_json({"lists": TASKS.task_lists()})
            except nextcloud.DavError as e:
                return self.send_json({"error": str(e)}, 502)
        if url.path == "/api/nextcloud/folders":
            path = (urllib.parse.parse_qs(url.query).get("path") or ["/"])[0]
            try:
                return self.send_json({"path": path, "folders": [{"path": e["path"], "name": e["name"]} for e in FILES.list_dir(path) if e["dir"]]})
            except nextcloud.DavError as e:
                return self.send_json({"error": str(e)}, 502)
        if url.path == "/api/export":
            with _lock:
                con = connect()
                try:
                    rows = [json.loads(b) for (b,) in con.execute("SELECT body FROM records")]
                finally:
                    con.close()
            data = json.dumps({"app": "recipe-box", "version": 1, "exported": time.time() * 1000, "records": rows}, indent=1).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Disposition", f'attachment; filename="recipe-box-{time.strftime("%Y-%m-%d")}.json"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path.startswith("/api/photos/"):
            pid = url.path.rsplit("/", 1)[-1]
            path = os.path.join(PHOTO_DIR, pid + ".jpg")
            if not PHOTO_ID.match(pid) or not os.path.isfile(path):
                return self.send_json({"error": "not found"}, 404)
            with open(path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")
            super().end_headers()
            self.wfile.write(data)
            return
        if url.path.startswith("/api/"):
            return self.send_json({"error": "not found"}, 404)
        return super().do_GET()

    def do_PUT(self):
        url = urllib.parse.urlparse(self.path)
        if not url.path.startswith("/api/photos/"):
            return self.send_json({"error": "not found"}, 404)
        pid = url.path.rsplit("/", 1)[-1]
        n = int(self.headers.get("Content-Length") or 0)
        if not PHOTO_ID.match(pid) or n <= 0 or n > MAX_PHOTO:
            return self.send_json({"error": "bad photo"}, 400)
        data = self.rfile.read(n)
        if not data.startswith(b"\xff\xd8"):
            return self.send_json({"error": "photos must be JPEG"}, 415)
        save_photo(data, pid)
        return self.send_json({"ok": True, "id": pid})

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        try:
            body = self.read_json()
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            return self.send_json({"error": "bad request"}, 400)
        p = url.path
        try:
            if p == "/api/sync":
                records = body.get("records")
                if not isinstance(records, list):
                    return self.send_json({"error": "records must be a list"}, 400)
                with _shop_lock, _lock:  # same lock order as the shopping list's Tasks.org sync
                    con = connect()
                    try:
                        merge(con, records)
                    finally:
                        con.close()
                return self.state()

            if p == "/api/import/url":
                link = str(body.get("url", "")).strip()
                rec = recipeparse.from_url(link)
                with _lock:
                    con = connect()
                    try:
                        _, urls = known_sets(con)
                        dup = next((r for r in all_recipes(con) if not r.get("deleted") and r.get("sourceUrl")
                                    and indexer.norm_url(r["sourceUrl"]) in (indexer.norm_url(link), indexer.norm_url(rec.get("sourceUrl")))), None)
                    finally:
                        con.close()
                return self.send_json({"recipe": rec, "duplicate": dup["id"] if dup else None})

            if p == "/api/import/text":
                return self.send_json({"recipe": recipeparse.from_text(str(body.get("text", ""))[:200000], str(body.get("title", ""))[:200])})

            if p == "/api/photo-from-url":
                data = recipeparse.fetch_image(str(body.get("url", "")), body.get("referer"))
                if not data:
                    return self.send_json({"error": "Could not download that photo"}, 502)
                return self.send_json({"id": save_photo(data)})

            if p == "/api/import/links":
                urls = [u for u in body.get("urls") or [] if isinstance(u, str)][:3000]
                if not urls:
                    return self.send_json({"error": "No links found"}, 400)
                with _lock:
                    con = connect()
                    try:
                        _, known = known_sets(con)
                    finally:
                        con.close()
                job = start_job("links", lambda j: indexer.import_links(urls, known, saver(), j))
                return self.send_json({"job": job.as_dict()})

            if p == "/api/index/nextcloud":
                if not FILES.files_ready:
                    return self.send_json({"error": "Add your Nextcloud details to /etc/recipe-box.env first (see the README)."}, 400)
                folder = str(body.get("folder") or "/Recipes")
                with _lock:
                    con = connect()
                    try:
                        paths, urls = known_sets(con)
                        s = settings_of(con)
                        s["recipeFolder"] = folder
                        put_record(con, s)
                        con.commit()
                    finally:
                        con.close()
                job = start_job("nextcloud", lambda j: indexer.scan_folder(FILES, folder, paths, urls, saver(), j,
                                                                            fetch_links=bool(body.get("fetchLinks", True))))
                return self.send_json({"job": job.as_dict()})

            if p == "/api/shopping":
                stats = None
                err = None
                try:
                    stats = shopping_op(body)
                except nextcloud.DavError as e:
                    err = str(e)
                return self.state({"tasks": stats, "tasksError": err, "moved": body.get("_moved")})

            if p == "/api/pantry/receipt":
                imgs = body.get("images")
                if not isinstance(imgs, list) or not imgs or not all(isinstance(x, str) for x in imgs):
                    return self.send_json({"error": "Send the receipt as photos"}, 400)
                out = pantry.read_receipt(imgs[:6])
                annotate(out["items"])
                return self.send_json(out)

            if p == "/api/pantry/item":
                imgs = [x for x in body.get("images") or [] if isinstance(x, str)][:2]
                if not imgs and not body.get("code"):
                    return self.send_json({"error": "Send a photo or a barcode"}, 400)
                out = pantry.read_item(imgs, str(body.get("code") or ""), cache_get, cache_put)
                if out.get("name"):
                    annotate([out])
                return self.send_json(out)

            if p == "/api/pantry/add":
                incoming = [x for x in body.get("items") or [] if isinstance(x, dict)][:200]
                for x in incoming:
                    x.setdefault("store", body.get("store") or "")
                    x.setdefault("boughtAt", body.get("date") or "")
                with _lock:
                    con = connect()
                    try:
                        changed, merged = pantry.add_to_inventory(all_pantry(con), incoming)
                        for r in changed:
                            put_record(con, r)
                        con.commit()
                    finally:
                        con.close()
                return self.state({"added": len(changed) - merged, "merged": merged})

            if p == "/api/tasks/sync":
                try:
                    return self.state({"tasks": tasks_sync()})
                except nextcloud.DavError as e:
                    return self.state({"tasksError": str(e)})

            if p == "/api/tasks/lists":
                lst = TASKS.create_list(str(body.get("name") or "Grocery")[:60])
                return self.send_json({"list": lst})
        except RuntimeError as e:
            return self.send_json({"error": str(e)}, 409)
        except ValueError as e:
            return self.send_json({"error": str(e) or "bad request"}, 400)
        except nextcloud.DavError as e:
            return self.send_json({"error": str(e)}, 502)
        except Exception as e:
            return self.send_json({"error": "That didn't work: " + str(e)[:200]}, 502)
        return self.send_json({"error": "not found"}, 404)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--import"] and len(args) > 1:
        # Command-line test:  python3 server.py --import https://example.com/some-recipe
        print(json.dumps(recipeparse.from_url(args[1]), indent=2))
        sys.exit(0)
    if args[:1] == ["--lists"]:
        # Command-line test of the grocery list connection:  python3 server.py --lists
        for l in TASKS.task_lists():
            print(f"{l['name']:30} {l['url']}")
        sys.exit(0)
    if args[:1] == ["--scan"] and len(args) > 1:
        # Command-line test of the Nextcloud folder:  python3 server.py --scan /Recipes
        for e in FILES.walk(args[1]):
            print(("[dir] " if e["dir"] else "      ") + e["path"])
        sys.exit(0)
    connect().close()
    os.makedirs(PHOTO_DIR, exist_ok=True)
    print(f"Recipe Box on http://127.0.0.1:{PORT}  db={DB_PATH}  nextcloud={'on' if FILES.files_ready else 'off'}  "
          f"tasks={'on' if TASKS.tasks_ready else 'off'}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
