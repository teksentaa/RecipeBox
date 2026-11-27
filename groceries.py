"""Turns recipe ingredient lines into a combined shopping list.

  parse("1 1/2 cups all-purpose flour, sifted")
    -> {"qty": 1.5, "unit": "cup", "name": "all-purpose flour", "note": "sifted", ...}

Lines for the same ingredient are added together when their units can be converted
(teaspoons, tablespoons and cups; ounces, pounds and grams), and each item gets a store aisle.
"""
import hashlib
import re
import time

FRACTIONS = {"½": .5, "⅓": 1 / 3, "⅔": 2 / 3, "¼": .25, "¾": .75, "⅕": .2, "⅖": .4, "⅗": .6, "⅘": .8,
             "⅙": 1 / 6, "⅚": 5 / 6, "⅛": .125, "⅜": .375, "⅝": .625, "⅞": .875}

# canonical unit -> (family, size in the family's base unit). Volume base: ml. Weight base: g.
UNITS = {
    "tsp": ("vol", 4.92892), "tbsp": ("vol", 14.7868), "cup": ("vol", 236.588), "fl oz": ("vol", 29.5735),
    "pint": ("vol", 473.176), "quart": ("vol", 946.353), "gallon": ("vol", 3785.41), "ml": ("vol", 1.0), "l": ("vol", 1000.0),
    "oz": ("wt", 28.3495), "lb": ("wt", 453.592), "g": ("wt", 1.0), "kg": ("wt", 1000.0),
}
COUNT_UNITS = ["clove", "can", "jar", "package", "packet", "bag", "box", "bottle", "stick", "slice", "bunch", "head",
               "sprig", "stalk", "rib", "piece", "fillet", "sheet", "pinch", "dash", "handful", "loaf", "container", "carton",
               "envelope", "ear", "knob", "drop", "pint basket"]
ALIASES = {
    "teaspoon": "tsp", "teaspoons": "tsp", "tsp": "tsp", "tsps": "tsp", "tsp.": "tsp", "t": "tsp", "t.": "tsp",
    "tablespoon": "tbsp", "tablespoons": "tbsp", "tbsp": "tbsp", "tbsps": "tbsp", "tbsp.": "tbsp", "tbs": "tbsp", "tbs.": "tbsp",
    "tbl": "tbsp", "tbl.": "tbsp", "T": "tbsp", "T.": "tbsp",
    "cup": "cup", "cups": "cup", "c": "cup", "c.": "cup",
    "fluid ounce": "fl oz", "fluid ounces": "fl oz", "fl oz": "fl oz", "fl. oz.": "fl oz", "fl.oz.": "fl oz", "fl oz.": "fl oz",
    "pint": "pint", "pints": "pint", "pt": "pint", "quart": "quart", "quarts": "quart", "qt": "quart", "qt.": "quart",
    "gallon": "gallon", "gallons": "gallon", "gal": "gallon",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "millilitres": "ml", "mL": "ml",
    "l": "l", "liter": "l", "liters": "l", "litre": "l", "litres": "l", "L": "l",
    "oz": "oz", "oz.": "oz", "ounce": "oz", "ounces": "oz",
    "lb": "lb", "lb.": "lb", "lbs": "lb", "lbs.": "lb", "pound": "lb", "pounds": "lb", "#": "lb",
    "g": "g", "g.": "g", "gram": "g", "grams": "g", "gr": "g", "kg": "kg", "kilogram": "kg", "kilograms": "kg", "kgs": "kg",
    "pkg": "package", "pkg.": "package", "pkgs": "package", "packages": "package", "pk": "package",
}
for u in COUNT_UNITS:
    ALIASES.setdefault(u, u)
    ALIASES.setdefault(u + "s", u)
    ALIASES.setdefault(u + "es", u)
ALIASES["bunches"] = "bunch"
ALIASES["pinches"] = "pinch"
ALIASES["dashes"] = "dash"
ALIASES["loaves"] = "loaf"
ALIASES["boxes"] = "box"

