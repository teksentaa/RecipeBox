"""Talks to your Nextcloud: reads recipe files over WebDAV and keeps a Tasks.org grocery list in step over CalDAV.

Tasks.org syncs with Nextcloud task lists over CalDAV, so the app writes each shopping-list item
as a task (VTODO) in a Nextcloud list such as "Grocery". Tasks.org shows them on your phone, and
items you check off in either place are checked off in the other on the next sync.

Works with any CalDAV server (set CALDAV_URL), including Tasks.org's own cloud sync.
"""
import base64
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "oc": "http://owncloud.org/ns", "cs": "http://calendarserver.org/ns/",
      "ic": "http://apple.com/ns/ical/"}
PRODID = "-//Recipe Box//Shopping list//EN"


class DavError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class Client:
    def __init__(self, base_url, user, password, caldav_url=None, insecure=False, timeout=25):
        self.base = (base_url or "").rstrip("/")
        self.user, self.password = user or "", password or ""
        self.caldav_home = (caldav_url or (f"{self.base}/remote.php/dav/calendars/{urllib.parse.quote(self.user)}/" if self.base else "")).rstrip("/") + "/"
        self.timeout = timeout
        self.ctx = ssl._create_unverified_context() if insecure else None  # only for a self-signed Nextcloud on your own network
        token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        self.auth = f"Basic {token}"

    @property
    def files_ready(self):
        return bool(self.base and self.user and self.password)

    @property
    def tasks_ready(self):
        return bool(self.caldav_home.startswith("http") and self.user and self.password)

    # ---------------------------------------------------------------- HTTP
    def request(self, method, url, body=None, headers=None, limit=20_000_000):
        if isinstance(body, str):
            body = body.encode()
        h = {"Authorization": self.auth, "User-Agent": "RecipeBox/1"}
        h.update(headers or {})
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                return r.status, dict(r.headers), r.read(limit)
        except urllib.error.HTTPError as e:
            data = b""
            try:
                data = e.read(20000)
            except Exception:
                pass
            if e.code == 401:
                raise DavError("Nextcloud rejected the user name or app password", 401)
            return e.code, dict(e.headers or {}), data
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise DavError("Nextcloud's HTTPS certificate isn't trusted. Use its Tailscale address, or set NEXTCLOUD_INSECURE=1 for a self-signed certificate.")
            raise DavError(f"Could not reach {urllib.parse.urlparse(url).netloc}: {reason}")

    def absolute(self, href):
        return urllib.parse.urljoin(self.base + "/" if self.base else self.caldav_home, href)

    def propfind(self, url, props, depth="1"):
        body = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" '
                'xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/"><d:prop>' + props + "</d:prop></d:propfind>")
        st, _, data = self.request("PROPFIND", url, body, {"Depth": depth, "Content-Type": "application/xml; charset=utf-8"})
        if st == 404:
            raise DavError("Folder not found on Nextcloud", 404)
        if st != 207:
            raise DavError(f"Nextcloud answered {st} to a folder listing", st)
        return ET.fromstring(data)

    # ---------------------------------------------------------------- files (WebDAV)
    def files_root(self):
        return f"{self.base}/remote.php/dav/files/{urllib.parse.quote(self.user)}"

    def file_url(self, path):
        return self.files_root() + "/" + urllib.parse.quote(path.strip("/"))

    def list_dir(self, path):
        root = urllib.parse.urlparse(self.files_root()).path.rstrip("/")
        url = self.file_url(path) + "/"
        tree = self.propfind(url, "<d:resourcetype/><d:getcontenttype/><d:getcontentlength/><d:getlastmodified/><d:getetag/><oc:fileid/>")
        out = []
        for resp in tree.findall("d:response", NS):
            href = resp.findtext("d:href", "", NS)
            p = urllib.parse.unquote(urllib.parse.urlparse(href).path)
            rel = p[len(root):] if p.startswith(root) else p
            rel = "/" + rel.strip("/")
            if rel.rstrip("/") == ("/" + path.strip("/")).rstrip("/") or rel == "/" and not path.strip("/"):
                continue  # the folder itself
            prop = _ok_prop(resp)
            is_dir = prop is not None and prop.find("d:resourcetype/d:collection", NS) is not None
            out.append({
                "href": href, "path": rel, "name": rel.rsplit("/", 1)[-1], "dir": is_dir,
                "size": int(prop.findtext("d:getcontentlength", "0", NS) or 0) if prop is not None else 0,
                "type": prop.findtext("d:getcontenttype", "", NS) if prop is not None else "",
                "etag": (prop.findtext("d:getetag", "", NS) or "").strip('"') if prop is not None else "",
                "fileid": prop.findtext("oc:fileid", "", NS) if prop is not None else "",
            })
        return out

    def walk(self, path, max_depth=6, max_items=4000):
        out, queue = [], [(path, 0)]
        while queue and len(out) < max_items:
            p, depth = queue.pop(0)
            for e in self.list_dir(p):
                out.append(e)
                if e["dir"] and depth + 1 < max_depth:
                    queue.append((e["path"], depth + 1))
        return out[:max_items]

    def get_file(self, path, limit=20_000_000):
        st, h, data = self.request("GET", self.file_url(path), limit=limit + 1)
        if st != 200:
            raise DavError(f"Could not open {path} ({st})", st)
        if len(data) > limit:
            raise DavError(f"{path} is too large")
        return data

    def web_link(self, entry):
        if entry.get("fileid"):
            return f"{self.base}/f/{entry['fileid']}"
        d, _, name = entry["path"].rpartition("/")
        return f"{self.base}/index.php/apps/files/?dir={urllib.parse.quote(d or '/')}&scrollto={urllib.parse.quote(name)}"

    # ---------------------------------------------------------------- task lists (CalDAV)
    def task_lists(self, comp="VTODO"):
        """Task lists (comp=VTODO) or calendars that hold events (comp=VEVENT)."""
        tree = self.propfind(self.caldav_home, "<d:resourcetype/><d:displayname/><c:supported-calendar-component-set/><cs:getctag/>")
        lists = []
        for resp in tree.findall("d:response", NS):
            prop = _ok_prop(resp)
            if prop is None or prop.find("d:resourcetype/c:calendar", NS) is None:
                continue
            comps = [c.get("name") for c in prop.findall("c:supported-calendar-component-set/c:comp", NS)]
            if comps and comp not in comps:
                continue
            href = resp.findtext("d:href", "", NS)
            name = prop.findtext("d:displayname", "", NS) or urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1])
            lists.append({"href": href, "url": self.absolute(href), "name": name, "tasksOnly": comps == [comp]})
        return lists

    def create_list(self, name, comp="VTODO"):
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or ("grocery" if comp == "VTODO" else "meal-plan")
        url = self.caldav_home + slug + "/"
        body = ('<?xml version="1.0"?><c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:set><d:prop>'
                f"<d:displayname>{_xml(name)}</d:displayname>"
                f'<c:supported-calendar-component-set><c:comp name="{comp}"/></c:supported-calendar-component-set>'
                "</d:prop></d:set></c:mkcalendar>")
        st, _, data = self.request("MKCALENDAR", url, body, {"Content-Type": "application/xml; charset=utf-8"})
        if st not in (200, 201):
            if st == 405:  # already there: use it
                for l in self.task_lists(comp):
                    if l["url"].rstrip("/") == url.rstrip("/"):
                        return l
                raise DavError(f'Something named "{slug}" already exists on the server. Pick it from the list or choose another name.', st)
            raise DavError(f"Could not create the list ({st})", st)
        return {"href": urllib.parse.urlparse(url).path, "url": url, "name": name, "tasksOnly": True}

    def list_todos(self, list_url):
        body = ('<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                "<d:prop><d:getetag/><c:calendar-data/></d:prop>"
                '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VTODO"/></c:comp-filter></c:filter></c:calendar-query>')
        st, _, data = self.request("REPORT", list_url, body, {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if st == 404:
            raise DavError("The grocery list no longer exists on the server. Pick a list again in Settings.", 404)
        if st != 207:
            raise DavError(f"The task server answered {st} when reading the list", st)
        out = []
        for resp in ET.fromstring(data).findall("d:response", NS):
            prop = _ok_prop(resp)
            if prop is None:
                continue
            ics = prop.findtext("c:calendar-data", "", NS)
            if not ics:
                continue
            t = parse_vtodo(ics)
            if not t.get("uid"):
                continue
            t["href"] = resp.findtext("d:href", "", NS)
            t["etag"] = (prop.findtext("d:getetag", "", NS) or "").strip()
            out.append(t)
        return out

    def list_objects(self, cal_url, comp="VEVENT"):
        """Every item of one kind in a calendar: [{uid, href, etag}] (no contents)."""
        body = ('<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                "<d:prop><d:getetag/><c:calendar-data/></d:prop>"
                f'<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="{comp}"/></c:comp-filter></c:filter></c:calendar-query>')
        st, _, data = self.request("REPORT", cal_url, body, {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if st == 404:
            raise DavError("The meal plan calendar no longer exists on the server. Pick a calendar again in Settings.", 404)
        if st != 207:
            raise DavError(f"The calendar server answered {st} when reading the calendar", st)
        out = []
        for resp in ET.fromstring(data).findall("d:response", NS):
            prop = _ok_prop(resp)
            if prop is None:
                continue
            ics = re.sub(r"\r?\n[ \t]", "", prop.findtext("c:calendar-data", "", NS) or "")
            m = re.search(r"^UID:(.+)$", ics, re.M)
            if m:
                out.append({"uid": m.group(1).strip(), "href": resp.findtext("d:href", "", NS),
                            "etag": (prop.findtext("d:getetag", "", NS) or "").strip()})
        return out

    def put_todo(self, list_url, href, ics, etag=None, new=False):
        url = self.absolute(href) if href else list_url
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if new:
            headers["If-None-Match"] = "*"
        elif etag:
            headers["If-Match"] = etag
        st, h, _ = self.request("PUT", url, ics, headers)
        if st == 412:
            return None  # changed on the server since we read it; next sync settles it
        if st not in (200, 201, 204):
            raise DavError(f"The task server answered {st} when saving an item", st)
        return {k.lower(): v for k, v in h.items()}.get("etag", "")

    def delete_todo(self, href):
        st, _, _ = self.request("DELETE", self.absolute(href))
        if st not in (200, 204, 404, 410):
            raise DavError(f"The task server answered {st} when deleting an item", st)


def _ok_prop(resp):
    for ps in resp.findall("d:propstat", NS):
        if " 200 " in (ps.findtext("d:status", "", NS) + " "):
            return ps.find("d:prop", NS)
    return None


def _xml(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


# ---------------------------------------------------------------- iCalendar VTODO

def ics_escape(s):
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\n", "\\n")


def ics_unescape(s):
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), s or "")


def fold(line):
    b = line.encode()
    if len(b) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        e = ch.encode()
        if len(cur) + len(e) > (75 if not parts else 74):
            parts.append(cur.decode())
            cur = b""
        cur += e
    parts.append(cur.decode())
    return "\r\n ".join(parts)


def stamp(ms=None):
    t = datetime.fromtimestamp((ms or time.time() * 1000) / 1000, timezone.utc)
    return t.strftime("%Y%m%dT%H%M%SZ")


def parse_stamp(v):
    v = (v or "").strip()
    for f in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            return datetime.strptime(v, f).replace(tzinfo=timezone.utc).timestamp() * 1000
        except ValueError:
            pass
    return 0


def build_vtodo(uid, summary, description="", categories=None, completed=False, created=None, modified=None, sort=None):
    now = stamp()
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "BEGIN:VTODO", f"UID:{uid}", f"DTSTAMP:{now}",
             f"CREATED:{stamp(created)}", f"LAST-MODIFIED:{stamp(modified)}", f"SUMMARY:{ics_escape(summary)}"]
    if description:
        lines.append(f"DESCRIPTION:{ics_escape(description)}")
    cats = [c for c in (categories or []) if c]
    if cats:
        lines.append("CATEGORIES:" + ",".join(ics_escape(c) for c in cats))
    if sort is not None:
        lines.append(f"X-APPLE-SORT-ORDER:{int(sort)}")
    if completed:
        lines += ["STATUS:COMPLETED", f"COMPLETED:{stamp(modified)}", "PERCENT-COMPLETE:100"]
    else:
        lines.append("STATUS:NEEDS-ACTION")
    lines += ["END:VTODO", "END:VCALENDAR"]
    return "\r\n".join(fold(l) for l in lines) + "\r\n"


def parse_vtodo(ics):
    text = re.sub(r"\r?\n[ \t]", "", (ics or "").replace("\r\n", "\n"))
    out, inside = {"categories": []}, False
    for line in text.split("\n"):
        if line.startswith("BEGIN:VTODO"):
            inside = True
            continue
        if line.startswith("END:VTODO"):
            break
        if not inside or ":" not in line:
            continue
        name, _, value = line.partition(":")
        key = name.split(";", 1)[0].upper()
        if key == "UID":
            out["uid"] = value.strip()
        elif key == "SUMMARY":
            out["summary"] = ics_unescape(value)
        elif key == "DESCRIPTION":
            out["description"] = ics_unescape(value)
        elif key == "STATUS":
            out["status"] = value.strip().upper()
        elif key == "COMPLETED":
            out["completedAt"] = parse_stamp(value)
        elif key == "PERCENT-COMPLETE":
            out["percent"] = int(re.sub(r"\D", "", value) or 0)
        elif key == "LAST-MODIFIED":
            out["modified"] = parse_stamp(value)
        elif key == "DTSTAMP":
            out.setdefault("dtstamp", parse_stamp(value))
        elif key == "CATEGORIES":
            out["categories"] += [ics_unescape(c) for c in re.split(r"(?<!\\),", value) if c]
    out["completed"] = out.get("status") == "COMPLETED" or bool(out.get("completedAt")) or out.get("percent") == 100
    out["modified"] = out.get("modified") or out.get("dtstamp") or 0
    return out


def build_vevent(uid, summary, day, time_hm=None, minutes=60, description="", url="", categories=None):
    """A meal on the calendar. With a time it's a floating local time (shows at that time on every device),
    otherwise an all-day entry."""
    y, m, d = (int(x) for x in day.split("-"))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Recipe Box//Meal plan//EN", "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp()}",
             f"SUMMARY:{ics_escape(summary)}"]
    if time_hm:
        hh, mm = (int(x) for x in time_hm.split(":"))
        start = datetime(y, m, d, hh, mm)
        from datetime import timedelta
        end = start + timedelta(minutes=minutes or 60)
        lines += [f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}", f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}"]
    else:
        from datetime import date, timedelta
        start = date(y, m, d)
        lines += [f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{(start + timedelta(days=1)).strftime('%Y%m%d')}"]
    if description:
        lines.append(f"DESCRIPTION:{ics_escape(description)}")
    if url:
        lines.append(f"URL:{url}")
    if categories:
        lines.append("CATEGORIES:" + ",".join(ics_escape(c) for c in categories))
    lines += ["TRANSP:TRANSPARENT", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(fold(l) for l in lines) + "\r\n"


# ---------------------------------------------------------------- shopping list <-> task list

def describe(item):
    parts = []
    if item.get("from"):
        parts.append("For: " + ", ".join(item["from"]))
    if item.get("note"):
        parts.append(item["note"])
    return "\n".join(parts)


def sync_shopping(shopping, client, list_url, use_categories=True, aisle_of=None, now=None):
    """Two-way sync of the shopping record with a CalDAV task list. Changes `shopping` in place.

    - New unchecked items are created as tasks. Items checked before they were ever sent are skipped,
      since you already have them.
    - Checked state: whichever side changed last wins (the item's `changed` time against the task's
      LAST-MODIFIED).
    - Items removed from the app (or cleared) are deleted from the list.
    - Tasks you add in Tasks.org that the app doesn't know yet join the shopping list.
    - A task deleted in Tasks.org is checked off in the app.
    """
    now = now or time.time() * 1000
    stats = {"created": 0, "updated": 0, "deleted": 0, "imported": 0, "checked": 0, "unchecked": 0}
    remote = {t["uid"]: t for t in client.list_todos(list_url)}

    for gone in shopping.get("removed") or []:
        uid = gone.get("uid") if isinstance(gone, dict) else gone
        t = remote.pop(uid, None)
        if t:
            client.delete_todo(t["href"])
            stats["deleted"] += 1
    shopping["removed"] = []

    for item in shopping.get("items") or []:
        uid = item.get("uid")
        summary = item.get("text") or item.get("name") or ""
        cats = [item.get("aisle")] if use_categories and item.get("aisle") and item.get("aisle") != "Other" else []
        if uid and uid in remote:
            t = remote.pop(uid)
            item["href"], item["etag"] = t["href"], t["etag"]
            if t["completed"] != bool(item.get("checked")):
                if (item.get("changed") or 0) > (t.get("modified") or 0):
                    pass  # app is newer: pushed below
                else:
                    item["checked"] = t["completed"]
                    item["changed"] = t.get("modified") or now
                    stats["checked" if t["completed"] else "unchecked"] += 1
            if item.get("fromTasks") and t.get("summary") and t["summary"] != item.get("remoteText"):
                item["text"] = item["name"] = t["summary"]
                item["remoteText"] = t["summary"]
                summary = t["summary"]
            want = (summary, bool(item.get("checked")), describe(item))
            have = (t.get("summary", ""), t["completed"], t.get("description", ""))
            if want != have:
                ics = build_vtodo(uid, summary, describe(item), cats or t.get("categories"), bool(item.get("checked")),
                                  modified=max(now, (t.get("modified") or 0) + 1000))
                etag = client.put_todo(list_url, t["href"], ics, t["etag"] or None)
                if etag is not None:
                    item["etag"] = etag
                    item["remoteText"] = summary
                    stats["updated"] += 1
        elif uid:
            # deleted in Tasks.org: treat as done
            if not item.get("checked"):
                item["checked"] = True
                item["changed"] = now
                stats["checked"] += 1
            for k in ("uid", "href", "etag", "remoteText"):
                item.pop(k, None)
            item["dismissed"] = True
        elif not item.get("checked") and summary:
            uid = f"recipebox-{uuid.uuid4()}"
            href = urllib.parse.urlparse(list_url).path.rstrip("/") + f"/{uid}.ics"
            ics = build_vtodo(uid, summary, describe(item), cats, False, created=now, modified=now)
            etag = client.put_todo(list_url, href, ics, new=True)
            item.update({"uid": uid, "href": href, "etag": etag or "", "remoteText": summary})
            item.pop("dismissed", None)
            stats["created"] += 1

    for uid, t in remote.items():
        if t["completed"] or not t.get("summary"):
            continue
        cat = (t.get("categories") or [""])[0]
        shopping.setdefault("items", []).append({
            "id": "t-" + re.sub(r"[^a-zA-Z0-9]", "", uid)[-24:], "key": "tasks|" + uid, "name": t["summary"], "text": t["summary"],
            "qty": None, "unit": None, "aisle": cat or (aisle_of(t["summary"]) if aisle_of else "Other"), "from": [],
            "note": "", "checked": False, "changed": t.get("modified") or now, "uid": uid, "href": t["href"], "etag": t["etag"],
            "remoteText": t["summary"], "fromTasks": True,
        })
        stats["imported"] += 1
    shopping["tasksSyncedAt"] = now
    return stats
