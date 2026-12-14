#!/usr/bin/env python3
"""Verzamelt koppen en links uit de bronnen in redactie/bronnen.json.

Draait elk uur op GitHub (.github/workflows/verzamel.yml). Leest per bron de
eindpunten uit het veld "verzamel" en bewaart elk nieuw item als één regel in
verzameld/JJJJ-MM-DD.jsonl (datum in Nederlandse tijd). De avondsweep leest die
bestanden in plaats van zelf te zoeken.

Drie soorten eindpunten:
  feed    RSS of Atom
  pagina  een overzichtspagina; nieuwe links ten opzichte van de vorige keer
  sru     de zoekdienst van officielebekendmakingen.nl, per blad en per dag

Alleen de standaardbibliotheek. Eén bron die faalt, stopt de rest niet.

Gebruik:
  python verzamel.py                 alles ophalen en wegschrijven
  python verzamel.py --droog         ophalen, niets wegschrijven
  python verzamel.py --alleen NOS    alleen bronnen met "NOS" in de naam
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import gzip
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
BRONNEN = ROOT / "redactie" / "bronnen.json"
UIT = ROOT / "verzameld"
NL = ZoneInfo("Europe/Amsterdam")
UA = "onderstreep-verzamelaar/1.0 (+https://onderstreep.nl; redactie@onderstreep.nl)"
TIMEOUT = 25
MAX_BYTES = 4_000_000
FEED_MAX_DAGEN = 7        # oudere feeditems slaan we over
GEZIEN_DAGEN = 45         # zo lang onthouden we een link die niet meer op de pagina staat
MAX_LINKS = 200           # per pagina
SRU = "https://repository.overheid.nl/sru"
LAGEN_MET_OMSCHRIJVING = {"agenda", "officieel"}  # nieuwssites: alleen kop en link
# Rubrieken van de Staatscourant die nooit nieuws zijn (ruim 150 stuks per dag); worden niet bewaard.
SRU_ROUTINE = {
    "omgevingsvergunning", "omgevingsmelding", "deurwaardersexploot of betekening belastingdienst",
    "gerechtelijke oproeping belanghebbenden", "faillissement, surseance van betaling of schuldsanering",
    "ondercuratelestelling of handlichting", "echtscheiding of ontbinding", "handelsregister",
    "ongewenstverklaring vreemdeling", "register beroepsbeoefenaren individuele gezondheidszorg",
    "register streekproducten", "andere vergunning",
}
SRU_ROUTINE_KOPPEN = ("openbaar exploot",)


# ---------------------------------------------------------------- ophalen

class Antwoord:
    def __init__(self, status: int, url: str, data: bytes, ctype: str, fout: str | None = None):
        self.status, self.url, self.data, self.ctype, self.fout = status, url, data, ctype, fout

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and not self.fout

    def tekst(self) -> str:
        m = re.search(r"charset=([\w-]+)", self.ctype or "", re.I)
        kandidaten = [m.group(1)] if m else []
        kop = self.data[:2000].decode("ascii", "replace")
        m = re.search(r'(?:charset|encoding)=["\']?([\w-]+)', kop, re.I)
        if m:
            kandidaten.append(m.group(1))
        for enc in kandidaten + ["utf-8"]:
            try:
                return self.data.decode(enc)
            except (LookupError, UnicodeDecodeError):
                continue
        return self.data.decode("utf-8", "replace")


def haal(url: str) -> Antwoord:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/html;q=0.8, */*;q=0.5",
        "Accept-Language": "nl,en;q=0.5",
        "Accept-Encoding": "gzip",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = r.read(MAX_BYTES)
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip" or data[:2] == b"\x1f\x8b":
                try:
                    data = gzip.decompress(data)
                except OSError:
                    pass
            return Antwoord(r.status, r.geturl(), data, r.headers.get("Content-Type", ""))
    except urllib.error.HTTPError as e:
        return Antwoord(e.code, url, b"", "", f"HTTP {e.code}")
    except Exception as e:  # time-out, DNS, TLS: nooit de hele run laten stoppen
        return Antwoord(0, url, b"", "", f"{type(e).__name__}: {str(e)[:120]}")


_robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def toegestaan(url: str) -> bool:
    """Houdt zich aan robots.txt van de bron. Onbereikbare robots.txt telt als toegestaan."""
    p = urllib.parse.urlsplit(url)
    basis = f"{p.scheme}://{p.netloc}"
    if basis not in _robots:
        a = haal(basis + "/robots.txt")
        if a.ok:
            rp = urllib.robotparser.RobotFileParser()
            rp.parse(a.tekst().splitlines())
            _robots[basis] = rp
        else:
            _robots[basis] = None
    rp = _robots[basis]
    return True if rp is None else rp.can_fetch(UA, url)


# ---------------------------------------------------------------- hulpjes

def nu() -> dt.datetime:
    return dt.datetime.now(NL).replace(microsecond=0)


def schoon(s: str | None, maxlen: int = 300) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= maxlen else s[: maxlen - 1].rstrip() + "…"


def datum(s: str | None) -> str | None:
    """Zet een datum uit een feed om naar ISO in Nederlandse tijd; None als het niet lukt."""
    if not s:
        return None
    s = s.strip()
    d = None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
            if m:
                d = dt.datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=NL)
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=NL)
    return d.astimezone(NL).replace(microsecond=0).isoformat()


_VOLG = re.compile(r"^(utm_|fbclid|gclid|mc_|pk_|cookietest|at_medium|at_campaign)", re.I)


def norm_url(url: str, basis: str = "") -> str | None:
    url = urllib.parse.urljoin(basis, (url or "").strip())
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        return None
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not _VOLG.match(k)]
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path or "/", urllib.parse.urlencode(q), ""))


def sleutel(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def domein(host: str) -> str:
    delen = host.lower().split(".")
    return ".".join(delen[-2:]) if len(delen) >= 2 else host.lower()


def lname(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def kind(el: ET.Element, *namen: str) -> ET.Element | None:
    for c in el:
        if lname(c) in namen:
            return c
    return None


def kindtekst(el: ET.Element, *namen: str) -> str:
    c = kind(el, *namen)
    return "".join(c.itertext()).strip() if c is not None else ""


# ---------------------------------------------------------------- feed

def lees_feed(data: bytes, basis: str) -> list[dict]:
    """RSS 2.0, RSS 1.0 (RDF) en Atom. Geeft items met kop, url, gepubliceerd, omschrijving."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        # sommige feeds hebben rommel vóór de XML-declaratie
        i = data.find(b"<")
        root = ET.fromstring(data[i:].lstrip())
    items = []
    for el in root.iter():
        n = lname(el)
        if n == "item":
            link = kindtekst(el, "link") or kindtekst(el, "guid")
            items.append({
                "kop": schoon(kindtekst(el, "title"), 300),
                "url": norm_url(link, basis),
                "gepubliceerd": datum(kindtekst(el, "pubDate") or kindtekst(el, "date") or kindtekst(el, "published")),
                "omschrijving": schoon(kindtekst(el, "description") or kindtekst(el, "summary"), 300),
            })
        elif n == "entry":
            href = ""
            for c in el:
                if lname(c) == "link" and c.get("href") and c.get("rel", "alternate") == "alternate":
                    href = c.get("href")
                    break
            if not href:
                c = kind(el, "link")
                href = (c.get("href") if c is not None else "") or kindtekst(el, "id")
            items.append({
                "kop": schoon(kindtekst(el, "title"), 300),
                "url": norm_url(href, basis),
                "gepubliceerd": datum(kindtekst(el, "published") or kindtekst(el, "updated")),
                "omschrijving": schoon(kindtekst(el, "summary") or kindtekst(el, "content"), 300),
            })
    return [i for i in items if i["url"] and i["kop"]]