SIZES = {"small", "medium", "large", "extra-large", "extra large", "jumbo", "big", "heaping", "heaped", "level", "scant", "generous", "good"}
PREP = ["finely", "roughly", "coarsely", "thinly", "thickly", "freshly", "lightly", "very", "well", "firmly",
        "chopped", "minced", "diced", "sliced", "grated", "shredded", "peeled", "crushed", "softened", "melted", "cubed",
        "halved", "quartered", "trimmed", "rinsed", "drained", "beaten", "sifted", "packed", "divided", "cooked", "uncooked",
        "julienned", "torn", "zested", "juiced", "seeded", "deveined", "pitted", "cored", "toasted", "warm", "cold", "chilled",
        "room-temperature", "at room temperature", "room temperature", "plus more", "or more", "optional", "for serving",
        "for garnish", "to taste", "as needed", "if needed"]
FILLER = re.compile(r"\b(of|about|approximately|approx\.?|roughly|around)\b", re.I)

# (pattern, aisle). First match wins, so specific phrases come before general words.
AISLES = [
    (r"\b(coconut|almond|oat|soy|evaporated|condensed|sweetened condensed) milk\b|\b(peanut|almond|cashew|apple|sunflower) butter\b|\bcream of (mushroom|chicken|tartar)\b", "Pantry"),
    (r"\b(chicken|beef|vegetable|veggie|bone) (broth|stock|bouillon)\b|\bbouillon\b|\bbroth\b|\bstock\b", "Pantry"),
    (r"\b(bell|poblano|jalape[nñ]o|serrano|anaheim|habanero|banana|shishito|chil[ei]) peppers?\b|\bjalape[nñ]os?\b", "Produce"),
    (r"\b(black|white|cayenne|red) pepper\b|\bpeppercorns?\b|\bpepper flakes\b|\bpaprika\b|\bcumin\b|\bcinnamon\b|\bnutmeg\b|"
     r"\bcloves? ground\b|\bground (cloves|ginger|coriander|allspice|cardamom|turmeric|mustard)\b|\bturmeric\b|\bchil[ei] powder\b|"
     r"\b(garlic|onion) (powder|salt)\b|\bdried (oregano|basil|thyme|rosemary|parsley|dill|sage)\b|\boregano\b|\bbay lea(f|ves)\b|"
     r"\bitalian seasoning\b|\bseasoning\b|\bcurry powder\b|\bgaram masala\b|\ballspice\b|\bcoriander\b|\bcardamom\b|\bsalt\b|\bspice\b|\bpepper$", "Spices"),
    (r"\bflour\b|\bsugar\b|\bbaking (soda|powder)\b|\byeast\b|\bvanilla\b|\bcocoa\b|\bchocolate chips?\b|\bchocolate\b|\bcornstarch\b|"
     r"\bmolasses\b|\bsprinkles\b|\bshortening\b|\bcornmeal\b|\bpowdered sugar\b|\bconfectioners\b|\bgelatin\b|\bmarshmallows?\b|\bpecans?\b|"
     r"\bwalnuts?\b|\balmonds?\b|\bcashews?\b|\bpeanuts?\b|\bpine nuts\b|\bnuts\b|\braisins\b|\bdried (fruit|cranberries|cherries)\b|\boats\b", "Baking"),
    (r"\bfrozen\b|\bice cream\b|\bpuff pastry\b|\bphyllo\b", "Frozen"),
    (r"\b(sour cream|cream cheese|heavy cream|whipping cream|half[- ]and[- ]half|buttermilk|milk|butter|cheese|cheddar|parmesan|"
     r"parmigiano|mozzarella|ricotta|feta|gouda|gruy[eè]re|provolone|monterey|swiss|yogu?rt|egg|eggs|creme fraiche|crème fraîche|ghee|cottage)\b", "Dairy & eggs"),
    (r"\b(chicken|beef|pork|turkey|lamb|veal|bacon|sausage|ham|prosciutto|pancetta|chorizo|steak|brisket|ribs?|ground meat|"
     r"salmon|tuna steak|cod|tilapia|halibut|shrimp|prawns|scallops|crab|lobster|fish|mussels|clams|anchov(y|ies) fillets)\b", "Meat & seafood"),
    (r"\b(bread|baguette|buns?|rolls?|tortillas?|pitas?|naan|bagels?|english muffins?|croissants?|brioche|breadcrumbs|panko)\b", "Bakery & bread"),
    (r"\b(onions?|shallots?|garlic|scallions?|green onions?|leeks?|tomato(es)?|potato(es)?|sweet potato(es)?|carrots?|celery|"
     r"lettuce|romaine|spinach|kale|arugula|cabbage|broccoli|cauliflower|zucchini|squash|cucumbers?|eggplant|mushrooms?|"
     r"avocados?|lemons?|limes?|oranges?|apples?|bananas?|berries|strawberr(y|ies)|blueberr(y|ies)|raspberr(y|ies)|grapes|"
     r"peach(es)?|pears?|mango(es)?|pineapple|cherr(y|ies)|corn on the cob|ears? of corn|ginger|cilantro|parsley|basil|mint|dill|"
     r"thyme|rosemary|sage|chives|herbs?|beets?|radish(es)?|asparagus|green beans|snap peas|brussels sprouts|bok choy|jicama|"
     r"fennel|okra|artichokes?|peppers?|chil(e|i|ies)|lemongrass|sprouts|microgreens)\b", "Produce"),
    (r"\b(wine|beer|juice|soda|coffee|tea|sparkling|club soda|tonic|vodka|rum|bourbon|whiskey|tequila|brandy|liqueur)\b", "Drinks"),
    (r"\b(oil|vinegar|rice|pasta|spaghetti|penne|macaroni|noodles|lasagna|orzo|couscous|quinoa|lentils|beans|chickpeas|"
     r"canned|tomato (paste|sauce)|crushed tomatoes|diced tomatoes|soy sauce|tamari|fish sauce|worcestershire|hot sauce|sriracha|"
     r"ketchup|mustard|mayonnaise|mayo|honey|maple syrup|syrup|peanut butter|jam|jelly|salsa|olives|capers|pickles|coconut milk|"
     r"tahini|miso|breadcrumbs|crackers|cereal|chips|broth|stock|sesame seeds|seeds|gochujang|curry paste|pesto|wine vinegar|"
     r"evaporated milk|condensed milk|tuna|sardines|anchov(y|ies)|nutritional yeast|cornflakes)\b", "Pantry"),
]
AISLE_ORDER = ["Produce", "Meat & seafood", "Dairy & eggs", "Bakery & bread", "Pantry", "Baking", "Spices", "Frozen", "Drinks", "Other"]

