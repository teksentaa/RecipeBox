"""Reads recipes from web pages and recipe files, so no AI service is needed.

Most recipe sites publish a schema.org "Recipe" block (JSON-LD) for search engines. This module
finds that block and turns it into the app's recipe fields. Pages without one fall back to
microdata (itemprop="recipeIngredient" ...) and then to the page title, description and image.
Nextcloud Cookbook's recipe.json files use the same schema.org format.
"""
import html
import io
import json
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = "Mozilla/5.0 (compatible; RecipeBox/1.0; personal recipe index)"
MAX_PAGE = 5_000_000
MAX_IMAGE = 8 * 1024 * 1024


# ---------------------------------------------------------------- fetching

def fetch(url, timeout=20, limit=MAX_PAGE, accept="text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5"):
    """Returns (body bytes, final url, content type)."""
    if not re.match(r"^https?://", url or "", re.I):
        raise ValueError("Links must start with http:// or https://")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept, "Accept-Language": "en-US,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
        if len(data) > limit:
            raise ValueError("That page is too large to read")
        return data, r.geturl(), r.headers.get("Content-Type", "")


def decode(data, ctype=""):
    m = re.search(r"charset=([\w-]+)", ctype or "", re.I)
    if not m:
        m = re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', data[:4000], re.I)
        enc = m.group(1).decode("ascii", "replace") if m else "utf-8"
    else:
        enc = m.group(1)
    try:
        return data.decode(enc, "replace")
    except LookupError:
        return data.decode("utf-8", "replace")


def to_jpeg(data, max_side=1600):
    """Any common image format -> JPEG bytes (needs Pillow for non-JPEG). Returns None if not possible."""
    if not data:
        return None
    try:
        from PIL import Image  # python3-pil, installed by install.sh
    except ImportError:
        return data if data[:2] == b"\xff\xd8" else None
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        try:
            from PIL import ImageOps
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=84, optimize=True)
        return out.getvalue()
    except Exception:
        return None


def fetch_image(url, referer=None):
    if not url or not re.match(r"^https?://", url, re.I):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*", **({"Referer": referer} if referer else {})})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read(MAX_IMAGE + 1)
        if len(data) > MAX_IMAGE:
            return None
        return to_jpeg(data)
    except Exception:
        return None


# ---------------------------------------------------------------- text helpers

TAG = re.compile(r"<[^>]+>")
WS = re.compile(r"[ \t\r\f\v ]+")


def clean(s):
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    s = html.unescape(html.unescape(s))
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</(p|li|div|h\d)>", "\n", s, flags=re.I)
    s = TAG.sub("", s)
    s = WS.sub(" ", s)
    return "\n".join(line.strip() for line in s.split("\n")).strip()


def one_line(s):
    return re.sub(r"\s+", " ", clean(s)).strip()


def as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def minutes(iso):
    """ISO 8601 duration (PT1H30M, P0DT0H20M, PT90M) -> minutes, or None."""
    if not iso or not isinstance(iso, str):
        return None
    m = re.fullmatch(r"\s*P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?\s*", iso, re.I)
    if not m or not any(m.groups()):
        m2 = re.fullmatch(r"\s*(\d+)\s*(?:min(?:utes?)?)?\s*", iso, re.I)
        return (int(m2.group(1)) or None) if m2 else None
    d, h, mi, s = (float(x) if x else 0 for x in m.groups())
    total = round(d * 1440 + h * 60 + mi + s / 60)
    return total or None


def servings_of(y):
    """recipeYield can be "4", 4, "4 servings", ["4", "4 servings"], "Makes 12 muffins"."""
    for v in as_list(y):
        m = re.search(r"\d+", str(v))
        if m:
            n = int(m.group())
            if 0 < n < 1000:
                return n
    return None


def yield_text(y):
    vals = [one_line(v) for v in as_list(y) if one_line(v)]
    if not vals:
        return ""
    words = [v for v in vals if re.search(r"[a-z]", v, re.I)]
    return (words or vals)[0][:80]


