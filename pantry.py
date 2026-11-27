"""Pantry inventory: reads grocery receipts and item photos on your server.

Receipts
  1. A local vision model through Ollama (optional, best): set VISION_MODEL in /etc/recipe-box.env.
  2. Claude (optional): set ANTHROPIC_API_KEY.
  3. Tesseract text recognition (installed by install.sh, works on any CPU). Store abbreviations
     like "GV WHL MLK" are expanded from a built-in list; you can fix names before adding.

Item photos
  - The barcode is read (in the browser when it supports it, otherwise with zbar on the server)
    and looked up on Open Food Facts, a free open food database, then UPCitemdb.
  - Without a barcode: the vision model or Claude names the item; with Tesseract only, the
    largest words on the label are offered as suggestions.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

import groceries

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
VISION_MODEL = os.environ.get("VISION_MODEL", "").strip()
API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
UA = "RecipeBox/1.0 (personal pantry; self-hosted)"

LOCATIONS = ["Pantry", "Fridge", "Freezer", "Spice rack", "Household", "Other"]
HOUSEHOLD = re.compile(r"\b(paper towels?|toilet paper|bath tissue|tissues?|napkins|detergent|bleach|soap|dish|sponges?|trash bags?|"
                       r"garbage bags?|foil|plastic wrap|zip ?lock|ziploc|storage bags|batter(y|ies)|light ?bulbs?|shampoo|conditioner|"
                       r"toothpaste|deodorant|cleaner|wipes|lysol|clorox|dryer sheets|fabric softener|pet food|dog food|cat food|litter)\b", re.I)
FRIDGE_WORDS = re.compile(r"\b(milk|cream|yogu?rt|cheese|butter|eggs?|tofu|hummus|salsa|juice|deli|ham|turkey breast|bacon|"
                          r"lettuce|spinach|berries|strawberr|blueberr|grapes|cilantro|parsley|celery|carrots|broccoli|kale|tortillas?)\b", re.I)


def status():
    return {"ocr": bool(shutil.which("tesseract")), "barcode": bool(shutil.which("zbarimg")), "vision": VISION_MODEL, "claude": bool(API_KEY)}


def location_for(name, aisle=None, frozen=False):
    n = name or ""
    if frozen or re.search(r"\bfrozen\b|\bice cream\b", n, re.I):
        return "Freezer"
    if HOUSEHOLD.search(n):
        return "Household"
    a = aisle or groceries.aisle(n)
    if a in ("Meat & seafood", "Dairy & eggs") or FRIDGE_WORDS.search(n):
        return "Fridge"
    if a == "Spices":
        return "Spice rack"
    if a == "Frozen":
        return "Freezer"
    return "Pantry"


def category_for(name):
    if HOUSEHOLD.search(name or ""):
        return "Household"
    return groceries.aisle(name or "")


def item_key(name):
    return groceries.key_name(name or "") if name else ""


# ---------------------------------------------------------------- receipt text

ABBR = {
    "WHL": "whole", "WHOLE": "whole", "MLK": "milk", "MIK": "milk", "ORG": "organic", "ORGNC": "organic", "BNLS": "boneless",
    "SKNLS": "skinless", "SKLS": "skinless", "CHKN": "chicken", "CHCKN": "chicken", "CKN": "chicken", "BRST": "breast",
    "BRSTS": "breasts", "THGH": "thighs", "THGHS": "thighs", "GRD": "ground", "GRND": "ground", "BF": "beef", "BEEF": "beef",
    "TKY": "turkey", "TRKY": "turkey", "PRK": "pork", "SAUS": "sausage", "SSG": "sausage", "BCN": "bacon",
    "TOM": "tomatoes", "TOMS": "tomatoes", "TOMATO": "tomatoes", "POT": "potatoes", "POTS": "potatoes", "POTATO": "potatoes",
    "RSST": "russet", "ONIO": "onions", "ONION": "onions", "ONIONS": "onions", "YLW": "yellow", "YEL": "yellow", "RD": "red",
    "GRN": "green", "WHT": "white", "BAN": "bananas", "BANANA": "bananas", "APPL": "apples", "APLS": "apples", "STRWB": "strawberries",
    "STRAWB": "strawberries", "BLUEB": "blueberries", "BLBRY": "blueberries", "AVOC": "avocados", "AVO": "avocados", "LMN": "lemons",
    "LMNS": "lemons", "LIME": "limes", "LTTC": "lettuce", "LETT": "lettuce", "ROM": "romaine", "SPIN": "spinach", "SPNCH": "spinach",
    "BROC": "broccoli", "BRCLI": "broccoli", "CARR": "carrots", "CRRT": "carrots", "CELRY": "celery", "CUC": "cucumber",
    "CUKE": "cucumber", "PEPR": "pepper", "PPR": "pepper", "PEPS": "peppers", "BELL": "bell", "MUSH": "mushrooms", "MSHRM": "mushrooms",
    "GARL": "garlic", "GRLC": "garlic", "CILANT": "cilantro", "CHS": "cheese", "CHSE": "cheese", "CHED": "cheddar", "CHEDR": "cheddar",
    "MOZZ": "mozzarella", "MOZ": "mozzarella", "PARM": "parmesan", "SHRD": "shredded", "SHRED": "shredded", "SLCD": "sliced",
    "SLC": "sliced", "YOG": "yogurt", "YGRT": "yogurt", "YOGRT": "yogurt", "GRK": "greek", "BTR": "butter", "BUTR": "butter",
    "UNSLTD": "unsalted", "SLTD": "salted", "EGG": "eggs", "EGGS": "eggs", "LG": "large", "LRG": "large", "XL": "extra large",
    "DZ": "dozen", "DOZ": "dozen", "BRD": "bread", "BRED": "bread", "WW": "whole wheat", "WHT BRD": "white bread", "CRM": "cream",
    "SR": "sour", "HVY": "heavy", "WHPG": "whipping", "HALF&HALF": "half and half", "PB": "peanut butter", "OJ": "orange juice",
    "JCE": "juice", "JC": "juice", "APL": "apple", "CRN": "corn", "FRZ": "frozen", "FRZN": "frozen", "FZN": "frozen", "VEG": "vegetables",
    "VEGS": "vegetables", "MXD": "mixed", "BNS": "beans", "BLK": "black", "PNTO": "pinto", "KDNY": "kidney", "RICE": "rice",
    "PSTA": "pasta", "SPAG": "spaghetti", "SPGHTI": "spaghetti", "SCE": "sauce", "SAUC": "sauce", "MAC": "macaroni", "CHSE": "cheese",
    "FLR": "flour", "AP": "all-purpose", "SGR": "sugar", "SUG": "sugar", "BRN": "brown", "GRAN": "granulated", "PWD": "powdered",
    "PWDR": "powder", "BKG": "baking", "SODA": "soda", "VAN": "vanilla", "XTRCT": "extract", "OIL": "oil", "OLV": "olive", "EVOO": "extra virgin olive oil",
    "VEG OIL": "vegetable oil", "CNOLA": "canola", "VNGR": "vinegar", "VINEG": "vinegar", "BRTH": "broth", "STK": "stock",
    "CHIX": "chicken", "SOUP": "soup", "CRL": "cereal", "CEREAL": "cereal", "OATML": "oatmeal", "OATS": "oats", "GRNLA": "granola",
    "CRKR": "crackers", "CRKRS": "crackers", "CHPS": "chips", "CHIPS": "chips", "TORT": "tortillas", "TRTLA": "tortillas",
    "TORTL": "tortillas", "COF": "coffee", "COFF": "coffee", "GRND COF": "ground coffee", "TEA": "tea", "WTR": "water", "SPRKLG": "sparkling",
    "PPR TWL": "paper towels", "PAPR": "paper", "TWL": "towels", "TWLS": "towels", "BATH TISS": "bath tissue", "TP": "toilet paper",
    "DTRG": "detergent", "DTRGNT": "detergent", "LNDRY": "laundry", "DSH": "dish", "SP": "soap", "TRSH": "trash", "BGS": "bags",
    "ALUM": "aluminum", "FL": "foil", "KETCH": "ketchup", "KTCHP": "ketchup", "MAYO": "mayonnaise", "MUST": "mustard", "MSTRD": "mustard",
    "HNY": "honey", "SYRP": "syrup", "MPL": "maple", "JLY": "jelly", "JAM": "jam", "PNUT": "peanut", "ALMD": "almond", "ALMND": "almond",
    "CKIE": "cookies", "CKIES": "cookies", "CHOC": "chocolate", "CHOCO": "chocolate", "ICE CRM": "ice cream", "ICECRM": "ice cream",
    "PIZZ": "pizza", "PZZA": "pizza", "SALM": "salmon", "SLMN": "salmon", "SHRMP": "shrimp", "TUNA": "tuna", "FLT": "fillet", "FLTS": "fillets",
    "GAL": "gallon", "HG": "half gallon", "QT": "quart", "PT": "pint", "CT": "count", "PK": "pack", "OZ": "oz", "LB": "lb", "LBS": "lb",
    "ZUCC": "zucchini", "ZUCH": "zucchini", "SQSH": "squash", "SWT": "sweet", "SWEET": "sweet", "BLUBRY": "blueberries",
}
STORE_BRANDS = {"GV", "MM", "KS", "KIRK", "KIRKLAND", "KRO", "KROGER", "KRGR", "SIMPTRTH", "HEB", "HYVEE", "HY-VEE", "MRKT",
                "PS", "PRIVATE", "SELECTION", "365", "WFM", "TJ", "TJS", "GG", "GOOD&GATHER", "UP&UP", "MKSIDE", "MRKTSIDE",
                "SIGNATURE", "SIG", "LUCERNE", "FOOD", "CLUB", "FC", "BEST", "CHOICE", "ALDI", "SPARTAN", "MEIJER", "PUBLIX", "PBX"}
SKIP = re.compile(r"\b(sub\s*-?\s*total|total|tax|balance|change|cash|visa|master\s*card|mastercard|amex|discover|debit|credit|"
                  r"tend(ered)?|payment|auth|approval|approved|ref(erence)?\s*#?|acct|account|card\s*#?|chip|contactless|"
                  r"you saved|savings|saved|discount|coupon|promo|reward|points|member|loyalty|bottle dep|deposit|crv|"
                  r"items? sold|# ?items|item count|store\s*#|st#|op#|te#|tr#|cashier|thank|receipt|survey|www\.|\.com|"
                  r"price you pay|regular price|instant savings|mfr|vndr|bag fee|bag credit|ebt|snap|cpn|disc)\b", re.I)
PRICE = re.compile(r"(-?\$?\s?\d{1,4}[.,]\d[/|'’]?\d)\s*(-)?\s*[A-Z*#]{0,3}\s*$")  # tolerates a stray mark Tesseract adds ("9.8/7")
QTY_AT = re.compile(r"^\s*(\d{1,3})\s*(?:@|at|x)\s*\$?(?:\d+\s*(?:/|for)\s*)?\$?\d+[.,]\d{2}", re.I)
WEIGHT = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(lb|lbs|kg|oz)\b\s*(?:@|at|x)?", re.I)
DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})\b")


def expand(name):
    """'GV WHL MLK 1GAL' -> 'Whole milk' (size returned separately)."""
    s = re.sub(r"(\d)[0O]Z\b", r"\1 OZ", name, flags=re.I)  # "15OZ", or "150Z" as Tesseract often reads it
    s = re.sub(r"\b\d{5,}\b", " ", s)            # item codes / UPCs
    s = re.sub(r"[^A-Za-z0-9&%/. -]", " ", s)
    size = ""
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(GAL|HG|QT|PT|OZ|FL ?OZ|LB|LBS|CT|PK|L|ML|G|KG|DZ)\b", s, re.I)
    if m:
        size = f"{m.group(1)} {ABBR.get(m.group(2).upper().replace(' ', ''), m.group(2).lower())}"
        s = s[:m.start()] + " " + s[m.end():]
    if not size:
        m = re.search(r"\b(GAL|HG|DZ)\b", s, re.I)
        if m:
            size = {"GAL": "1 gallon", "HG": "half gallon", "DZ": "1 dozen"}[m.group(1).upper()]
    s = re.sub(r"\b(GAL|HG|DZ)\b", " ", s, flags=re.I)
    toks = [t for t in re.split(r"\s+", s.strip()) if t]
    while toks and toks[0].upper() in STORE_BRANDS:
        toks.pop(0)
    out, i = [], 0
    while i < len(toks):
        two = (toks[i] + " " + toks[i + 1]).upper() if i + 1 < len(toks) else ""
        if two and two in ABBR:
            out.append(ABBR[two])
            i += 2
            continue
        t = toks[i]
        u = t.upper().strip(".")
        if u in ABBR:
            out.append(ABBR[u])
        elif re.fullmatch(r"\d+%", u):
            out.append(u)
        elif re.fullmatch(r"[A-Z]{1,2}", u) and u not in ("OJ", "PB"):
            pass  # stray flags/letters
        else:
            out.append(t.lower())
        i += 1
    words = " ".join(out).split()
    # "milk whole" style (receipts often put the noun first) is left as printed
    dedup = []
    for w in words:
        if not dedup or dedup[-1] != w:
            dedup.append(w)
    name = " ".join(dedup).strip(" .-/")
    return (name[:1].upper() + name[1:]) if name else "", size


def parse_receipt_text(text):
    lines = [re.sub(r"\s+", " ", l).strip() for l in (text or "").splitlines()]
    lines = [l for l in lines if l]
    store = ""
    for l in lines[:6]:
        if re.search(r"[A-Za-z]{3,}", l) and not DATE.search(l) and not re.search(r"\d{3}[-) ]\d{3}", l) and len(l) < 40:
            store = re.sub(r"[^A-Za-z0-9&' .-]", "", l).strip().title()
            break
    date = ""
    for l in lines:
        m = DATE.search(l)
        if m:
            mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            y = y + 2000 if y < 100 else y
            if 1 <= mo <= 12 and 1 <= d <= 31 and 2000 < y < 2100:
                date = f"{y:04d}-{mo:02d}-{d:02d}"
                break
    items = []
    stop = False
    pending = None
    for l in lines:
        if stop:
            break
        if re.search(r"\b(sub\s*-?\s*total|total)\b", l, re.I) and PRICE.search(l):
            stop = True  # items end at the subtotal
            continue
        mq = QTY_AT.match(l)
        mw = WEIGHT.match(l)
        if (mq or mw) and (items or pending) and not re.search(r"[A-Za-z]{4,}", re.sub(r"\b(lb|lbs|kg|oz|at|for)\b", "", l, flags=re.I)):
            if pending:  # "BANANAS" on one line, "2.31 lb @ 0.59 /lb 1.36" on the next
                name, size = expand(pending)
                pending = None
                if len(name) >= 2:
                    pm = PRICE.search(l)
                    items.append({"name": name, "raw": l[:80], "qty": 1, "unit": "", "size": size,
                                  "price": float(re.sub(r"[$ /|'’]", "", pm.group(1)).replace(",", ".")) if pm else None})
            if mq:
                items[-1]["qty"] = int(mq.group(1))
            else:
                items[-1]["qty"] = round(float(mw.group(1).replace(",", ".")), 2)
                items[-1]["unit"] = {"lbs": "lb"}.get(mw.group(2).lower(), mw.group(2).lower())
            continue
        m = PRICE.search(l)
        if not m:
            pending = l if re.search(r"[A-Za-z]{3,}", l) and not SKIP.search(l) and not DATE.search(l) else None
            continue
        pending = None
        price_txt = m.group(1)
        if m.group(2) or price_txt.startswith("-"):
            continue  # discounts are negative
        name_part = l[:m.start()].strip()
        if not re.search(r"[A-Za-z]{2,}", name_part) or SKIP.search(name_part):
            continue
        qty = 1
        mq2 = re.match(r"^(\d{1,2})\s+(?=[A-Za-z])", name_part)
        if mq2 and int(mq2.group(1)) < 20:
            qty = int(mq2.group(1))
            name_part = name_part[mq2.end():]
        name, size = expand(name_part)
        if len(name) < 2:
            continue
        try:
            price = float(re.sub(r"[$ /|'’]", "", price_txt).replace(",", "."))
        except ValueError:
            price = None
        items.append({"name": name, "raw": l[:80], "qty": qty, "unit": "", "size": size, "price": price})
    # the same thing scanned twice becomes one line
    merged = []
    for it in items:
        prev = next((x for x in merged if x["name"].lower() == it["name"].lower() and x["size"] == it["size"] and not x["unit"] and not it["unit"]), None)
        if prev:
            prev["qty"] += it["qty"]
            if prev["price"] is not None and it["price"] is not None:
                prev["price"] = round(prev["price"] + it["price"], 2)
        else:
            merged.append(it)
    return {"store": store, "date": date, "items": merged}


# ---------------------------------------------------------------- engines

def _prep(path, threshold=False):
    try:
        from PIL import Image, ImageOps, ImageFilter
    except ImportError:
        return path
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("L")
        if max(im.size) < 2400:
            k = 2400 / max(im.size)
            im = im.resize((int(im.width * k), int(im.height * k)))
        im = ImageOps.autocontrast(im, cutoff=2).filter(ImageFilter.SHARPEN)
        if threshold:
            im = im.point(lambda v: 255 if v > 150 else 0)
        out = path + (".t.png" if threshold else ".g.png")
        im.save(out)
    return out


def tesseract(path, psm="4"):
    r = subprocess.run(["tesseract", path, "stdout", "--psm", psm, "-l", "eng"], capture_output=True, text=True, timeout=120)
    return r.stdout


def _write_images(images_b64, d):
    paths = []
    for i, b64 in enumerate(images_b64):
        p = os.path.join(d, f"p{i}.jpg")
        with open(p, "wb") as f:
            f.write(base64.b64decode(b64))
        paths.append(p)
    return paths


def _json_from(text):
    a, b = text.find("{"), text.rfind("}")
    return json.loads(text[a:b + 1])


def ask_vision(prompt, images_b64):
    body = json.dumps({"model": VISION_MODEL, "stream": False, "format": "json", "options": {"temperature": 0},
                       "messages": [{"role": "user", "content": prompt, "images": images_b64}]}).encode()
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=body, headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        j = json.load(r)
    return _json_from((j.get("message") or {}).get("content", ""))


def ask_claude(prompt, images_b64):
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}} for b in images_b64]
    content.append({"type": "text", "text": prompt})
    body = json.dumps({"model": CLAUDE_MODEL, "max_tokens": 4000, "messages": [{"role": "user", "content": content}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body,
                                 headers={"content-type": "application/json", "x-api-key": API_KEY, "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=120) as r:
        j = json.load(r)
    return _json_from("".join(c.get("text", "") for c in j.get("content", []) if c.get("type") == "text"))


RECEIPT_PROMPT = """You read grocery store receipts for a home pantry inventory. The images are one receipt (maybe in parts, top to bottom).
List every purchased item. Skip subtotals, totals, tax, discounts, coupons, bag fees and payment lines.
For each item give a plain, readable generic name with store abbreviations expanded (e.g. "GV WHL MLK GAL" -> "Whole milk",
"BNLS SKNLS CHKN BRST" -> "Boneless skinless chicken breast"), no store brand names.
Answer with JSON only:
{"store":"store name or empty","date":"YYYY-MM-DD or empty",
 "items":[{"name":"...","brand":"brand if it's a name brand, else empty","size":"package size like 1 gal or 16 oz, or empty",
 "qty":number of packages (or pounds for items sold by weight),"unit":"lb or kg for items sold by weight, else empty","price":number or null}]}"""

ITEM_PROMPT = """This photo shows one grocery or household item for a home pantry inventory.
Answer with JSON only: {"name":"plain generic product name, e.g. Black beans","brand":"brand or empty","size":"package size or empty",
"expires":"best-by or expiration date printed on it as YYYY-MM-DD, or empty","frozen":true if it is a frozen food}"""


def _clean_receipt(v, engine):
    items = []
    for it in v.get("items") or []:
        if not isinstance(it, dict) or not str(it.get("name", "")).strip():
            continue
        try:
            qty = float(it.get("qty") or 1)
        except (TypeError, ValueError):
            qty = 1
        try:
            price = float(it["price"]) if it.get("price") not in (None, "") else None
        except (TypeError, ValueError):
            price = None
        items.append({"name": str(it["name"]).strip()[:80], "brand": str(it.get("brand") or "").strip()[:40],
                      "size": str(it.get("size") or "").strip()[:30], "qty": int(qty) if qty == int(qty) else round(qty, 2),
                      "unit": str(it.get("unit") or "").strip().lower()[:6], "price": price, "raw": ""})
    date = str(v.get("date") or "")
    return {"engine": engine, "store": str(v.get("store") or "")[:60], "date": date if re.fullmatch(r"\d{4}-\d\d-\d\d", date) else "", "items": items}


def read_receipt(images_b64):
    errors = []
    if VISION_MODEL:
        try:
            return _clean_receipt(ask_vision(RECEIPT_PROMPT, images_b64), f"vision model ({VISION_MODEL})")
        except Exception as e:
            errors.append(f"vision model: {str(e)[:120]}")
    if API_KEY:
        try:
            return _clean_receipt(ask_claude(RECEIPT_PROMPT, images_b64), "Claude")
        except Exception as e:
            errors.append(f"Claude: {str(e)[:120]}")
    if not shutil.which("tesseract"):
        errors.append("Tesseract is not installed (sudo apt install tesseract-ocr)")
        raise RuntimeError("; ".join(errors))
    best = None
    with tempfile.TemporaryDirectory() as d:
        paths = _write_images(images_b64, d)
        for variant in (False, True):
            text = "\n".join(tesseract(_prep(p, variant)) for p in paths)
            out = parse_receipt_text(text)
            if not best or len(out["items"]) > len(best["items"]):
                best, best["text"] = out, text
            if len(out["items"]) >= 3:
                break
    best["engine"] = "Tesseract text recognition"
    if errors:
        best["note"] = "; ".join(errors) + " — used Tesseract instead"
    best["text"] = best.get("text", "")[:4000]
    return best


# ---------------------------------------------------------------- barcodes and products

def scan_barcode(images_b64):
    if not shutil.which("zbarimg"):
        return ""
    with tempfile.TemporaryDirectory() as d:
        for p in _write_images(images_b64, d):
            for path in (p, _prep(p)):
                try:
                    r = subprocess.run(["zbarimg", "--quiet", "--raw", path], capture_output=True, text=True, timeout=30)
                except Exception:
                    continue
                for line in r.stdout.split():
                    if re.fullmatch(r"\d{8,14}", line.strip()):
                        return line.strip()
    return ""


def _get_json(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


_cache = {}


def lookup_barcode(code, cache_get=None, cache_put=None):
    """Barcode -> {name, brand, size, category, imageUrl, source} or None."""
    code = re.sub(r"\D", "", code or "")
    if not code:
        return None
    key = "barcode:" + code
    hit = cache_get(key) if cache_get else _cache.get(key)
    if hit is not None:
        return json.loads(hit) if isinstance(hit, str) else hit
    found = None
    try:
        j = _get_json(f"https://world.openfoodfacts.org/api/v2/product/{code}.json?fields=product_name,generic_name,brands,quantity,categories_tags,image_front_small_url")
        p = j.get("product") if j.get("status") in (1, "1") or j.get("product") else None
        if p and (p.get("product_name") or p.get("generic_name")):
            cats = [c.split(":", 1)[-1].replace("-", " ") for c in p.get("categories_tags") or []]
            found = {"name": (p.get("product_name") or p.get("generic_name")).strip(), "brand": (p.get("brands") or "").split(",")[0].strip(),
                     "size": (p.get("quantity") or "").strip(), "categories": cats[:6], "imageUrl": p.get("image_front_small_url") or "",
                     "source": "Open Food Facts"}
    except Exception:
        pass
    if not found:
        try:
            j = _get_json(f"https://api.upcitemdb.com/prod/trial/lookup?upc={code}")
            it = (j.get("items") or [None])[0]
            if it and it.get("title"):
                found = {"name": it["title"].strip(), "brand": (it.get("brand") or "").strip(), "size": (it.get("size") or "").strip(),
                         "categories": [it.get("category", "")], "imageUrl": (it.get("images") or [""])[0], "source": "UPCitemdb"}
        except Exception:
            pass
    if found and found["brand"] and found["name"].lower().startswith(found["brand"].lower() + " "):
        found["name"] = found["name"][len(found["brand"]) + 1:]
    if cache_put:
        cache_put(key, json.dumps(found))
    else:
        _cache[key] = found
    return found


def label_suggestions(images_b64):
    """Tesseract only: the biggest words on the label, as name suggestions."""
    if not shutil.which("tesseract"):
        return []
    out = []
    with tempfile.TemporaryDirectory() as d:
        for p in _write_images(images_b64, d):
            g = _prep(p)
            try:
                r = subprocess.run(["tesseract", g, "stdout", "--psm", "11", "-l", "eng", "tsv"], capture_output=True, text=True, timeout=90)
            except Exception:
                continue
            words = []
            for row in r.stdout.splitlines()[1:]:
                c = row.split("\t")
                if len(c) < 12 or not c[11].strip():
                    continue
                try:
                    conf, h = float(c[10]), int(c[9])
                except ValueError:
                    continue
                w = re.sub(r"[^A-Za-z&'-]", "", c[11])
                if conf > 55 and len(w) >= 3:
                    words.append((h, int(c[2]), int(c[3]), int(c[4]), w))
            words.sort(reverse=True)
            # group the tallest words into lines
            for h, blk, par, ln, w in words[:12]:
                line = " ".join(x[4] for x in sorted((x for x in words if x[1:4] == (blk, par, ln)), key=lambda x: x[0], reverse=True))
                t = line.title()
                if t and t not in out and not re.search(r"\b(net|wt|oz|nutrition|facts|calories|ingredients)\b", t, re.I):
                    out.append(t)
    return out[:6]


def read_item(images_b64, code="", cache_get=None, cache_put=None):
    """Photo of an item (and maybe a barcode read in the browser) -> item fields."""
    code = re.sub(r"\D", "", code or "") or scan_barcode(images_b64)
    result = {"barcode": code, "name": "", "brand": "", "size": "", "expires": "", "suggestions": [], "source": ""}
    if code:
        p = lookup_barcode(code, cache_get, cache_put)
        if p:
            result.update({k: p.get(k, "") for k in ("name", "brand", "size", "imageUrl", "source")})
            frozen = any("frozen" in c for c in p.get("categories") or [])
            result["location"] = location_for(p["name"] + " " + " ".join(p.get("categories") or []), None, frozen)
    if not result["name"] or VISION_MODEL or API_KEY:
        v, engine = None, ""
        try:
            if VISION_MODEL:
                v, engine = ask_vision(ITEM_PROMPT, images_b64), f"vision model ({VISION_MODEL})"
            elif API_KEY:
                v, engine = ask_claude(ITEM_PROMPT, images_b64), "Claude"
        except Exception as e:
            result["note"] = f"Couldn't use {'the vision model' if VISION_MODEL else 'Claude'}: {str(e)[:100]}"
        if v:
            if not result["name"]:
                result.update({"name": str(v.get("name") or "")[:80], "brand": str(v.get("brand") or "")[:40],
                               "size": str(v.get("size") or "")[:30], "source": engine})
                result["location"] = location_for(result["name"], None, bool(v.get("frozen")))
            exp = str(v.get("expires") or "")
            if re.fullmatch(r"\d{4}-\d\d-\d\d", exp):
                result["expires"] = exp
        if not result["name"]:
            result["suggestions"] = label_suggestions(images_b64)
            result["source"] = "label text"
    if result["name"] and not result.get("location"):
        result["location"] = location_for(result["name"])
    return result


# ---------------------------------------------------------------- inventory records

def new_item(fields, now=None):
    now = now or time.time() * 1000
    name = str(fields.get("name") or "").strip()[:80] or "Item"
    try:
        qty = float(fields.get("qty") if fields.get("qty") not in (None, "") else 1)
    except (TypeError, ValueError):
        qty = 1
    loc = fields.get("location") if fields.get("location") in LOCATIONS else location_for(name)
    it = {"id": "k-" + os.urandom(6).hex(), "name": name, "brand": str(fields.get("brand") or "")[:40], "size": str(fields.get("size") or "")[:30],
          "qty": int(qty) if qty == int(qty) else round(qty, 2), "unit": str(fields.get("unit") or "")[:6], "location": loc,
          "category": category_for(name), "expires": fields.get("expires") or "", "barcode": str(fields.get("barcode") or "")[:14],
          "photo": fields.get("photo") or "", "store": str(fields.get("store") or "")[:60], "price": fields.get("price"),
          "boughtAt": fields.get("boughtAt") or "", "notes": str(fields.get("notes") or "")[:500], "createdAt": now, "key": item_key(name)}
    return it


def add_to_inventory(existing, incoming, now=None):
    """Adds incoming item fields to the inventory. A matching item (same barcode, or same name and location) gets its
    quantity raised instead of a second entry. Returns (changed or new records, number merged)."""
    now = now or time.time() * 1000
    live = [x for x in existing if not x.get("deleted")]
    out, merged = {}, 0
    for f in incoming:
        name = str(f.get("name") or "").strip()
        if not name:
            continue
        key = item_key(name)
        loc = f.get("location") if f.get("location") in LOCATIONS else location_for(name)
        match = None
        if f.get("barcode"):
            match = next((x for x in live if x.get("barcode") == f["barcode"]), None)
        if not match:
            match = next((x for x in live if x.get("key") == key and x.get("location") == loc and (x.get("unit") or "") == (f.get("unit") or "")), None)
        try:
            q = float(f.get("qty") if f.get("qty") not in (None, "") else 1)
        except (TypeError, ValueError):
            q = 1
        if match:
            m = out.get(match["id"]) or dict(match)
            total = float(m.get("qty") or 0) + q
            m["qty"] = int(total) if total == int(total) else round(total, 2)
            for k in ("expires", "store", "boughtAt", "price", "photo", "barcode", "size", "brand"):
                if f.get(k) and (k in ("expires", "store", "boughtAt", "price") or not m.get(k)):
                    m[k] = f[k]
            m.pop("low", None)
            out[m["id"]] = m
            merged += 1
        else:
            it = new_item({**f, "location": loc}, now)
            live.append(it)
            out[it["id"]] = it
    return list(out.values()), merged


def on_hand(items):
    """key -> total quantity of items in stock."""
    have = {}
    for x in items:
        if x.get("deleted") or not x.get("key"):
            continue
        try:
            q = float(x.get("qty") or 0)
        except (TypeError, ValueError):
            q = 0
        if q > 0:
            have[x["key"]] = have.get(x["key"], 0) + q
    return have


def pantry_match(key, have):
    """Shopping/ingredient key ('black bean|vol' or plain name key) -> quantity on hand, or 0.
    Matches whole names, and a pantry item whose name ends with the ingredient ('Great Northern beans' vs 'beans')."""
    k = key.split("|", 1)[0]
    if k in have:
        return have[k]
    for hk, q in have.items():
        if len(k) >= 4 and (hk.endswith(" " + k) or k.endswith(" " + hk)) and len(hk.split()) <= len(k.split()) + 2:
            return q
    return 0