NUM = r"(?:\d+\s+\d+/\d+|\d+-\d+/\d+|\d+/\d+|\d+(?:\.\d+)?\s*[½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞]|\d*\.\d+|\d+(?:,\d{3})*|[½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞])"
WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "eleven": 11, "twelve": 12, "a dozen": 12, "dozen": 12, "half": .5, "a half": .5, "half a": .5, "a couple": 2, "couple": 2}


def number(s):
    s = s.strip().replace(",", "")
    if not s:
        return None
    if s in FRACTIONS:
        return FRACTIONS[s]
    m = re.fullmatch(r"(\d+)\s*([½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞])", s)
    if m:
        return int(m.group(1)) + FRACTIONS[m.group(2)]
    m = re.fullmatch(r"(\d+)[\s-]+(\d+)/(\d+)", s)
    if m:
        return int(m.group(1)) + int(m.group(2)) / max(1, int(m.group(3)))
    m = re.fullmatch(r"(\d+)/(\d+)", s)
    if m:
        return int(m.group(1)) / max(1, int(m.group(2)))
    try:
        return float(s)
    except ValueError:
        return WORDNUM.get(s.lower())


def singular(word):
    w = word
    if len(w) <= 3 or w.endswith(("ss", "us", "is", "ous")) or w in ("molasses", "hummus", "asparagus", "couscous", "swiss", "brussels", "oats", "greens", "grits", "sprinkles", "chives", "noodles", "peas"):
        return w
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("oes"):
        return w[:-2]
    if w in ("cloves", "olives", "chives", "knives"):
        return w[:-1] if w != "chives" else w
    if w.endswith("ves"):
        return w[:-3] + "f"
    if w.endswith(("ches", "shes", "xes", "sses")):
        return w[:-2]
    if w.endswith("s"):
        return w[:-1]
    return w


