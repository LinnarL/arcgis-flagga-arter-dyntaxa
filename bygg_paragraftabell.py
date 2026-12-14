# -*- coding: utf-8 -*-
"""
Bygger paragrafer.json: vilken paragraf i artskyddsförordningen (2007:845) ett taxon är
fridlyst enligt. Körs om när förordningen ändrats:

    propy bygg_paragraftabell.py

Källa: https://data.riksdagen.se/dokument/sfs-2007-845.text
- Bilaga 1, arter märkta N eller n: djur 4 a §, växter 7 § (bara N).
- Bilaga 2, tabellen per art: 5 a, 6, 8 eller 9 §; "(vissa län)" när fridlysningen där bara
  gäller i några län.
- Grupposter (orkidéer, lummerväxter, fladdermöss, valar) är inskrivna i GROUPS.
- 4 § (alla vilda fåglar) sätts av verktyget, inte av tabellen.
Namnen slås upp mot Dyntaxa (bara exakta träffar). Namn som inte finns där skrivs ut; de är
främst arter utanför Sverige, men kontrollera listan.
"""
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import re
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
URL = "https://data.riksdagen.se/dokument/sfs-2007-845.text"
GROUPS = {"Orchidaceae": "8 §", "Lycopodiaceae": "9 §",        # bilaga 2
          "Chiroptera": "4 a §", "Cetacea": "4 a §"}           # bilaga 1, "alla arter"
# Stavfel och författarnamn i förordningstexten som annars gör att en svensk art missas.
FIXES = {"Leucorrhina": "Leucorrhinia", "Rouy Asplenium": "Asplenium",
         "Mentha ×gracilis": "Mentha × gracilis"}
# Arter som Dyntaxa har under ett annat namn eller en annan rang än bilaga 1 (märkta N).
EXTRA = {"Dianthus arenarius": "7 §",           # subsp. arenarius, den enda i Sverige
         "Silene involucrata": "7 §",           # Silene furcata subsp. angustiflora
         "Rhinanthus osiliensis": "7 §",        # Rhinanthus oesilensis
         "Sorbus teodori agg.": "7 §",          # Sorbus teodori
         "Botrychium tenebrosum": "7 §"}        # ingår i Botrychium simplex
FLAG = re.compile(r"^((?:(?:S|B|J|x|P|N|n|F|M|Ht|Hs|-) +){2,}"
                  r"(?:(?:S|B|J|x|P|N|n|F|M|Ht|Hs|-)(?: |$))?)\s*(.*)$")
LATIN = re.compile(r"^([A-Z][a-zë-]+)(?: (?:[x×] )?([a-zë-]+))?"
                   r"(?:.*? (?:subsp\.|ssp\.|var\.) ([a-z-]+))?")


def _pyt():
    loader = importlib.machinery.SourceFileLoader(
        "flagga", os.path.join(HERE, "FlaggaArterDyntaxa.pyt"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("flagga", loader))
    loader.exec_module(module)
    return module


def _fix(text):
    for wrong, right in FIXES.items():
        text = text.replace(wrong, right)
    return text


def _annex1(lines):
    """[(namnkandidater, paragraf)] för arter märkta N eller n."""
    start = next(i for i, l in enumerate(lines) if l.strip() == "DJUR")
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "Bilaga 2")
    entries, plants = [], False
    for line in lines[start:end]:
        s = line.strip()
        m = FLAG.match(s)
        if s in ("VÄXTER", "Växter"):
            plants = True
        elif m and s:
            entries.append([m.group(1).split(), m.group(2), plants])
        elif line.startswith("   ") and entries and s:
            entries[-1][1] += " " + s
    if not any(e[2] for e in entries):
        raise SystemExit("Hittar inte växtdelen i bilaga 1; kontrollera rubriken.")
    out = []
    for flags, text, is_plant in entries:
        if not ("N" in flags or (not is_plant and "n" in flags)):
            continue
        # "populationer utanför Sverige, ...": skyddet gäller inte i Sverige (bäver).
        if re.search(r"utanför[^)]*\bSverige\b", " ".join(text.split())):
            continue
        m = LATIN.match(_fix(" ".join(text.split())))
        if not m:
            continue                  # "samtliga övriga arter": täcks av GROUPS
        genus, species, infra = m.groups()
        # Underart skriven utan "subsp." (Natrix natrix corsa): får inte bli hela arten.
        third = re.match(r"^[A-Z][a-z-]+ [a-z-]+ ([a-z-]+)(?: \(|$)",
                         _fix(re.split(r"\s{2,}", text)[0]))
        infra = infra or (third.group(1) if third else None)
        if species is None or species == "spp":
            names = [genus]
        else:
            binomial = genus + " " + species
            names = ([binomial] if not infra else
                     ["{} {}{}".format(binomial, rank, infra) for rank in ("", "subsp. ", "var. ")])
            if not infra:
                names.append(binomial + " agg.")
        out.append((names, "7 §" if is_plant else "4 a §"))
    return out