def site_name(url):
    host = urllib.parse.urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


# ---------------------------------------------------------------- JSON-LD

LD = re.compile(r"<script[^>]+type\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>", re.S | re.I)


def _loads(text):
    text = text.strip()
    text = re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Some sites leave raw newlines inside strings or trailing commas.
    try:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", text.replace("\n", " ").replace("\r", " ")), strict=False)
    except ValueError:
        return None


def _is_recipe(o):
    return isinstance(o, dict) and any(str(t).lower().endswith("recipe") for t in as_list(o.get("@type")))


def find_recipe(obj, depth=0):
    if depth > 6 or obj is None:
        return None
    if isinstance(obj, list):
        for x in obj:
            r = find_recipe(x, depth + 1)
            if r:
                return r
        return None
    if not isinstance(obj, dict):
        return None
    if _is_recipe(obj):
        return obj
    for key in ("@graph", "mainEntity", "mainEntityOfPage", "itemListElement", "item"):
        if key in obj:
            r = find_recipe(obj[key], depth + 1)
            if r:
                return r
    return None


def _image_urls(v, base):
    out = []
    for x in as_list(v):
        if isinstance(x, dict):
            x = x.get("url") or x.get("contentUrl") or x.get("@id")
        if isinstance(x, str) and x.strip():
            u = urllib.parse.urljoin(base or "", x.strip())
            if u.startswith("http") and u not in out:
                out.append(u)
    return out


def _steps(v):
    """recipeInstructions -> list of strings. Section names become lines ending with ':'."""
    out = []

    def walk(x, depth=0):
        if depth > 5 or x is None:
            return
        if isinstance(x, str):
            t = clean(x)
            parts = [p.strip() for p in re.split(r"\n+", t) if p.strip()]
            if len(parts) == 1 and len(parts[0]) > 400:
                # one long paragraph: split into sentences grouped in pairs
                sent = re.split(r"(?<=[.!?])\s+(?=[A-Z])", parts[0])
                parts = [" ".join(sent[i:i + 2]) for i in range(0, len(sent), 2)]
            out.extend(re.sub(r"^(step\s*)?\d+[.):]\s*", "", p, flags=re.I) for p in parts)
            return
        if isinstance(x, list):
            for y in x:
                walk(y, depth + 1)
            return
        if isinstance(x, dict):
            types = [str(t) for t in as_list(x.get("@type"))]
            if "HowToSection" in types or ("itemListElement" in x and not x.get("text")):
                name = one_line(x.get("name"))
                if name:
                    out.append(name.rstrip(":") + ":")
                walk(x.get("itemListElement"), depth + 1)
                return
            t = x.get("text") or x.get("name") or x.get("description")
            if t:
                walk(t, depth + 1)
            elif x.get("itemListElement"):
                walk(x["itemListElement"], depth + 1)

    walk(v)
    return [s for s in out if s and s != ":"]


def _tags(r):
    tags = []
    for key in ("recipeCategory", "recipeCuisine"):
        for v in as_list(r.get(key)):
            tags.extend(one_line(x) for x in str(v).split(","))
    kw = r.get("keywords")
    for v in as_list(kw):
        tags.extend(one_line(x) for x in str(v).split(","))
    seen, out = set(), []
    for t in tags:
        t = t.strip().strip("#")
        if t and len(t) <= 30 and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:12]


def _author(v):
    names = []
    for a in as_list(v):
        n = a.get("name") if isinstance(a, dict) else a
        n = one_line(n)
        if n:
            names.append(n)
    return ", ".join(names)[:100]