def parse(line):
    raw = re.sub(r"\s+", " ", (line or "").strip())
    s = raw.strip("-*•▢☐□ ").strip()
    s = re.sub(r"^\[\s?\]\s*", "", s)
    out = {"raw": raw, "qty": None, "qty2": None, "unit": None, "name": "", "note": "", "size": ""}
    if not s:
        return out
    # "Salt and pepper, to taste" -> no amount
    notes = []
    # pull out parentheses, but remember a package size like (14 oz) or (14.5-ounce)
    pack = None
    for p in re.findall(r"\(([^)]*)\)", s):
        m = re.match(rf"^\s*({NUM})\s*-?\s*([A-Za-z. ]+?)\.?\s*$", p)
        if m and ALIASES.get(m.group(2).strip().lower()) in UNITS:
            pack = (number(m.group(1)), ALIASES[m.group(2).strip().lower()])
        else:
            notes.append(p.strip())
    s = re.sub(r"\s*\([^)]*\)\s*", " ", s).strip()
    # amount, optional range
    m = re.match(rf"^({NUM})(?:\s*(?:-|–|—|to|or)\s*({NUM}))?\s*", s)
    if m:
        out["qty"] = number(m.group(1))
        out["qty2"] = number(m.group(2)) if m.group(2) else None
        s = s[m.end():]
    else:
        m = re.match(r"^(a dozen|half an?|a half|a couple(?: of)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen)\s+", s, re.I)
        if m:
            word = m.group(1).lower().replace(" of", "")
            if word in ("half a", "half an"):
                word = "half"
            out["qty"] = WORDNUM.get(word, 1)
            s = s[m.end():]
    # "14.5-ounce can" style
    m = re.match(rf"^({NUM})\s*-\s*([A-Za-z]+)\s+", s)
    if m and ALIASES.get(m.group(2).lower()) in UNITS:
        pack = (number(m.group(1)), ALIASES[m.group(2).lower()])
        s = s[m.end():]
    # size word before the unit ("1 large can")
    m = re.match(r"^(small|medium|large|extra[- ]large|jumbo|heaping|heaped|level|scant|generous|big)\s+", s, re.I)
    if m:
        out["size"] = m.group(1).lower()
        s = s[m.end():]
    # unit
    m = re.match(r"^(fl\.?\s?oz\.?|fluid ounces?|[A-Za-z]+\.?|#)(?=\s|$)", s)
    if m:
        tok = m.group(1)
        unit = ALIASES.get(tok) or ALIASES.get(tok.lower()) or ALIASES.get(re.sub(r"\s+", " ", tok.lower()))
        if unit and not (tok in ("T", "t") and out["qty"] is None):
            out["unit"] = unit
            s = s[m.end():].strip()
            s = re.sub(r"^of\s+", "", s, flags=re.I)
    if out["qty"] is not None and out["unit"] is None and pack:
        # "2 (14 oz) cans tomatoes" -> unit can, note 14 oz each; "1 (8 oz) cream cheese" -> 8 oz
        nxt = re.match(r"^([A-Za-z]+)\s+", s)
        if nxt and ALIASES.get(nxt.group(1).lower()) in COUNT_UNITS:
            out["unit"] = ALIASES[nxt.group(1).lower()]
            s = s[nxt.end():]
        else:
            out["qty"], out["unit"] = out["qty"] * pack[0], pack[1]
            pack = None
    if pack and out["unit"] in COUNT_UNITS:
        notes.insert(0, f"{fmt_qty(pack[0])} {pack[1]} each")
    # note after a comma, "to taste", "for serving"...
    if "," in s:
        s, rest = s.split(",", 1)
        notes.append(rest.strip())
    name = s.strip()
    for w in PREP:
        name = re.sub(rf"\b{re.escape(w)}\b", " ", name, flags=re.I)
    name = re.sub(r"\b(or|and|plus)\s*$", "", FILLER.sub(" ", name).strip(), flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" -,.;:")
    m = re.match(r"^(.*\S)\s+(cloves?|stalks?|sprigs?|heads?|ribs?)$", name, re.I)
    if m and out["unit"] is None and out["qty"] is not None:  # "2 garlic cloves" -> 2 clove garlic
        out["unit"], name = ALIASES[m.group(2).lower()], m.group(1)
    if not name:
        name = re.sub(r"\s+", " ", s).strip(" ,.") or raw
    out["name"] = name
    out["note"] = "; ".join(n for n in notes if n)[:120]
    if out["qty"] is not None and out["qty"] <= 0:
        out["qty"] = None
    return out