# ---------------------------------------------------------------- pagina

class Links(HTMLParser):
    """Verzamelt links met hun tekst, en de feeds die een pagina zelf aankondigt."""
    BUITEN = {"nav", "header", "footer", "aside"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, bool]] = []   # href, tekst, binnen navigatie
        self.feeds: list[str] = []
        self._buiten = 0
        self._href: str | None = None
        self._tekst: list[str] = []
        self._alt = ""
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.BUITEN:
            self._buiten += 1
        elif tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "link":
            if "alternate" in (a.get("rel") or "").lower() and re.search(r"rss|atom", a.get("type") or "", re.I) and a.get("href"):
                self.feeds.append(a["href"])
        elif tag == "a" and a.get("href"):
            self._sluit()
            self._href, self._tekst, self._alt = a["href"], [], a.get("title") or ""
        elif tag == "img" and self._href is not None and a.get("alt") and not self._alt:
            self._alt = a["alt"]

    def handle_endtag(self, tag):
        if tag in self.BUITEN:
            self._buiten = max(0, self._buiten - 1)
        elif tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            self._sluit()

    def handle_data(self, data):
        if self._href is not None and not self._skip:
            self._tekst.append(data)

    def _sluit(self):
        if self._href is not None:
            tekst = " ".join(self._tekst)
            if len(re.sub(r"\s+", " ", tekst).strip()) < 25:   # geen eigen tekst: title of alt
                tekst = self._alt or tekst
            self.links.append((self._href, tekst, self._buiten > 0))
            self._href, self._tekst, self._alt = None, [], ""