def from_schema(r, url=""):
    """schema.org Recipe dict -> app recipe fields."""
    ingredients = [one_line(x) for x in as_list(r.get("recipeIngredient") or r.get("ingredients"))]
    ingredients = [x for x in ingredients if x]
    if len(ingredients) == 1 and "\n" in clean(as_list(r.get("recipeIngredient") or r.get("ingredients"))[0]):
        ingredients = [x.strip() for x in clean(as_list(r.get("recipeIngredient") or r.get("ingredients"))[0]).split("\n") if x.strip()]
    rec = {
        "title": one_line(r.get("name") or r.get("headline"))[:200],
        "description": clean(r.get("description"))[:2000],
        "ingredients": ingredients[:200],
        "instructions": _steps(r.get("recipeInstructions"))[:200],
        "yieldText": yield_text(r.get("recipeYield")),
        "servings": servings_of(r.get("recipeYield")),
        "prepMin": minutes(r.get("prepTime")),
        "cookMin": minutes(r.get("cookTime")),
        "totalMin": minutes(r.get("totalTime")),
        "tags": _tags(r),
        "author": _author(r.get("author")),
        "imageUrls": _image_urls(r.get("image") or r.get("thumbnailUrl"), url),
    }
    if not rec["totalMin"] and (rec["prepMin"] or rec["cookMin"]):
        rec["totalMin"] = (rec["prepMin"] or 0) + (rec["cookMin"] or 0)
    src = r.get("url") if isinstance(r.get("url"), str) and r.get("url", "").startswith("http") else url
    if src:
        rec["sourceUrl"] = src
        rec["site"] = site_name(src)
    return rec


# ---------------------------------------------------------------- microdata / meta fallback

class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.title, self._in_title = {}, "", False
        self.props, self._stack = {}, []  # itemprop -> [text]
        self.links = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            k = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if k and a.get("content") and k not in self.meta:
                self.meta[k] = a["content"]
            if a.get("itemprop") and a.get("content"):
                self.props.setdefault(a["itemprop"], []).append(a["content"])
        elif tag == "title":
            self._in_title = True
        elif tag == "link" and (a.get("rel") or "").lower() == "canonical" and a.get("href"):
            self.meta.setdefault("canonical", a["href"])
        if tag == "img" and a.get("itemprop") == "image" and a.get("src"):
            self.props.setdefault("image", []).append(a["src"])
        if a.get("itemprop") and tag not in ("meta", "img", "link"):
            self._stack.append([tag, a["itemprop"], []])
        elif self._stack and tag == self._stack[-1][0]:
            self._stack.append([tag, None, None])  # nested same tag, so the end tag matches correctly
        if tag in ("br", "p", "li") and self._stack:
            for s in self._stack:
                if s[2] is not None:
                    s[2].append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                t, prop, buf = self._stack.pop(i)
                if prop and buf is not None:
                    self.props.setdefault(prop, []).append("".join(buf))
                break

    def handle_data(self, d):
        if self._in_title:
            self.title += d
        for s in self._stack:
            if s[2] is not None:
                s[2].append(d)


def parse_html(text, url=""):
    """HTML page -> recipe fields. 'found' says how complete the result is: recipe, partial or link."""
    for block in LD.findall(text):
        data = _loads(html.unescape(block) if "&quot;" in block[:200] else block)
        r = find_recipe(data)
        if r:
            rec = from_schema(r, url)
            if rec["title"] or rec["ingredients"]:
                rec["found"] = "recipe" if rec["ingredients"] else "partial"
                if not rec["title"]:
                    rec["title"] = _page_title(text)
                return rec
    p = _Page()
    try:
        p.feed(text)
    except Exception:
        pass
    props = p.props
    ingr = [one_line(x) for x in (props.get("recipeIngredient") or props.get("ingredients") or [])]
    ingr = [x for x in ingr if x]
    steps = []
    for x in props.get("recipeInstructions") or []:
        steps.extend(s for s in (y.strip() for y in clean(x).split("\n")) if s)
    title = one_line((props.get("name") or [""])[0]) if ingr else ""
    title = title or one_line(p.meta.get("og:title") or p.title)
    rec = {
        "title": title[:200],
        "description": clean(p.meta.get("og:description") or p.meta.get("description"))[:2000],
        "ingredients": ingr[:200],
        "instructions": steps[:200],
        "yieldText": yield_text(props.get("recipeYield")),
        "servings": servings_of(props.get("recipeYield")),
        "prepMin": minutes((props.get("prepTime") or [None])[0]),
        "cookMin": minutes((props.get("cookTime") or [None])[0]),
        "totalMin": minutes((props.get("totalTime") or [None])[0]),
        "tags": [],
        "author": "",
        "imageUrls": _image_urls((props.get("image") or []) + [p.meta.get("og:image") or p.meta.get("twitter:image") or ""], url),
        "sourceUrl": url,
        "site": site_name(url),
        "found": "recipe" if ingr else "link",
    }
    return rec