CHEESES = {"cheddar", "parmesan", "mozzarella", "feta", "ricotta", "swiss", "gouda", "provolone", "jack", "gruyere", "asiago",
           "pecorino", "romano", "havarti", "muenster", "colby", "brie", "fontina", "manchego", "halloumi", "paneer", "cotija"}


def key_name(name):
    n = name.lower()
    n = re.sub(r"\b(fresh|large|small|medium|extra[- ]virgin|organic|unsalted|salted|kosher|boneless|skinless|ripe|whole|raw|"
               r"all[- ]purpose|granulated|white|yellow|sweet|plain|good quality|store[- ]bought|homemade|low[- ]sodium|reduced[- ]sodium)\b", " ", n)
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    words = [w for w in n.split() if w]
    if not words:
        words = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split() or ["item"]
    words[-1] = singular(words[-1])
    if len(words) > 1 and words[-1] == "cheese" and words[-2] in CHEESES:
        words.pop()
    k = " ".join(words)
    syn = {"egg": "egg", "garlic clove": "garlic", "clove garlic": "garlic", "green onion": "scallion", "spring onion": "scallion",
           "confectioner sugar": "powdered sugar", "icing sugar": "powdered sugar", "olive oil": "olive oil",
           "sea salt": "salt", "table salt": "salt", "black pepper": "black pepper", "ground black pepper": "black pepper",
           "pepper": "black pepper", "cilantro leaf": "cilantro", "parsley leaf": "parsley", "flour": "flour", "sugar": "sugar"}
    return syn.get(k, k)


def aisle(name, unit=None):
    n = name.lower()
    if unit in ("can", "jar") and not re.search(r"\b(beer|soda|sparkling|tonic)\b", n):
        return "Pantry"
    for pat, a in AISLES:
        if re.search(pat, n):
            return a
    return "Other"


def family(unit):
    if unit in UNITS:
        return UNITS[unit][0]
    return unit or "each"


NICE = [(0, ""), (1 / 8, "1/8"), (1 / 4, "1/4"), (1 / 3, "1/3"), (3 / 8, "3/8"), (1 / 2, "1/2"), (5 / 8, "5/8"), (2 / 3, "2/3"),
        (3 / 4, "3/4"), (7 / 8, "7/8"), (1, "")]


def fmt_qty(q):
    if q is None:
        return ""
    whole = int(q)
    frac = q - whole
    best = min(NICE, key=lambda x: abs(x[0] - frac))
    if abs(best[0] - frac) <= 0.03 and (whole or best[1]):
        if best[0] == 1:
            return str(whole + 1)
        return f"{whole} {best[1]}".strip() if whole and best[1] else (best[1] or str(whole))
    if q >= 10:
        return str(round(q))
    return f"{q:.2f}".rstrip("0").rstrip(".")


PLURAL_UNITS = {"cup", "pint", "quart", "gallon", "clove", "can", "jar", "package", "packet", "bag", "box", "bottle", "stick",
                "slice", "bunch", "head", "sprig", "stalk", "rib", "piece", "fillet", "sheet", "pinch", "dash", "handful", "loaf",
                "container", "carton", "envelope", "ear", "knob", "drop"}


def fmt_unit(unit, q):
    if not unit:
        return ""
    if unit in PLURAL_UNITS and q is not None and q > 1:
        if unit in ("bunch", "box", "pinch", "dash"):
            return unit + "es"
        if unit == "loaf":
            return "loaves"
        return unit + "s"
    return unit


def best_unit(base, fam, used):
    """Pick a readable unit for a total in base units (ml or g), preferring the units the recipes used."""
    if fam == "vol":
        if "ml" in used or "l" in used:
            return ("l", base / 1000) if base >= 1000 else ("ml", base)
        ladder = ("gallon", "quart", "pint", "cup", "fl oz", "tbsp", "tsp")
        # the largest unit the recipes used that still reads well; a big pile of spoons moves up to cups
        allowed = [u for u in ladder if u in used] or ["cup", "tbsp", "tsp"]
        if base >= UNITS["cup"][1] * 0.5:
            allowed = sorted(set(allowed) | {"cup"}, key=ladder.index)
        elif base >= UNITS["tbsp"][1] * 4 and "tsp" in allowed:
            allowed = sorted(set(allowed) | {"tbsp"}, key=ladder.index)
        for u in allowed:
            q = base / UNITS[u][1]
            if q >= (0.25 if u in ("cup", "pint", "quart", "gallon") else 1):
                return u, q
        u = allowed[-1]
        return u, base / UNITS[u][1]
    if "g" in used or "kg" in used:
        return ("kg", base / 1000) if base >= 1000 else ("g", base)
    if base >= UNITS["lb"][1] * 0.99 and ("lb" in used or base >= UNITS["lb"][1] * 2):
        return "lb", base / UNITS["lb"][1]
    return "oz", base / UNITS["oz"][1]