_GEEN_ARTIKEL = re.compile(r"\.(jpe?g|png|gif|svg|webp|css|js|ico|zip|mp[34]|woff2?)$", re.I)
_MAANDEN = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september",
            "oktober", "november", "december"]
_DATUM_CIJFERS = re.compile(r"\b(\d{1,2})-(\d{1,2})-(20\d{2})\b")
_DATUM_WOORD = re.compile(r"\b(\d{1,2}) (" + "|".join(_MAANDEN) + r") (20\d{2})\b", re.I)


_GEDATEERD_PAD = re.compile(r"""((?:/[a-z0-9][a-z0-9\-]*)+/(20\d{2})/(\d{1,2})/(\d{1,2})/([a-z0-9][\w\-.%~]{8,}[a-z0-9]))""")


def datum_uit_tekst(t: str) -> str | None:
    """Veel overzichtspagina's zetten de datum in de linktekst ('8 december 2026', '11-12-2026')."""
    try:
        m = _DATUM_WOORD.search(t)
        if m:
            return dt.datetime(int(m[3]), _MAANDEN.index(m[2].lower()) + 1, int(m[1]), tzinfo=NL).isoformat()
        m = _DATUM_CIJFERS.search(t)
        if m:
            return dt.datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=NL).isoformat()
    except ValueError:
        pass
    return None


def lees_pagina(tekst: str, basis: str) -> tuple[list[dict], list[str]]:
    p = Links()
    try:
        p.feed(tekst)
        p.close()
    except Exception:
        pass
    p._sluit()
    eigen = domein(urllib.parse.urlsplit(basis).netloc)
    basis_n = norm_url(basis)

    def kies(alleen_inhoud: bool) -> list[dict]:
        uit, gezien = [], set()
        for href, t, in_nav in p.links:
            if alleen_inhoud and in_nav:
                continue
            url = norm_url(href, basis)
            kop = schoon(t, 300)
            # een kop die twee keer achter elkaar staat (title + tekst) terugbrengen tot één
            helft = len(kop) // 2
            if helft > 12 and kop[:helft].strip() == kop[helft:].strip():
                kop = kop[:helft].strip()
            if not url or url == basis_n or url in gezien:
                continue
            delen = urllib.parse.urlsplit(url)
            if delen.path in ("", "/") and not delen.query:      # het logo, de voorpagina
                continue
            if domein(urllib.parse.urlsplit(url).netloc) != eigen or _GEEN_ARTIKEL.search(urllib.parse.urlsplit(url).path):
                continue
            if len(kop) < 25 or len(kop.split()) < 4:
                continue
            gezien.add(url)
            wanneer = None
            m = _GEDATEERD_PAD.search(delen.path)
            if m:
                try:
                    wanneer = dt.datetime(int(m[2]), int(m[3]), int(m[4]), tzinfo=NL).isoformat()
                except ValueError:
                    pass
            uit.append({"kop": kop, "url": url, "gepubliceerd": wanneer or datum_uit_tekst(kop), "omschrijving": ""})
        return uit

    items = kies(True)
    if len(items) < 3:            # slordige HTML: navigatie nooit gesloten
        items = kies(False)
    # Sites die hun lijst met JavaScript opbouwen (onder meer om.nl, nvwa.nl, nctv.nl) hebben geen
    # gewone links, maar de adressen van de berichten staan wel in de pagina: /.../2026/12/14/titel
    al = {i["url"] for i in items}
    for pad, j, m, d, slug in (_GEDATEERD_PAD.findall(tekst) if len(items) < 3 else []):
        url = norm_url(pad, basis)
        if not url or url in al or domein(urllib.parse.urlsplit(url).netloc) != eigen:
            continue
        al.add(url)
        try:
            wanneer = dt.datetime(int(j), int(m), int(d), tzinfo=NL).isoformat()
        except ValueError:
            continue
        kop = urllib.parse.unquote(slug).replace("-", " ").strip()
        items.append({"kop": kop[:1].upper() + kop[1:], "url": url, "gepubliceerd": wanneer,
                      "omschrijving": "", "kop_uit_adres": True})
    feeds = [u for u in (norm_url(f, basis) for f in p.feeds) if u]
    return items[:MAX_LINKS], list(dict.fromkeys(feeds))