def _page_title(text):
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    return one_line(m.group(1))[:200] if m else ""


def from_url(url):
    data, final, ctype = fetch(url)
    if "json" in ctype:
        try:
            r = find_recipe(json.loads(data))
            if r:
                rec = from_schema(r, url)
                rec["found"] = "recipe"
                return rec
        except ValueError:
            pass
    rec = parse_html(decode(data, ctype), final or url)
    rec["sourceUrl"] = url if not final else final
    rec["site"] = site_name(rec["sourceUrl"])
    if not rec["title"]:
        rec["title"] = rec["site"]
    return rec


# ---------------------------------------------------------------- plain text and markdown recipes

HEAD = re.compile(r"^\s*(#+\s*)?(ingredients?|what you.ll need|you will need|directions|instructions|method|steps|preparation|notes?)\s*:?\s*$", re.I)


def from_text(text, title=""):
    """A typed or pasted recipe (or a .txt/.md file). Finds Ingredients / Directions sections when they exist."""
    lines = [l.rstrip() for l in (text or "").replace("\r", "").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not title and lines:
        first = lines[0].strip().lstrip("#").strip()
        if first and not HEAD.match(lines[0]) and len(first) <= 120:
            title = first
            lines = lines[1:]
    section, desc, ingr, steps, notes = "desc", [], [], [], []
    for raw in lines:
        m = HEAD.match(raw)
        if m:
            w = m.group(2).lower()
            section = "ingr" if w.startswith(("ingredient", "what", "you")) else "notes" if w.startswith("note") else "steps"
            continue
        line = raw.strip()
        if not line:
            continue
        bare = re.sub(r"^([-*•▢☐□]|\[\s?\]|\d+[.)])\s+", "", line)
        if section == "ingr":
            ingr.append(bare)
        elif section == "steps":
            steps.append(bare)
        elif section == "notes":
            notes.append(line)
        else:
            desc.append(line)
    if not ingr and not steps:
        # No headings: list-looking lines are ingredients, longer sentences are steps.
        for line in desc:
            bare = re.sub(r"^([-*•]|\d+[.)])\s+", "", line)
            (ingr if len(bare) < 70 and re.match(r"^[\d½¼¾⅓⅔⅛]|^[-*•]", line) else steps).append(bare)
        desc = []
    return {
        "title": title[:200], "description": "\n".join(desc)[:2000], "ingredients": ingr[:200],
        "instructions": steps[:200], "notes": "\n".join(notes)[:4000], "tags": [], "imageUrls": [],
        "found": "recipe" if ingr else "partial",
    }


def url_from_shortcut(text):
    """.url / .webloc / .desktop bookmark files -> the link inside."""
    m = re.search(r"^\s*URL\s*=\s*(\S+)", text, re.M | re.I) or re.search(r"<string>(https?://[^<]+)</string>", text)
    if m:
        return html.unescape(m.group(1).strip())
    m = re.search(r"https?://\S+", text)
    return m.group(0) if m else None


def title_from_filename(name):
    base = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name)
    base = re.sub(r"[_]+|(?<=\w)-(?=\w)", " ", base)
    base = re.sub(r"\s+", " ", base).strip()
    return base[:1].upper() + base[1:] if base else name
