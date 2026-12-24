# onder/streep

Statische site van Onderstreep, een Nederlands nieuwsbulletin dat elke ochtend om 07:00 alleen brengt wat echt is veranderd (een besluit, een uitspraak, een gebeurtenis) en gevolgen heeft voor mensen in Nederland. Slogan: "Het nieuws, onderstreept." Regel: "Elke ochtend om zeven: alleen wat echt is veranderd." Nooit "gisteren" of "besloten" in slogan of bio. Elk bericht wordt gescoord op vier criteria (hardheid, reikwijdte, houdbaarheid, nieuwheid, elk 0–4) en verschijnt alleen vanaf 11 van 16, met hardheid minimaal 2. De eigenaar is Robbert-Jan Das; het project is persoonlijk, zonder advertenties en zonder politieke kleur.

## Hoe de site werkt

- `bulletins/JJJJ-MM-DD.json`: één bestand per publicatiedag. `build.py` maakt daar de hele site van (voorpagina, bulletinpagina's, Kroniek met jaar- en maandpagina's, dossiers, feeds). Zie `README.md` voor het formaat.
- `dossiers/<slug>.json`: onderwerpen die vaker terugkomen, met een gedateerd verloop.
- `templates/`: de sjablonen. `static/`: stijl, favicon, profielbeeld. `rubriek.json`: de criteria en labels.
- GitHub Actions bouwt en publiceert bij elke push naar `main` én elke ochtend om 07:00 Nederlandse tijd (zie Publiceren); de site staat op https://onderstreep.nl.
- Een bulletin wordt 's avonds (sweep om 22:00) gepusht met de datum van morgen; `build.py` toont het pas vanaf 07:00 op die datum. Een bulletin van morgen in de map is dus normaal, niet een fout.

## Publiceren

- De site wordt gebouwd bij elke push naar `main` (niet als alleen `verzameld/` verandert) en door de wekker.
- De wekker: cron-job.org start elke ochtend om 07:00 en 07:15 (Europe/Amsterdam) de workflow `publiceer.yml` via workflow_dispatch, met een GitHub-sleutel die alleen Actions mag starten op deze repository. De sleutel verloopt op 2 februari 2027. De cron in `publiceer.yml` blijft als reserve, maar GitHub voert die op deze repository uren te laat uit.
- Controleren: tabblad Actions, een run "Bouw en publiceer" met workflow_dispatch rond 07:00.

## Verzamelen

- `verzamel.py` leest de eindpunten uit het veld `verzamel` in `redactie/bronnen.json` (feed, pagina of sru) en bewaart elk nieuw item als één regel in `verzameld/JJJJ-MM-DD.jsonl` (datum van ophalen, Nederlandse tijd). `verzameld/gezien.json` onthoudt wat al gezien is; `verzameld/status.json` zegt per eindpunt of het lukte en welke feeds een pagina zelf aankondigt.
- Het draait op GitHub (`.github/workflows/verzamel.yml`) en legt zelf vast in `verzameld/`. Doe daarom vóór elke push `git pull --rebase`.
- Van besluiten van algemene strekking in Staatsblad en Staatscourant (wetten, AMvB's, regelingen, beleidsregels, avv's, adviezen van de Raad van State) bewaart het script ook de tekst, in `verzameld/tekst/<nummer>.txt`; de regel in het dagbestand verwijst ernaar in het veld `tekst` en heeft de zinnen over de ingangsdatum in `inwerkingtreding`. Teksten boven de 30.000 tekens zijn afgekapt (begin en slot). Stukken over personen krijgen geen tekst.
- Het eindpunt `rechtspraak` leest de open data van de Rechtspraak: nieuwe uitspraken van de Hoge Raad, de Centrale Raad van Beroep en het College van Beroep voor het bedrijfsleven, met de inhoudsindicatie in `omschrijving`. Uitspraken komen vaak dagen tot weken na de uitspraakdatum online; die datum staat in de kop. De Raad van State komt via zijn eigen nieuwspagina (168 uitspraken per woensdag is te veel).
- Regels met `"basis": true` stonden al op een pagina bij de eerste meting van dat eindpunt en zijn geen nieuws.
- Bij nieuwssites (laag vangnet) worden alleen kop en link bewaard; de repository is openbaar.
- De sweep leest `verzameld/` in plaats van zelf te zoeken, en voert elk item van 9 of hoger terug naar de primaire bron. De automatische sweep (geplande taak bij Claude) volgt `redactie/avondsweep.md`; verbeteringen aan het verloop horen in dat bestand, niet in de taak.
- Proefdraaien zonder iets weg te schrijven: `python3 verzamel.py --droog --alleen NOS`. Met `--vers` erbij doet het script alsof niets eerder gezien is.

## Pauze