def text_of(it):
    q = fmt_qty(it.get("qty"))
    if q and it.get("qty2"):
        q += "–" + fmt_qty(it["qty2"])
    u = fmt_unit(it.get("unit"), it.get("qty2") or it.get("qty"))
    return " ".join(x for x in (q, u, it.get("name", "")) if x).strip()


def combine(parsed_lines):
    """[(parsed, recipe title)] -> list of combined items (no check state)."""
    groups = {}
    order = []
    for p, title in parsed_lines:
        if not p.get("name"):
            continue
        kn = key_name(p["name"])
        fam = family(p["unit"])
        key = f"{kn}|{fam}"
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"key": key, "name": p["name"], "kname": kn, "fam": fam, "base": 0.0, "base2": 0.0, "count": 0.0,
                               "count2": 0.0, "hasQty": False, "units": set(), "unit": p["unit"], "from": [], "notes": []}
            order.append(key)
        if p["qty"] is not None:
            g["hasQty"] = True
            q2 = p["qty2"] if p["qty2"] else p["qty"]
            if fam in ("vol", "wt"):
                g["base"] += p["qty"] * UNITS[p["unit"]][1]
                g["base2"] += q2 * UNITS[p["unit"]][1]
                g["units"].add(p["unit"])
            else:
                g["count"] += p["qty"]
                g["count2"] += q2
        if title and title not in g["from"]:
            g["from"].append(title)
        if p.get("note") and p["note"] not in g["notes"] and len(g["notes"]) < 3:
            g["notes"].append(p["note"])
        if len(p["name"]) < len(g["name"]):
            g["name"] = p["name"]  # shortest wording reads best ("onion" over "yellow onion")
    items = []
    for key in order:
        g = groups[key]
        it = {"key": key, "name": g["name"], "qty": None, "qty2": None, "unit": None if g["fam"] in ("vol", "wt", "each") else g["fam"],
              "aisle": aisle(g["name"], g["unit"]), "from": g["from"], "note": "; ".join(g["notes"])[:160]}
        if g["hasQty"]:
            if g["fam"] in ("vol", "wt"):
                u, q = best_unit(g["base"], g["fam"], g["units"])
                it["unit"], it["qty"] = u, round(q, 3)
                if g["base2"] > g["base"] + 1e-9:
                    it["qty2"] = round(g["base2"] / UNITS[u][1], 3)
            else:
                it["qty"] = round(g["count"], 3)
                if g["count2"] > g["count"] + 1e-9:
                    it["qty2"] = round(g["count2"], 3)
        if it["name"] and it["unit"] is None and it["qty"] and it["qty"] > 1 and g["fam"] == "each":
            words = it["name"].split()
            if not words[-1].lower().endswith("s"):
                last = words[-1]
                words[-1] = last + ("es" if re.search(r"(ch|sh|x|o)$", last) and last.lower() not in ("avocado", "jalapeno", "jalapeño") else "s")
                if last.endswith("y") and not re.search(r"[aeiou]y$", last):
                    words[-1] = last[:-1] + "ies"
                it["name"] = " ".join(words)
        it["text"] = text_of(it)
        items.append(it)
    return items


def scale_parsed(p, factor):
    if factor == 1 or p.get("qty") is None:
        return p
    q = dict(p)
    q["qty"] = p["qty"] * factor
    if p.get("qty2"):
        q["qty2"] = p["qty2"] * factor
    return q


def is_staple(name, staples):
    kn = key_name(name)
    for s in staples or []:
        s = key_name(s.strip()) if s.strip() else ""
        if s and (kn == s or kn == s + " and black pepper" or (s == "salt" and kn.startswith("salt and"))):
            return True
    return False


