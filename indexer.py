"""Indexes recipes you already have: a folder of files in Nextcloud, or a list of saved links.

Nextcloud folder (read over WebDAV with your app password, nothing is changed there):
  recipe.json (Nextcloud Cookbook app)  full recipe, with its full.jpg photo
  .json with a schema.org Recipe        full recipe
  .html / .htm (saved web pages)        recipe block from the page, linking to the original site when the page says where it came from
  .url / .webloc / .desktop shortcuts   the link is opened and imported like a pasted link
  .txt / .md                            title, ingredients and steps from the text
  .pdf .doc .docx .odt .rtf .pages      an entry titled from the file name, linking back to the file in Nextcloud
  .jpg .jpeg .png .webp                 an entry with the photo (a recipe card, a cookbook page), linking back to the file

Links (pasted, or a bookmarks file exported from a browser): each page is read for its recipe block.
"""
import json
import posixpath
import re
import time

import recipeparse

DOC_EXT = {".pdf", ".doc", ".docx", ".odt", ".rtf", ".pages", ".epub", ".xls", ".xlsx"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
TEXT_EXT = {".txt", ".md", ".markdown"}
HTML_EXT = {".html", ".htm", ".xhtml", ".mhtml"}
LINK_EXT = {".url", ".webloc", ".desktop"}
SKIP_NAMES = {"thumb.jpg", "thumb16.jpg", "full.jpg", ".nomedia", ".ds_store", "desktop.ini", "readme.md"}


def norm_url(u):
    u = (u or "").strip()
    u = re.sub(r"#.*$", "", u)
    u = re.sub(r"[?&](utm_[a-z]+|fbclid|gclid|mc_[a-z]+)=[^&]*", "", u)
    u = re.sub(r"^https?://(www\.)?", "", u, flags=re.I).rstrip("/").lower()
    return u


def ext_of(name):
    return posixpath.splitext(name.lower())[1]


class Job:
    """Progress for a background import, readable by the app while it runs."""

    def __init__(self, kind, total=0):
        self.kind, self.total, self.done = kind, total, 0
        self.added, self.skipped, self.failed, self.messages = 0, 0, 0, []
        self.running, self.started, self.finished, self.error = True, time.time(), None, ""
        self.current = ""

    def note(self, msg):
        self.messages.append(msg)
        self.messages = self.messages[-40:]

    def as_dict(self):
        return {k: getattr(self, k) for k in ("kind", "total", "done", "added", "skipped", "failed", "messages", "running",
                                               "started", "finished", "error", "current")}


def from_cookbook(client, folder_entry, files):
    """A Nextcloud Cookbook folder: recipe.json + full.jpg."""
    data = client.get_file(folder_entry["path"] + "/recipe.json", limit=3_000_000)
    r = recipeparse.find_recipe(json.loads(data.decode("utf-8", "replace"))) or json.loads(data.decode("utf-8", "replace"))
    rec = recipeparse.from_schema(r if isinstance(r, dict) else {}, "")
    src = r.get("url") if isinstance(r, dict) else ""
    rec["sourceUrl"] = src if isinstance(src, str) and src.startswith("http") else client.web_link(folder_entry)
    rec["site"] = recipeparse.site_name(rec["sourceUrl"]) if src else "Nextcloud Cookbook"
    if not rec["title"]:
        rec["title"] = folder_entry["name"]
    photos = []
    for name in ("full.jpg", "full.png"):
        if name in files:
            try:
                img = recipeparse.to_jpeg(client.get_file(files[name]["path"], limit=recipeparse.MAX_IMAGE))
                if img:
                    photos.append(img)
                    break
            except Exception:
                pass
    rec["imageUrls"] = [] if photos else rec.get("imageUrls", [])
    return rec, photos


def from_file(client, e, fetch_links=True):
    """One Nextcloud file -> (recipe fields or None, [jpeg bytes])."""
    ext = ext_of(e["name"])
    link = client.web_link(e)
    title = recipeparse.title_from_filename(e["name"])
    if ext in DOC_EXT:
        return {"title": title, "sourceUrl": link, "site": "Nextcloud", "sourceKind": "file", "ingredients": [],
                "instructions": [], "tags": [], "imageUrls": [], "found": "link",
                "description": f"Saved as {ext[1:].upper()} in Nextcloud: {e['path']}"}, []
    if ext in IMG_EXT:
        if e.get("size", 0) > recipeparse.MAX_IMAGE * 2:
            return None, []
        img = recipeparse.to_jpeg(client.get_file(e["path"], limit=recipeparse.MAX_IMAGE * 2))
        return {"title": title, "sourceUrl": link, "site": "Nextcloud", "sourceKind": "file", "ingredients": [],
                "instructions": [], "tags": [], "imageUrls": [], "found": "link",
                "description": f"Photo in Nextcloud: {e['path']}"}, ([img] if img else [])
    if e.get("size", 0) > 6_000_000:
        return None, []
    data = client.get_file(e["path"], limit=6_000_000)
    text = recipeparse.decode(data)
    if ext in LINK_EXT:
        url = recipeparse.url_from_shortcut(text)
        if not url or not fetch_links:
            return None, []
        rec = recipeparse.from_url(url)
        return rec, []
    if ext == ".json":
        try:
            r = recipeparse.find_recipe(json.loads(text))
        except ValueError:
            r = None
        if not r:
            return None, []
        rec = recipeparse.from_schema(r, "")
        if not rec.get("sourceUrl"):
            rec["sourceUrl"], rec["site"], rec["sourceKind"] = link, "Nextcloud", "file"
        rec["found"] = "recipe"
        return rec, []
    if ext in HTML_EXT:
        orig = re.search(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\'](https?://[^"\']+)', text, re.I) or \
            re.search(r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\'](https?://[^"\']+)', text, re.I) or \
            re.search(r"<!-- saved from url=\(\d+\)(https?://\S+?) -->", text, re.I)
        url = orig.group(1) if orig else ""
        rec = recipeparse.parse_html(text, url)
        if not url:
            rec["sourceUrl"], rec["site"], rec["sourceKind"] = link, "Nextcloud", "file"
        if not rec.get("title"):
            rec["title"] = title
        return rec, []
    if ext in TEXT_EXT:
        rec = recipeparse.from_text(text, "" if ext == ".md" else "")
        if not rec["title"]:
            rec["title"] = title
        m = re.search(r"https?://\S+", text)
        if m:
            rec["sourceUrl"] = m.group(0).rstrip(").,>]")
            rec["site"] = recipeparse.site_name(rec["sourceUrl"])
        else:
            rec["sourceUrl"], rec["site"], rec["sourceKind"] = link, "Nextcloud", "file"
        return rec, []
    return None, []


def scan_folder(client, folder, known_paths, known_urls, save, job, fetch_links=True):
    """Walks a Nextcloud folder and calls save(recipe_fields, jpeg_list, origin) for each new recipe."""
    job.current = "Listing files"
    entries = client.walk(folder)
    dirs = {}
    for e in entries:
        parent = e["path"].rsplit("/", 1)[0]
        dirs.setdefault(parent, {})[e["name"].lower()] = e
    by_path = {e["path"]: e for e in entries}
    cookbook_dirs = {p for p, files in dirs.items() if "recipe.json" in files}
    todo = []
    for p in sorted(cookbook_dirs):
        todo.append(("cookbook", by_path.get(p) or {"path": p, "name": p.rsplit("/", 1)[-1], "fileid": ""}))
    for e in entries:
        if e["dir"]:
            continue
        parent = e["path"].rsplit("/", 1)[0]
        if parent in cookbook_dirs or e["name"].lower() in SKIP_NAMES or e["name"].startswith("."):
            continue
        ext = ext_of(e["name"])
        if ext in DOC_EXT | IMG_EXT | TEXT_EXT | HTML_EXT | LINK_EXT | {".json"}:
            todo.append(("file", e))
    job.total = len(todo)
    for kind, e in todo:
        job.current = e["path"]
        try:
            if e["path"] in known_paths:
                job.skipped += 1
                continue
            if kind == "cookbook":
                rec, photos = from_cookbook(client, e, dirs.get(e["path"], {}))
            else:
                rec, photos = from_file(client, e, fetch_links)
            if not rec:
                job.skipped += 1
                continue
            u = norm_url(rec.get("sourceUrl"))
            if rec.get("sourceKind") != "file" and u and u in known_urls:
                job.skipped += 1
                job.note(f"Already saved: {rec.get('title') or e['name']}")
                continue
            save(rec, photos, {"kind": "nextcloud", "path": e["path"], "fileid": e.get("fileid", "")})
            known_paths.add(e["path"])
            if u:
                known_urls.add(u)
            job.added += 1
        except Exception as ex:
            job.failed += 1
            job.note(f"{e['path']}: {str(ex)[:160]}")
        finally:
            job.done += 1
    return job


def import_links(urls, known_urls, save, job, pause=1.0):
    """Saved links -> recipes. Pages already in the catalog are skipped."""
    seen, todo = set(), []
    for u in urls:
        u = (u or "").strip()
        n = norm_url(u)
        if not re.match(r"^https?://", u, re.I) or n in seen:
            continue
        seen.add(n)
        todo.append(u)
    job.total = len(todo)
    last_host, last_time = None, 0
    for u in todo:
        job.current = u
        try:
            if norm_url(u) in known_urls:
                job.skipped += 1
                continue
            host = recipeparse.site_name(u)
            if host == last_host and time.time() - last_time < pause:
                time.sleep(pause - (time.time() - last_time))
            last_host = host
            try:
                rec = recipeparse.from_url(u)
            except Exception as ex:
                # The page couldn't be read (gone, blocked, offline): keep the bookmark anyway.
                slug = re.sub(r"[-_]+", " ", re.sub(r"\.\w+$", "", u.rstrip("/").rsplit("/", 1)[-1])).strip()
                rec = {"title": (slug[:1].upper() + slug[1:]) if slug and not slug.isdigit() else host, "sourceUrl": u,
                       "site": host, "ingredients": [], "instructions": [], "tags": [], "imageUrls": [], "found": "link",
                       "description": ""}
                job.note(f"Couldn't read {u} ({str(ex)[:80]}), saved the link")
            finally:
                last_time = time.time()
            if rec.get("found") == "link" and not rec.get("title"):
                rec["title"] = host
            photos = []
            for img_url in (rec.get("imageUrls") or [])[:1]:
                img = recipeparse.fetch_image(img_url, u)
                if img:
                    photos.append(img)
            save(rec, photos, {"kind": "link"})
            known_urls.add(norm_url(u))
            known_urls.add(norm_url(rec.get("sourceUrl")))
            job.added += 1
            if rec.get("found") == "link":
                job.note(f"No recipe details on the page, saved as a link: {u}")
        except Exception as ex:
            job.failed += 1
            job.note(f"{u}: {str(ex)[:160]}")
        finally:
            job.done += 1
    return job
