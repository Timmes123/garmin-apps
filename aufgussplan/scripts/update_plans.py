#!/usr/bin/env python3
"""Liest die Aufgusspläne von den Websites der Saunen und aktualisiert plans/*.json.

Pro Sauna gibt es eine Funktion, die die Einträge von der Website liest. Geschrieben
wird nur, wenn sich die Einträge geändert haben; dann steigt "version", damit die Uhr
den neuen Plan übernimmt. Aufruf: python update_plans.py [sauna …] [--check] [--force]
"""
import datetime
import html
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

PLANS = Path(__file__).resolve().parent.parent / "plans"
USER_AGENT = "garmin-apps-aufgussplan (+https://github.com/Timmes123/garmin-apps)"


def fetch(url):
    """Lädt eine Seite; einzelne Zeitüberschreitungen werden durch neue Versuche abgefangen."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.read().decode("utf-8", errors="replace")
        except OSError as error:
            last_error = error
            time.sleep(2)
    raise last_error


def text(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def plain(value):
    """Typografische Striche und Anführungszeichen als einfache Zeichen, die jede Uhrenschrift kennt."""
    for fancy, simple in (("–", "-"), ("—", "-"), ("„", '"'), ("“", '"'), ("”", '"'), ("‚", "'"), ("‘", "'"), ("’", "'")):
        value = value.replace(fancy, simple)
    return value


def obermaintherme():
    """Liste "Aufguss- & Wohlfühlprogramm": je Aufguss ein Block mit Zeit, Name, Sauna, Temperatur."""
    page = fetch("https://www.obermaintherme.de/pages/aufgussplan")
    # Gibt es mehrere Listen (z. B. "ab 01.12."), gilt die erste, die aufgeklappt angezeigt wird
    lists = re.split(r'class="aufgussplan-liste__title', page)
    if len(lists) < 2:
        raise ValueError("Liste 'aufgussplan-liste' nicht gefunden")
    entries = []
    for intensity_from, intensity_to, block in re.findall(
            r'class="aufgussplan-aufguss[^"]*"\s+data-intensity-from="(\d+)"\s+data-intensity-to="(\d+)"(.*?)'
            r'aufgussplan-aufguss__intensity', lists[1], re.S):
        cells = {key: plain(text(value)) for key, value in
                 re.findall(r'aufgussplan-aufguss__(\w+)[^"]*">(.*?)</div>', block, re.S)}
        time = re.match(r"(\d{1,2})\.(\d{2})", cells["time"])
        entry = {
            "t": f"{int(time.group(1)):02d}:{time.group(2)}",
            # "*" verweist nur auf die Fußnote "Welche Maske … Infotafel"
            "n": cells["title"].rstrip("*").strip(),
            "s": cells["sauna"],
        }
        if cells.get("temperature"):
            entry["c"] = cells["temperature"].replace(" °C", "°C")
        # Intensität in Tropfen, "to" > 0 ist eine Spanne; ohne Tropfen sind es Masken/Rituale
        drops = [int(level) for level in (intensity_from, intensity_to) if int(level)]
        if drops:
            entry["i"] = drops
        else:
            entry["r"] = 1
        # "An Tagen mit Öffnungszeiten bis 21.00 Uhr findet der letzte Aufguss um 20.10 Uhr statt."
        if entry["t"] > "20:10":
            entry["l"] = 1
        entries.append(entry)
    return entries


def fuerthermare():
    """Tagesplan von aufgussplan.de: zeigt nur die heute noch kommenden Aufgüsse."""
    # Die Legende ordnet den Symbolbildern ihre Bedeutung zu ("Stufe 3 (normal)", "Musik", …)
    legend_page = fetch("https://www.aufgussplan.de/standort/fuerth")
    legend = {
        icon: text(label)
        for icon, label in re.findall(
            r'eigenschaft/([a-f0-9-]+)\.png" alt="" class="icon" />\s*<span class="txt">(.*?)</span>', legend_page, re.S)
    }
    page = fetch("https://www.aufgussplan.de/content/fuerth")
    entries = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = dict(re.findall(r'<td class="(\w+)\s*">(.*?)</td>', row, re.S))
        if "zeit" not in cells:
            continue
        # Die nächsten Aufgüsse und die späteren Zeilen sind unterschiedlich aufgebaut
        name = re.search(r'<(?:span class="title"|div class="aufguss")>(.*?)</(?:span|div)>', cells["aufguss"], re.S)
        sauna = text(cells["sauna"])
        place = re.match(r"(.*?)\s*\[(.*)\]\s*$", sauna)
        entry = {
            "t": re.search(r"\d{1,2}:\d{2}", text(cells["zeit"])).group(0).zfill(5),
            "n": text(name.group(1)) if name else "Aufguss",
            "s": place.group(1) if place else sauna,
        }
        if place:
            entry["c"] = place.group(2)
        tags = []
        for icon in re.findall(r"eigenschaft/([a-f0-9-]+)\.png", cells.get("duft", "")):
            label = legend.get(icon, "")
            level = re.match(r"Stufe (\d)", label)
            if level:
                entry["i"] = [int(level.group(1))]
            elif label == "Salz-Peeling":
                entry["r"] = 1
            elif label and label != "Aufguss":
                tags.append(label)
        if tags:
            entry["g"] = ", ".join(tags)
        scent = re.search(r'<span class="dufttext[^"]*">(.*?)</span>', cells.get("duft", ""), re.S)
        if scent and text(scent.group(1)):
            entry["d"] = text(scent.group(1))
        entries.append(entry)
    return entries


# Die Uhr fordert beim Öffnen der App genau ihre Sauna an; ohne Angabe gilt SCHEDULED
SCRAPERS = {"obermaintherme": obermaintherme, "fuerthermare": fuerthermare}
SCHEDULED = ["obermaintherme"]


def merge_day(old, new):
    """Die Seite zeigt nur kommende Aufgüsse; bereits gelesene frühere des Tages bleiben erhalten."""
    merged = {(e["t"], e["s"]): e for e in old}
    merged.update({(e["t"], e["s"]): e for e in new})
    return sorted(merged.values(), key=lambda e: e["t"])


def dump(plan):
    """JSON mit einem Eintrag pro Zeile, damit Änderungen im Diff lesbar bleiben."""
    marker = "@@ENTRIES{}@@"
    blocks = [schedule["entries"] for schedule in plan["schedules"]]
    slim = dict(plan, schedules=[dict(s, entries=marker.format(i)) for i, s in enumerate(plan["schedules"])])
    out = json.dumps(slim, ensure_ascii=False, indent=2)
    for i, entries in enumerate(blocks):
        lines = ",\n".join("        " + json.dumps(e, ensure_ascii=False) for e in entries)
        out = out.replace(json.dumps(marker.format(i)), "[\n" + lines + "\n      ]")
    return out + "\n"


def main():
    check_only = "--check" in sys.argv
    force = "--force" in sys.argv
    try:
        from zoneinfo import ZoneInfo
        today = datetime.datetime.now(ZoneInfo("Europe/Berlin")).date()
    except Exception:  # Windows ohne tzdata: lokale Zeit
        today = datetime.date.today()
    today_number = int(today.strftime("%Y%m%d"))
    today = today.isoformat()
    failed = False
    for sauna in [arg for arg in sys.argv[1:] if arg and not arg.startswith("--")] or SCHEDULED:
        scrape = SCRAPERS[sauna]
        path = PLANS / f"{sauna}.json"
        plan = json.loads(path.read_text(encoding="utf-8"))
        # Mehrere Uhren oder Saunawechsel: die Website wird höchstens einmal am Tag gelesen
        if plan.get("checked") == today_number and not force:
            print(f"{sauna}: heute schon geprüft")
            continue
        try:
            entries = scrape()
        except Exception as error:  # eine kaputte Seite soll die anderen Saunen nicht blockieren
            print(f"{sauna}: FEHLER {error}")
            failed = True
            continue
        if plan.get("live"):
            if plan.get("date") == today_number:
                entries = merge_day(plan["schedules"][0]["entries"], entries)
        elif len(entries) < 10:
            print(f"{sauna}: FEHLER nur {len(entries)} Einträge gelesen")
            failed = True
            continue
        changed = plan["schedules"][0]["entries"] != entries or plan.get("date", today_number) != today_number
        print(f"{sauna}: {'geändert' if changed else 'unverändert'} ({len(entries)} Einträge)")
        if check_only:
            continue
        if changed:
            plan["schedules"][0]["entries"] = entries
            plan["version"] += 1
            plan["updated"] = today
            if plan.get("live"):
                plan["date"] = today_number
        # "checked" sagt den Uhren, dass die Website heute schon gelesen wurde
        plan["checked"] = today_number
        path.write_text(dump(plan), encoding="utf-8", newline="\n")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