def _annex2(lines):
    """[(namnkandidater, paragraf)] ur tabellen i bilaga 2."""
    start = next(i for i, l in enumerate(lines) if l.strip() == "Bilaga 2")
    out, block = [], []
    for line in lines[start:] + [""]:
        if line.strip():
            block.append(line.strip())
            continue
        text = " ".join(" ".join(block).split())
        block = []
        m = re.search(r"^(.*?) (\d+(?: a)?) § (?:\S+ )?(?:Strikt|Förstärkt|Grundläggande|Begränsat) "
                      r"skydd(.*)$", text)
        if not m:
            continue
        # Latinet står i parentes efter det svenska namnet, eller ensamt när svenskt namn saknas.
        paren = re.search(r"\(([A-Z][^()]*(?:\([^()]*\))?[^()]*)\)$", m.group(1))
        latin = paren.group(1) if paren else m.group(1)
        latin = re.sub(r"^.*?Förordning \(\d{4}:\d+\)\. ", "", latin)
        latin = re.sub(r"\s*\([^()]*\)", "", latin)
        para = m.group(2) + " §"
        if "Fridlysningen gäller i" in m.group(3):
            para += " (vissa län)"
        out.append(([_fix(latin.replace("× ", "×"))], para))
    return out


def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "ArcGIS-FlaggaArterDyntaxa"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read().decode("utf-8-sig", "replace")
    lines = raw.replace("\r", "").split("\n")
    amended = max(re.findall(r"Förordning \((\d{4}:\d+)\)", raw),
                  key=lambda x: tuple(map(int, x.split(":"))))
    entries = _annex1(lines) + _annex2(lines) + [([n], p) for n, p in EXTRA.items()]
    print("bilageposter:", len(entries), "senast ändrad genom", amended)

    m = _pyt()
    key = (m._saved_key(m.CREDENTIAL_DYNTAXA) or os.environ.get(m.ENV_DYNTAXA)
           or m._saved_key(m.CREDENTIAL_SOS) or os.environ.get(m.ENV_SOS))
    resolver = m.Dyntaxa(key, 100, need_parents=False)

    def lookup(entry):
        names, para = entry
        for name in names:
            hits = resolver._exact(name)
            t = hits[0] if len(hits) == 1 else (resolver._pick(hits, name) if hits else None)
            if t:
                return t["taxonId"], para, name
        return None, para, names[0]

    taxa, groups, missed = {}, {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=m.WORKERS) as pool:
        for taxon_id, para, name in pool.map(lookup, entries):
            if taxon_id is None:
                missed.append("{} ({})".format(name, para))
            else:
                taxa.setdefault(str(taxon_id), set()).add(para)
        for (taxon_id, para, name) in pool.map(lookup, [([n], p) for n, p in GROUPS.items()]):
            if taxon_id is None:
                raise SystemExit("Gruppen {} hittades inte i Dyntaxa.".format(name))
            groups[str(taxon_id)] = [para]
        birds = lookup((["Aves"], "4 §"))[0]
    if birds is None:
        raise SystemExit("Aves hittades inte i Dyntaxa.")

    with open(os.path.join(HERE, "paragrafer.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"sfs": amended, "birds": birds,
                   "taxa": {k: sorted(v) for k, v in sorted(taxa.items())}, "groups": groups},
                  fh, ensure_ascii=False, indent=0)
    print("taxa i tabellen:", len(taxa), "| ej hittade:", len(missed))
    for x in sorted(missed):
        print("   ", x)


if __name__ == "__main__":
    main()