# ---------------------------------------------------------------- sru

def lees_sru(data: bytes) -> tuple[list[dict], int]:
    root = ET.fromstring(data)
    totaal = 0
    for el in root.iter():
        if lname(el) == "numberOfRecords":
            try:
                totaal = int((el.text or "0").strip())
            except ValueError:
                totaal = 0
            break
    items = []
    for rec in root.iter():
        if lname(rec) != "record":
            continue
        veld: dict[str, list[str]] = {}
        for el in rec.iter():
            t = (el.text or "").strip()
            if t:
                veld.setdefault(lname(el), []).append(t)
        ident = next((v for v in veld.get("identifier", []) if re.match(r"^[a-z]+-\d{4}-\d+", v)), None)
        if not ident:
            continue
        types = [t for t in dict.fromkeys(veld.get("type", [])) if len(t) < 80]
        items.append({
            "kop": schoon((veld.get("title") or [""])[0], 400),
            "url": f"https://zoek.officielebekendmakingen.nl/{ident}.html",
            "gepubliceerd": datum((veld.get("available") or veld.get("date") or veld.get("issued") or [""])[0]),
            "omschrijving": "",
            "nummer": ident,
            "rubriek": "; ".join(types),
            "afzender": "; ".join(dict.fromkeys(veld.get("creator", [])))[:200],
        })
    return items, totaal


def haal_sru(blad: str, dag: dt.date) -> tuple[list[dict], Antwoord]:
    q = f"c.product-area==officielepublicaties and dt.date=={dag.isoformat()} and w.publicatienaam=={blad}"
    alle: list[dict] = []
    start, laatste = 1, None
    for _ in range(40):
        url = (f"{SRU}?operation=searchRetrieve&version=2.0&maximumRecords=100&startRecord={start}"
               f"&query={urllib.parse.quote(q, safe='=.')}")
        a = haal(url)
        laatste = a
        if not a.ok:
            break
        try:
            items, totaal = lees_sru(a.data)
        except ET.ParseError as e:
            a.fout = f"XML: {str(e)[:80]}"
            break
        alle += items
        if not items or start + len(items) > totaal:
            break
        start += len(items)
    return alle, laatste


# ---------------------------------------------------------------- per eindpunt