def item_id(key):
    return "i-" + hashlib.sha1(key.encode()).hexdigest()[:12]


def rebuild(shopping, recipes, staples=None, now=None, in_pantry=None):
    """Recomputes shopping['items'] from shopping['recipes'] ({id, servings}) and shopping['extra'] (typed lines).

    Keeps each item's checked state and Tasks.org task. Items that disappear and were already sent to
    Tasks.org go into shopping['removed'] so the next sync deletes them there.
    """
    now = now or time.time() * 1000
    by_id = {r["id"]: r for r in recipes if isinstance(r, dict) and not r.get("deleted")}
    lines = []
    keep_recipes = []
    for entry in shopping.get("recipes") or []:
        r = by_id.get(entry.get("id"))
        if not r:
            continue
        keep_recipes.append(entry)
        base = r.get("servings") or 0
        want = entry.get("servings") or base
        factor = (want / base) if base and want else 1
        for line in r.get("ingredients") or []:
            if not isinstance(line, str) or line.strip().endswith(":") or not line.strip():
                continue  # section headings like "For the sauce:"
            lines.append((scale_parsed(parse(line), factor), r.get("title") or "Recipe"))
    for x in shopping.get("extra") or []:
        t = x.get("text") if isinstance(x, dict) else x
        if isinstance(t, str) and t.strip():
            lines.append((parse(t), ""))
    done = set(shopping.get("done") or [])
    fresh = [it for it in combine(lines) if it["key"] not in done]
    old = {it.get("key"): it for it in shopping.get("items") or [] if isinstance(it, dict)}
    removed = list(shopping.get("removed") or [])
    items = []
    for it in fresh:
        prev = old.pop(it["key"], None)
        it["id"] = item_id(it["key"])
        if prev:
            for k in ("checked", "changed", "uid", "href", "etag", "remoteText", "dismissed", "staple", "inPantry"):
                if k in prev:
                    it[k] = prev[k]
            if prev.get("aisleSet"):
                it["aisle"], it["aisleSet"] = prev["aisle"], True
            if prev.get("text") != it["text"]:
                it["changed"] = now
        else:
            it["checked"] = is_staple(it["name"], staples)
            it["changed"] = now
            if it["checked"]:
                it["staple"] = True
            elif in_pantry:
                have = in_pantry(it["key"])
                if have:
                    it["checked"], it["inPantry"] = True, have
        items.append(it)
    for prev in old.values():  # remote-only items (added in Tasks.org) stay until checked and cleared
        if prev.get("fromTasks") and prev.get("key") not in done:
            items.append(prev)
        elif prev.get("uid"):
            removed.append({"uid": prev["uid"], "href": prev.get("href")})
    shopping["recipes"] = keep_recipes
    shopping["items"] = sorted(items, key=lambda i: (AISLE_ORDER.index(i["aisle"]) if i["aisle"] in AISLE_ORDER else 99, i["name"].lower()))
    shopping["removed"] = removed[-500:]
    return shopping


def recipe_keys(recipe):
    return {k for k in (f"{key_name(p['name'])}|{family(p['unit'])}" for p in (parse(l) for l in recipe.get("ingredients") or [] if isinstance(l, str))) if not k.startswith("|")}


def clear_checked(shopping):
    """Hides checked items (they come back if their recipe is added again) and queues their tasks for deletion."""
    done = set(shopping.get("done") or [])
    keep = []
    for it in shopping.get("items") or []:
        if it.get("checked"):
            done.add(it["key"])
            if it.get("uid"):
                shopping.setdefault("removed", []).append({"uid": it["uid"], "href": it.get("href")})
        else:
            keep.append(it)
    shopping["items"] = keep
    shopping["done"] = sorted(done)[-2000:]
    shopping["extra"] = [x for x in shopping.get("extra") or [] if f"{key_name(parse(x.get('text', '')).get('name') or 'x')}|{family(parse(x.get('text', '')).get('unit'))}" not in done]
    return shopping


def clear_all(shopping):
    for it in shopping.get("items") or []:
        if it.get("uid"):
            shopping.setdefault("removed", []).append({"uid": it["uid"], "href": it.get("href")})
    shopping.update({"items": [], "recipes": [], "extra": [], "done": []})
    return shopping
