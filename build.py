"""Bouwt de statische site van onder/streep uit bulletins/*.json en dossiers/*.json.

Gebruik: python build.py  ->  dist/
"""
import json
import shutil
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).parent
DIST = ROOT / "dist"
SITE = "https://onderstreep.nl"
DREMPEL = 11
PUBLICATIE_UUR = 7  # 07:00 Nederlandse tijd

MAANDEN = ["januari", "februari", "maart", "april", "mei", "juni", "juli",
           "augustus", "september", "oktober", "november", "december"]
DAGEN = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]


def nl_datum(iso: str, met_dag: bool = True) -> str:
    d = date.fromisoformat(iso)
    tekst = f"{d.day} {MAANDEN[d.month - 1]} {d.year}"
    return f"{DAGEN[d.weekday()].capitalize()} {tekst}" if met_dag else tekst


def nl_datum_kort(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{DAGEN[d.weekday()]} {d.day} {MAANDEN[d.month - 1]}"


def slug(tekst: str) -> str:
    return (tekst.lower().replace("&", "en").replace(" ", "-")
            .replace("--", "-"))


def laad(map_naam: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((ROOT / map_naam).glob("*.json"))]


def nu_nl() -> datetime:
    """Huidige tijd in Nederland (CET/CEST)."""
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/Amsterdam"))


def al_gepubliceerd(b: dict) -> bool:
    """Een bulletin verschijnt pas op zijn eigen datum om PUBLICATIE_UUR; eerder gepusht blijft het verborgen."""
    d = date.fromisoformat(b["datum"]); nu = nu_nl()
    return nu >= datetime(d.year, d.month, d.day, PUBLICATIE_UUR, 0, tzinfo=nu.tzinfo)


def laad_pauze() -> dict | None:
    """pauze.json (begindatum, tekst): een melding, geen filter. Zie CLAUDE.md, kopje Pauze."""
    f = ROOT / "pauze.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def pauze_regel(pauze: dict | None, bulletins: list[dict]) -> tuple[str | None, str | None]:
    """Kroniekregel en laatste dag van het gat; zonder nieuwer bulletin loopt de pauze nog."""
    if not pauze:
        return None, None
    begin = pauze["begindatum"]
    na = [b["datum"] for b in bulletins if b["datum"] >= begin]
    if not na:
        return f"Onder/streep verschijnt sinds {nl_datum(begin, met_dag=False)} niet.", None
    eind = (date.fromisoformat(min(na)) - timedelta(days=1)).isoformat()
    if eind < begin:
        return None, None  # geen gat: er verscheen gewoon een bulletin op de begindatum
    return (f"Onder/streep verscheen niet van {nl_datum(begin, met_dag=False)} "
            f"tot en met {nl_datum(eind, met_dag=False)}."), eind


def verwerk_bulletin(b: dict, dossiers: dict) -> dict:
    for volgorde, m in enumerate(b["berichten"]):
        s = m["score"]
        m["totaal"] = s["hardheid"] + s["reikwijdte"] + s["houdbaarheid"] + s["nieuwheid"]
        m["volgorde"] = volgorde
        if (m["totaal"] < DREMPEL or s["hardheid"] < 2) and not m.get("onder_drempel_achteraf"):
            raise SystemExit(f"{b['datum']}: '{m['kop']}' haalt de drempel niet "
                             f"({m['totaal']}/16, hardheid {s['hardheid']}).")
        m["verloop"] = m.get("verloop") or m.get("eerder")
        m["dossier_obj"] = dossiers.get(m.get("dossier"))
        m["bulletin_datum"] = b["datum"]
        m["bulletin_datum_nl"] = nl_datum(b["datum"])
    b["berichten"].sort(key=lambda m: (-m["totaal"], -m["score"]["reikwijdte"],
                                       -m["score"]["hardheid"], m["volgorde"]))
    b["geplaatst"] = len(b["berichten"])
    b["updates"] = sum(1 for m in b["berichten"] if m.get("update"))
    b["nieuw"] = b["geplaatst"] - b["updates"]
    b["doorgestreept"] = b["beoordeeld"] - b["geplaatst"]
    b["datum_nl"] = nl_datum(b["datum"])
    b["over_nl_kort"] = nl_datum_kort(b["over"])
    return b


def verwerk_dossier(d: dict) -> dict:
    d["gestart_nl"] = nl_datum(d["gestart"], met_dag=False)
    for v in d["verloop"]:
        v["datum_nl"] = nl_datum(v["datum"], met_dag=False)
    d["laatste_nl"] = nl_datum(d["verloop"][-1]["datum"], met_dag=False)
    d["berichten"] = []
    d["hoogste"] = 0
    return d


def periode_som(bulletins: list[dict], labels: list[str]) -> dict:
    berichten = [m for b in bulletins for m in b["berichten"]]
    per_label = {l: sum(1 for m in berichten if m["label"] == l) for l in labels}
    return {
        "dagen": len(bulletins),
        "beoordeeld": sum(b["beoordeeld"] for b in bulletins),
        "geplaatst": len(berichten),
        "doorgestreept": sum(b["doorgestreept"] for b in bulletins),
        "lege_dagen": sum(1 for b in bulletins if b["geplaatst"] == 0),
        "hoogste": max((m["totaal"] for m in berichten), default=0),
        "per_label": {l: n for l, n in per_label.items() if n},
        "zestien": sorted(berichten, key=lambda m: (-m["totaal"], -m["score"]["reikwijdte"],
                                                   -m["score"]["hardheid"], m["bulletin_datum"]))[:16],
    }


def weken_van(bulletins: list[dict], labels: list[str], pauze: dict | None = None) -> list[dict]:
    """ISO-weken met som, geplaatste berichten en (uit weken/*.json) net niet."""
    import datetime as d
    extra = {}
    wdir = ROOT / "weken"
    if wdir.exists():
        for f in sorted(wdir.glob("*.json")):
            w = json.loads(f.read_text(encoding="utf-8")); extra[(f.stem[:4], int(w["week"]))] = w
    regel, eind = pauze_regel(pauze, bulletins)
    groepen: dict[tuple, dict] = {}
    for b in bulletins:
        iso = d.date.fromisoformat(b["datum"]).isocalendar()
        k = (str(iso[0]), iso[1])
        g = groepen.setdefault(k, {"jaar": k[0], "week": k[1], "bulletins": []})
        g["bulletins"].append(b)
    uit = []
    for k in sorted(groepen, reverse=True):
        g = groepen[k]; g["som"] = periode_som(g["bulletins"], labels)
        g["berichten"] = sorted([m for b in g["bulletins"] for m in b["berichten"]],
                                key=lambda m: (-m["totaal"], m["bulletin_datum"]))
        w = extra.get(k, {}); g["net_niet"] = w.get("net_niet", []); g["noot"] = w.get("noot")
        g["van_nl"] = nl_datum(g["bulletins"][-1]["datum"]); g["tot_nl"] = nl_datum(g["bulletins"][0]["datum"])
        maandag = d.date.fromisocalendar(int(k[0]), k[1], 1).isoformat()
        zondag = d.date.fromisocalendar(int(k[0]), k[1], 7).isoformat()
        in_gat = regel and zondag >= pauze["begindatum"] and (eind is None or maandag <= eind)
        g["pauze_regel"] = regel if in_gat else None
        uit.append(g)
    return uit


def groepeer(bulletins: list[dict], labels: list[str]) -> list[dict]:
    """Jaren met maanden, nieuwste eerst; elk met som en De zestien."""
    jaren: dict[str, dict] = {}
    for b in bulletins:
        jaar, maand = b["datum"][:4], b["datum"][5:7]
        j = jaren.setdefault(jaar, {"jaar": jaar, "bulletins": [], "maanden": {}})
        j["bulletins"].append(b)
        m = j["maanden"].setdefault(maand, {"jaar": jaar, "maand": maand,
                                            "naam": MAANDEN[int(maand) - 1], "bulletins": []})
        m["bulletins"].append(b)
    uit = []
    for jaar in sorted(jaren, reverse=True):
        j = jaren[jaar]
        j["som"] = periode_som(j["bulletins"], labels)
        j["maanden"] = [dict(j["maanden"][m], som=periode_som(j["maanden"][m]["bulletins"], labels))
                        for m in sorted(j["maanden"], reverse=True)]
        uit.append(j)
    return uit


def pubdate(iso: str) -> str:
    from zoneinfo import ZoneInfo
    d = date.fromisoformat(iso)
    # Nederlandse tijd op die dag: zomertijd of wintertijd
    return format_datetime(datetime(d.year, d.month, d.day, PUBLICATIE_UUR, 0, tzinfo=ZoneInfo("Europe/Amsterdam")))


def feed_items(bulletins: list[dict], label: str | None = None) -> list[dict]:
    items = []
    for b in bulletins:
        berichten = [m for m in b["berichten"] if label is None or m["label"] == label]
        if not berichten and label is None:
            items.append({"titel": "Vandaag niets.",
                          "link": f"{SITE}/bulletin/{b['datum']}/",
                          "pubdate": pubdate(b["datum"]),
                          "tekst": f"{b['beoordeeld']} beoordeeld, {b['doorgestreept']} "
                                   f"doorgestreept, 0 geplaatst vanaf 11/16."})
        for m in berichten:
            items.append({"titel": ("Update: " if m.get("update") else "") + m["kop"],
                          "link": f"{SITE}/bulletin/{b['datum']}/#{m['id']}",
                          "pubdate": pubdate(b["datum"]),
                          "tekst": f"{m['totaal']}/16. {m['wat']} Voor wie: {m['voor_wie']}"})
    return items


def main() -> None:
    env = Environment(loader=FileSystemLoader(ROOT / "templates"),
                      autoescape=select_autoescape(["html"]))
    env.filters["alineas"] = lambda t: [a.strip() for a in (t or "").split("\n\n") if a.strip()]
    rubriek = json.loads((ROOT / "rubriek.json").read_text(encoding="utf-8"))
    kanalen = [k for k in json.loads((ROOT / "kanalen.json").read_text(encoding="utf-8")) if k.get("url")] if (ROOT / "kanalen.json").exists() else []
    env.globals["kanalen"] = kanalen
    pauze = laad_pauze()
    dossiers = {d["slug"]: verwerk_dossier(d) for d in laad("dossiers")}
    bulletins = [verwerk_bulletin(b, dossiers) for b in laad("bulletins") if al_gepubliceerd(b)]
    bulletins.sort(key=lambda b: b["datum"], reverse=True)
    for b in bulletins:
        for m in b["berichten"]:
            if m["dossier_obj"]:
                m["dossier_obj"]["berichten"].append(m)
                m["dossier_obj"]["hoogste"] = max(m["dossier_obj"]["hoogste"], m["totaal"])
    dossier_lijst = sorted(dossiers.values(), key=lambda d: d["verloop"][-1]["datum"], reverse=True)

    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()
    shutil.copytree(ROOT / "static", DIST / "static")
    (DIST / "CNAME").write_text("onderstreep.nl\n")
    (DIST / ".nojekyll").write_text("")

    def schrijf(pad: str, sjabloon: str, **ctx) -> None:
        doel = DIST / pad
        doel.parent.mkdir(parents=True, exist_ok=True)
        doel.write_text(env.get_template(sjabloon).render(site=SITE, rubriek=rubriek, **ctx),
                        encoding="utf-8")

    if bulletins:
        melding = pauze["tekst"] if pauze and bulletins[0]["datum"] < pauze["begindatum"] else None
        schrijf("index.html", "bulletin.html", b=bulletins[0], pagina="vandaag", pauze_melding=melding)
    for b in bulletins:
        schrijf(f"bulletin/{b['datum']}/index.html", "bulletin.html", b=b, pagina="vandaag")
    jaren = groepeer(bulletins, rubriek["labels"])
    weken = weken_van(bulletins, rubriek["labels"], pauze)
    for j in jaren:
        for m in j["maanden"]:
            datums = {b["datum"] for b in m["bulletins"]}
            m["weken"] = [w for w in weken if any(b["datum"] in datums for b in w["bulletins"])]
            m["pauze_regel"] = next((w["pauze_regel"] for w in m["weken"] if w["pauze_regel"]), None)
    schrijf("kroniek/index.html", "kroniek.html", dossiers=dossier_lijst, jaren=jaren, pagina="kroniek")
    for w in weken:
        schrijf(f"kroniek/{w['jaar']}/week-{w['week']}/index.html", "week.html", w=w, pagina="kroniek")
    for j in jaren:
        schrijf(f"kroniek/{j['jaar']}/index.html", "jaar.html", j=j, pagina="kroniek")
        for m in j["maanden"]:
            schrijf(f"kroniek/{j['jaar']}/{m['maand']}/index.html", "maand.html", m=m, pagina="kroniek")
    for d in dossier_lijst:
        schrijf(f"kroniek/{d['slug']}/index.html", "dossier.html", d=d, pagina="kroniek")
    schrijf("rubriek/index.html", "rubriek.html", pagina="rubriek")
    schrijf("over/index.html", "over.html", pagina="over")

    recent = bulletins[:30]
    schrijf("feed.xml", "feed.xml", items=feed_items(recent), label=None, bestand="feed.xml")
    for label in rubriek["labels"]:
        bestand = f"feed-{slug(label)}.xml"
        schrijf(bestand, "feed.xml", items=feed_items(recent, label), label=label, bestand=bestand)

    print(f"Gebouwd: {len(bulletins)} bulletins, {len(dossier_lijst)} dossiers -> {DIST}")


if __name__ == "__main__":
    main()