def verwerk(bron: dict, ep: dict, vandaag: dt.date) -> dict:
    """Haalt één eindpunt op. Geeft items en een statusregel terug."""
    soort = ep.get("soort", "pagina")
    url = ep.get("url") or bron.get("url") or ""
    st = {"soort": soort, "url": url, "ok": False, "http": 0, "fout": None, "leeg": False}
    items: list[dict] = []

    if soort == "sru":
        blad = ep["blad"]
        st["url"] = f"sru:{blad}"
        for dag in (vandaag - dt.timedelta(days=1), vandaag):
            deel, a = haal_sru(blad, dag)
            st["http"], st["fout"] = a.status, a.fout
            if not a.ok:
                break
            items += deel
        st["ok"] = st["fout"] is None and 200 <= st["http"] < 300
        # een lege dag (weekend) is bij de zoekdienst geen fout
        alle = len(items)
        items = [i for i in items
                 if not ({r.strip().lower() for r in i.get("rubriek", "").split(";")} & SRU_ROUTINE)
                 and i["kop"].strip().lower() not in SRU_ROUTINE_KOPPEN]
        if alle != len(items):
            print(f"  {blad}: {alle - len(items)} routinestukken niet bewaard, {len(items)} wel")
        return {"status": st, "items": items, "sleutel": f"sru:{blad}"}

    if not url:
        st["fout"] = "geen adres"
        return {"status": st, "items": [], "sleutel": f"{soort}:"}
    if not toegestaan(url):
        st["fout"] = "robots.txt staat dit niet toe"
        return {"status": st, "items": [], "sleutel": f"{soort}:{url}"}

    a = haal(url)
    st["http"], st["fout"] = a.status, a.fout
    if a.ok:
        try:
            if soort == "feed":
                items = lees_feed(a.data, a.url)
                grens = (nu() - dt.timedelta(days=FEED_MAX_DAGEN)).isoformat()
                items = [i for i in items if not i["gepubliceerd"] or i["gepubliceerd"] >= grens]
            else:
                items, feeds = lees_pagina(a.tekst(), a.url)
                if feeds:
                    st["feeds_gevonden"] = feeds[:5]
            st["ok"] = True
            st["leeg"] = not items
        except Exception as e:
            st["fout"] = f"{type(e).__name__}: {str(e)[:120]}"
    return {"status": st, "items": items, "sleutel": f"{soort}:{url}"}


# ---------------------------------------------------------------- hoofdprogramma

