"""A small WebDAV helper for CalDAV (Yahoo and iCloud calendars) and CardDAV (contacts)."""

import xml.etree.ElementTree as ET
from urllib.parse import urljoin

import requests

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "card": "urn:ietf:params:xml:ns:carddav",
      "cs": "http://calendarserver.org/ns/", "ical": "http://apple.com/ns/ical/"}


class Dav:
    def __init__(self, base_url, username, password=None, bearer=None):
        self.base = base_url.rstrip("/") + "/"
        self.session = requests.Session()
        if bearer:
            self.session.headers["Authorization"] = f"Bearer {bearer}"
        else:
            self.session.auth = (username, password)
        self.session.headers["User-Agent"] = "EMail for Windows"

    def request(self, method, url, body=None, depth=None, headers=None):
        h = {"Content-Type": "application/xml; charset=utf-8"}
        if depth is not None:
            h["Depth"] = str(depth)
        h.update(headers or {})
        resp = self.session.request(method, urljoin(self.base, url), data=body.encode("utf-8") if isinstance(body, str) else body,
                                    headers=h, timeout=60, allow_redirects=True)
        if resp.status_code == 401:
            raise PermissionError("The server didn't accept the password.")
        resp.raise_for_status()
        return resp

    def propfind(self, url, props, depth=0):
        body = ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" '
                'xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:card="urn:ietf:params:xml:ns:carddav" '
                'xmlns:cs="http://calendarserver.org/ns/" xmlns:ical="http://apple.com/ns/ical/"><d:prop>'
                + "".join(props) + "</d:prop></d:propfind>")
        resp = self.request("PROPFIND", url, body, depth=depth)
        return ET.fromstring(resp.content), resp.url

    def _href_prop(self, url, prop_xml, path):
        tree, final = self.propfind(url, [prop_xml])
        el = tree.find(path, NS)
        return urljoin(final, el.text.strip()) if el is not None and el.text else None

    def home(self, kind):
        """Finds the user's calendar ("cal") or address book ("card") home."""
        start = self.base
        for candidate in (start, urljoin(start, "/.well-known/caldav" if kind == "cal" else "/.well-known/carddav")):
            try:
                principal = self._href_prop(candidate, "<d:current-user-principal/>",
                                            ".//d:current-user-principal/d:href")
            except requests.RequestException:
                continue
            if principal:
                if kind == "cal":
                    return self._href_prop(principal, "<c:calendar-home-set/>", ".//c:calendar-home-set/d:href")
                return self._href_prop(principal, "<card:addressbook-home-set/>",
                                       ".//card:addressbook-home-set/d:href")
        return None

    def collections(self, home, kind):
        props = ["<d:resourcetype/>", "<d:displayname/>", "<ical:calendar-color/>",
                 "<d:current-user-privilege-set/>"]
        tree, final = self.propfind(home, props, depth=1)
        out = []
        for resp in tree.findall("d:response", NS):
            href = resp.findtext("d:href", namespaces=NS)
            rtype = resp.find(".//d:resourcetype", NS)
            if rtype is None:
                continue
            is_kind = rtype.find("c:calendar", NS) is not None if kind == "cal" else \
                rtype.find("card:addressbook", NS) is not None
            if not is_kind:
                continue
            name = resp.findtext(".//d:displayname", namespaces=NS) or href.rstrip("/").split("/")[-1]
            color = resp.findtext(".//ical:calendar-color", namespaces=NS) or ""
            out.append({"url": urljoin(final, href), "name": name, "color": color[:7]})
        return out

    def calendar_objects(self, url, start_utc, end_utc):
        body = ('<?xml version="1.0" encoding="utf-8"?><c:calendar-query xmlns:d="DAV:" '
                'xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:getetag/><c:calendar-data/></d:prop>'
                '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
                f'<c:time-range start="{start_utc}" end="{end_utc}"/></c:comp-filter></c:comp-filter></c:filter>'
                '</c:calendar-query>')
        return self._report(url, body, "c:calendar-data")

    def address_objects(self, url):
        body = ('<?xml version="1.0" encoding="utf-8"?><card:addressbook-query xmlns:d="DAV:" '
                'xmlns:card="urn:ietf:params:xml:ns:carddav"><d:prop><d:getetag/><card:address-data/></d:prop>'
                '</card:addressbook-query>')
        return self._report(url, body, "card:address-data")

    def _report(self, url, body, data_tag):
        resp = self.request("REPORT", url, body, depth=1)
        tree = ET.fromstring(resp.content)
        out = []
        for r in tree.findall("d:response", NS):
            data = r.findtext(f".//{data_tag}", namespaces=NS)
            if data:
                out.append({"href": urljoin(resp.url, r.findtext("d:href", namespaces=NS)),
                            "etag": r.findtext(".//d:getetag", namespaces=NS) or "", "data": data})
        return out

    def put(self, url, data, content_type, etag=None):
        headers = {"Content-Type": content_type}
        if etag:
            headers["If-Match"] = etag
        else:
            headers["If-None-Match"] = "*"
        resp = self.request("PUT", url, data, headers=headers)
        return resp.headers.get("ETag", "")

    def delete(self, url):
        self.request("DELETE", url)