- `pauze.json` bevat alleen `begindatum` en `tekst`; het is een melding, geen filter: bulletins worden nooit weggelaten.
- Voorpagina: `tekst` staat boven het bulletin zolang het bovenste zichtbare bulletin ouder is dan de begindatum; het eerste nieuwe bulletin laat hem vanzelf verdwijnen.
- Kroniek: zonder nieuwer bulletin staat bij de weken vanaf de begindatum "Onder/streep verschijnt sinds … niet."; daarna blijvend bij de weken in het gat "Onder/streep verscheen niet van … tot en met [dag vóór het eerste nieuwe bulletin]." Een volgende pauze krijgt een nieuwe begindatum in `pauze.json`.

## Werkwijze

- Begin elk gesprek met `git pull`, zodat de map gelijkloopt met GitHub (er wordt ook via de browser geüpload).
- Controleer na elke wijziging met `.venv/bin/python build.py` (zie Bouwen); de bouw weigert berichten onder de drempel.
- Commit-berichten in het Nederlands, kort: "Bulletin 2026-10-18", "Introregel in Atkinson".
- Push pas na een geslaagde lokale bouw, en zeg bij elke push kort wat er is veranderd.
- `dist/` is bouwuitvoer en staat in `.gitignore`; nooit committen.

## Bouwen

- Bouwen gaat altijd met `.venv/bin/python build.py`, kaarten maken met `.venv/bin/python merk/maak_kaarten.py`. `python` bestaat niet op deze Mac en de systeem-`python3` is 3.9, te oud.
- Ontbreekt `.venv` (staat in `.gitignore`), maak hem dan opnieuw met dezelfde stappen:
  1. `/opt/homebrew/bin/python3.12 -m venv .venv`
  2. `.venv/bin/pip install jinja2 pillow`

## Redactionele regels voor berichten

- Kop: één zin, wat er is veranderd, geen vraag, geen citaat, geen bijvoeglijk naamwoord. De kop begint bij wat er voor de lezer verandert, niet bij wie het besloot; de afzender en de naam van de wet staan in Wat en in de bronregel (uitzondering: de afzender is zelf het nieuws). Verschenen koppen blijven zoals ze zijn.
- Vier labels: Wat, Voor wie, optioneel Verloop (wat eraan voorafging en wat erna komt, alleen wat vaststaat), Onbekend. Ze staan in de regel en de alinea's worden als één doorlopend stuk geschreven, niet als vier losse antwoorden. Getallen en data in plaats van bijwoorden.
- Lengte: zo lang als de feiten vragen, bovengrens 210 woorden per bericht; Wat boven de 120 woorden wordt geknipt in twee alinea's (lege regel in de JSON).
- Geen citaten, geen reacties, geen speculatie, geen waardende woorden (omstreden, eindelijk, hard, drastisch, historisch).
- Bron is altijd de primaire bron: het besluit, het vonnis, de publicatie. Zonder primaire bron geen bericht.
- Geen uitroeptekens, geen emoji, geen hashtags. Typografische apostrof en aanhalingstekens.
- Volgorde en scores berekent `build.py`; niet handmatig sorteren.

## Niet doen zonder expliciete opdracht

- De drempel (11), de schaal (0–4) of `rubriek.json` veranderen.
- Bestaande bulletins herschrijven; een fout wordt gecorrigeerd met een zichtbare, gedateerde correctie in het bericht.
- Het beeld is een som: al het nieuws onder elkaar, wat niet telt wordt doorgestreept, wat echt is veranderd staat "onder de streep". Nooit "boven de streep". Uitleg: "Elke dag zetten we het nieuws onder elkaar, als een som. Wat niet telt, strepen we door. Wat echt is veranderd, staat onder de streep."
- De drie lettertypes, de zwart-witopmaak of de vaste regels ("Vandaag niets.", "Streep eronder.") aanpassen.
- Iets plaatsen op sociale media of een nieuwsbrief versturen; dat loopt via andere systemen.
- Bestanden buiten deze map aanraken.

## Kaarten maken

Opdracht: "maak kaarten" (of "bouw, maak kaarten en push").
- `.venv/bin/python merk/maak_kaarten.py bulletins/JJJJ-MM-DD.json` maakt alle beelden van dat bulletin in `social/JJJJ-MM-DD/`: carrousel (Instagram, Facebook, Threads), stories (Instagram, Facebook), `-overzicht.png` (WhatsApp) en `-overzicht-vierkant.png` (LinkedIn).
- Lettertypes komen uit `merk/lettertypes/`. Pillow zit in `.venv` (zie Bouwen).
- `social/` staat in `.gitignore`: beelden worden nooit gecommit.
- Open na afloop de map in de Finder (`open social/JJJJ-MM-DD`).