def laad_json(pad: Path, anders):
    try:
        return json.loads(pad.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return anders


def schrijf_per_regel(pad: Path, d: dict) -> None:
    """Eén sleutel per regel, gesorteerd: kleine, leesbare verschillen in git."""
    regels = [f"{json.dumps(k, ensure_ascii=False)}: {json.dumps(d[k], ensure_ascii=False, sort_keys=True, separators=(',', ':'))}"
              for k in sorted(d)]
    pad.write_text("{\n" + ",\n".join(regels) + "\n}\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--droog", action="store_true", help="niets wegschrijven")
    ap.add_argument("--alleen", default="", help="alleen bronnen met deze tekst in de naam")
    ap.add_argument("--ruw", nargs="+", default=[], metavar="URL", help="toon wat de verzamelaar op deze adressen ziet en stop")
    args = ap.parse_args()

    if args.ruw:
        for adres in args.ruw:
            a = haal(adres)
            print(f"\n=== {adres}\n{a.status} {a.fout or ''} | {a.ctype} | {len(a.data)} bytes | {a.url}")
            print("robots.txt staat het toe:", toegestaan(adres))
            t = a.tekst()
            print("adressen met rss, feed of atom:")
            for m in list(dict.fromkeys(re.findall(r"""[\w:/.?=&%~+-]*(?:rss|feed|atom)[\w:/.?=&%~+-]*""", t, re.I)))[:15]:
                print("   ", m[:160])
            p = Links()
            try:
                p.feed(t)
            except Exception as e:
                print("html:", e)
            p._sluit()
            print(f"links: {len(p.links)}; aangekondigde feeds: {p.feeds}")
            gevonden, _ = lees_pagina(t, a.url)
            print(f"items volgens de verzamelaar: {len(gevonden)}")
            for i in gevonden[:12]:
                print("    *", (i["gepubliceerd"] or "")[:10], "|", i["kop"][:80], "|", i["url"][:90])
            for href, tekst, in_nav in [l for l in p.links if not l[2]][:45]:
                print("   ", href[:90], "|", schoon(tekst, 90))
        return 0

    bronnen = json.loads(BRONNEN.read_text(encoding="utf-8"))["bronnen"]
    moment = nu()
    vandaag = moment.date()

    werk = []
    for b in bronnen:
        if args.alleen and args.alleen.lower() not in b["naam"].lower():
            continue
        for ep in b.get("verzamel") or []:
            werk.append((b, ep))

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        uitkomsten = list(pool.map(lambda w: verwerk(w[0], w[1], vandaag), werk))

    gezien: dict = laad_json(UIT / "gezien.json", {})
    nieuw: list[dict] = []
    status: dict[str, dict] = {}
    # Een link telt als bekend als een van de eindpunten van dezelfde bron hem al zag:
    # de feeds van één bron overlappen elkaar.
    per_bron: dict[str, set] = {}
    for (b, ep), u in zip(werk, uitkomsten):
        per_bron.setdefault(b["naam"], set()).update(gezien.get(u["sleutel"], {}))

    for (b, ep), u in zip(werk, uitkomsten):
        st = u["status"]
        status.setdefault(b["naam"], {"laag": b["laag"], "eindpunten": []})["eindpunten"].append(st)
        if not st["ok"]:
            continue
        eerste_keer = u["sleutel"] not in gezien
        bekend = gezien.setdefault(u["sleutel"], {})
        bron_bekend = per_bron[b["naam"]]
        soort = st["soort"]
        for it in u["items"]:
            k = sleutel(it["url"])
            was_bekend = k in bron_bekend
            bekend[k] = vandaag.isoformat()
            bron_bekend.add(k)
            if was_bekend:
                continue
            regel = {"bron": b["naam"], "laag": b["laag"], "soort": soort, "kop": it["kop"], "url": it["url"],
                     "gepubliceerd": it.get("gepubliceerd"), "opgehaald": moment.isoformat()}
            if it.get("omschrijving") and b["laag"] in LAGEN_MET_OMSCHRIJVING and it["omschrijving"] != it["kop"]:
                regel["omschrijving"] = it["omschrijving"]
            for extra in ("nummer", "rubriek", "afzender", "kop_uit_adres"):
                if it.get(extra):
                    regel[extra] = it[extra]
            if soort == "pagina" and eerste_keer:
                regel["basis"] = True     # stond er al bij de eerste meting: geen nieuws
            nieuw.append(regel)

    # opruimen: links die lang niet meer op een pagina stonden
    grens = (vandaag - dt.timedelta(days=GEZIEN_DAGEN)).isoformat()
    for k in list(gezien):
        gezien[k] = {h: d for h, d in gezien[k].items() if d >= grens}

    echt_nieuw = [r for r in nieuw if not r.get("basis")]
    fouten = [(n, e) for n, s in status.items() for e in s["eindpunten"] if not e["ok"]]
    leeg = [(n, e) for n, s in status.items() for e in s["eindpunten"] if e["ok"] and e["leeg"]]
    print(f"{moment.isoformat()}  eindpunten: {len(werk)}  nieuw: {len(echt_nieuw)}  basis: {len(nieuw) - len(echt_nieuw)}"
          f"  fout: {len(fouten)}  leeg: {len(leeg)}")
    for n, e in fouten:
        print(f"  FOUT  {n}: {e['url']} -> {e['fout'] or e['http']}")
    for n, e in leeg:
        print(f"  LEEG  {n}: {e['url']}")
    for n, s in status.items():
        for e in s["eindpunten"]:
            if e.get("feeds_gevonden"):
                print(f"  FEED? {n}: {', '.join(e['feeds_gevonden'])}")

    if args.droog:
        for r in nieuw[:40]:
            print("   ", r["bron"], "|", r["kop"][:90], "|", r["url"][:80])
        return 0

    UIT.mkdir(exist_ok=True)
    if nieuw:
        with (UIT / f"{vandaag.isoformat()}.jsonl").open("a", encoding="utf-8") as f:
            for r in nieuw:
                f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    schrijf_per_regel(UIT / "gezien.json", gezien)

    # status alleen herschrijven als er iets is veranderd (geen tijdstempel per run)
    oud = laad_json(UIT / "status.json", {})
    if args.alleen:   # bij een deelrun de rest laten staan
        samen = dict(oud.get("bronnen", {}))
        samen.update(status)
        status = samen
    if oud.get("bronnen") != status:
        (UIT / "status.json").write_text(
            json.dumps({"gewijzigd": moment.isoformat(), "bronnen": status}, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8")

    uitvoer = os.environ.get("GITHUB_OUTPUT")
    if uitvoer:
        with open(uitvoer, "a", encoding="utf-8") as f:
            f.write(f"nieuw={len(echt_nieuw)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
