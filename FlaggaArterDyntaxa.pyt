# -*- coding: utf-8 -*-
"""
Flagga arter från Dyntaxa
=========================

Läser artnamn ur ett fält i ett lager eller en tabell (även Excel och CSV), slår upp varje
namn i Dyntaxa och fyller i valfria fält: rödlistad, skyddad och invasiv (Ja/Nej) samt
rödlistekategori, fridlysningsparagraf, fågeldirektivets och habitatdirektivets bilaga (text).
Utan utdatatabell ändras indata på plats, som i Beräkna fält. Tabellens urval och
definitionsfråga gäller (bara de raderna läses, ändras och kopieras).

Datakällor
----------
Dyntaxa Taxon Service : https://api.artdatabanken.se/taxonservice/v1
                        GET /taxa/search?searchString=&searchFields=Both&pageSize=&page=
                        GET /taxa/{id}/parentids
                        Taxonet bär redlistCategory, till exempel "Sårbar (VU)". Det finns
                        ingen uppslagning på id, bara sökning och föräldrar/barn.
Species Observation System (SOS), artlistor:
                        https://api.artdatabanken.se/species-observation-system/v1
                        GET /TaxonLists/{id}/Taxa -> [{id, scientificName, swedishName, ...}]
                        4 Främmande arter i Sverige, 5 EU-förordning
                        1143/2014, 42 Nationell förteckning över invasiva främmande arter
                        (id kontrollerade 2026-11-24). 9-10, 11, 12 Habitatdirektivets bilaga
                        2, 4 och 5; 15, 16 Fågeldirektivets bilaga 1 och 2 (2026-12-14).
Artskyddsförordningen  : paragrafer.json, byggd ur riksdagens text av bygg_paragraftabell.py.
                        Paragrafen finns varken i Dyntaxa eller SOS.
Lokal nedladdning     : valfri Darwin Core Archive (dwca.zip) med Dyntaxas hela taxonomi,
                        tabbseparerad: Taxon.csv (accepterade namn och synonymer),
                        VernacularName.csv och SpeciesDistribution.csv (rödlistekategori i
                        threatStatus). Ersätter Taxon Service; artlistorna kommer från SOS.
Nycklar               : https://api-portal.artdatabanken.se/ (Ocp-Apim-Subscription-Key).
                        En Dyntaxa-nyckel räcker för namn och rödlistning. SOS-nyckeln krävs
                        för invasiv och direktivbilagorna, och fungerar också mot Dyntaxa (kontrollerat);
                        Dyntaxa-nyckeln fungerar inte mot SOS (HTTP 401).

Regler
------
- Namnet jämförs utan hänsyn till versaler med alla namn (svenska, vetenskapliga,
  synonymer) på accepterade taxa. Auktor, "cf." och avslutande "sp." tas bort först.
- Finns inget exakt namn används närmaste träff: söker på delar av namnet och rankar med
  difflib. Träffen måste nå Minsta likhet och får inte ligga nära ett annat taxon.
- Rödlistad: taxonets egen kategori i Dyntaxa ingår i de valda kategorierna. Invasiv:
  taxonet eller något taxon över det (art, släkte, familj) finns i artlistan, så
  en underart av en fridlyst art räknas som invasiv.
- Skyddad och Fridlyst enligt: fåglar 4 §; annars tabellens post för taxonet, i andra hand för taxa över
  det (art, släkte), i tredje hand grupposter (orkidéer 8 §, lummerväxter 9 §).
- Excel och CSV går bara att läsa i arcpy och kräver därför en utdatatabell.
- Namn som inte kan matchas (eller är tomma) lämnas oförändrade och varnas om. Nej betyder
  alltså att taxonet hittades och inte ingår i listan, aldrig att uppgiften saknas.
- Fältvärden: textfält får Ja/Nej, heltalsfält 1/0. Har fältet en kodad domän används den
  kod vars kod eller beskrivning är ja/nej (1/0, yes/no, true/false).
- Skriv om artnamn (valfritt): namnet ersätts med Dyntaxas rekommenderade namn i samma
  kategori som det matchade namnet (svenskt -> svenskt, vetenskapligt eller synonym ->
  vetenskapligt), med stor första bokstav. Rättar alltså stavning vid närmaste träff och
  synonymer. Taxa över artnivå och namn som inte ryms i fältet lämnas oförändrade.

Verktygstipsen skrivs till <verktygslåda>.<verktyg>.pyt.xml från TOOLTIPS när
verktygslådan laddas.
"""
import concurrent.futures
import contextlib
import csv
import difflib
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from xml.sax.saxutils import escape

import arcpy

# =============================================================================
# Konstanter
# =============================================================================

DYNTAXA_API = "https://api.artdatabanken.se/taxonservice/v1"
SOS_API = "https://api.artdatabanken.se/species-observation-system/v1"
ENV_DYNTAXA = "DYNTAXA_KEY"
ENV_SOS = "ARTDATABANKEN_API_KEY"
# Samma post som Rapportera till Artportalen, så en sparad nyckel gäller båda verktygen.
CREDENTIAL_SERVICE = "Artdatabanken API (ArcGIS-verktyg)"
CREDENTIAL_DYNTAXA = "dyntaxa"
CREDENTIAL_SOS = "sos"
USER_AGENT = "ArcGIS-FlaggaArterDyntaxa"
HTTP_TIMEOUT = 60
HTTP_RETRIES = 6

PAGE_SIZE = 100
MAX_PAGES = 3
WORKERS = 4
MAX_LISTED = 30                # högst så många namn per varning i loggen
AMBIGUITY_MARGIN = 0.02        # närmaste träff får inte ha ett annat taxon så här nära

DEFAULT_MIN_SIMILARITY = 85

LISTS_BIRD = {"1": (15,), "2": (16,)}                  # bilaga -> artlistor i SOS
LISTS_HABITAT = {"2": (9, 10), "4": (11,), "5": (12,)}
PARAGRAPH_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paragrafer.json")
DYNTAXA_PAGE = "https://artfakta.se/metadata/dyntaxa"
BUNDLED_DWCA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dwca.zip")
FLAG_PARAMS = ("red_field", "prot_field", "inv_field",
               "cat_field", "para_field", "bird_field", "hab_field")
TEXT_FIELDS = {"cat": 10, "para": 50, "bird": 50, "hab": 50}   # nya textfälts längd
LABELS = {"red": "Rödlistad", "prot": "Skyddad", "inv": "Invasiv",
          "cat": "Rödlistekategori", "para": "Fridlyst enligt",
          "bird": "Fågeldirektivet", "hab": "Habitatdirektivet"}
RED_CATEGORIES = {             # visningsnamn -> förkortning i Dyntaxas redlistCategory
    "Nationellt utdöd (RE)": "RE",
    "Akut hotad (CR)": "CR",
    "Starkt hotad (EN)": "EN",
    "Sårbar (VU)": "VU",
    "Nära hotad (NT)": "NT",
    "Kunskapsbrist (DD)": "DD",
}
DEFAULT_RED = ["Nationellt utdöd (RE)", "Akut hotad (CR)", "Starkt hotad (EN)",
               "Sårbar (VU)", "Nära hotad (NT)"]
INVASIVE_LISTS = {             # visningsnamn -> artlistans id i SOS
    "EU-förordning 1143/2014 (Unionsförteckningen)": 5,
    "Nationell förteckning över invasiva främmande arter": 42,
    "Alla främmande arter i Sverige": 4,
}
DEFAULT_INVASIVE = ["EU-förordning 1143/2014 (Unionsförteckningen)",
                    "Nationell förteckning över invasiva främmande arter"]

YES_WORDS = {"ja", "yes", "1", "true", "j", "y"}
NO_WORDS = {"nej", "no", "0", "false", "n"}

TOOL_SUMMARY = (
    "Slår upp artnamn i Dyntaxa och fyller i valda fält: rödlistad, skyddad (fridlyst) och "
    "invasiv art (Ja/Nej) samt rödlistekategori, fridlysningsparagraf och bilaga i fågel- "
    "och habitatdirektivet. Fungerar på lager, tabeller, Excel och CSV. Namn som inte stavas "
    "exakt matchas mot närmaste träff. Namn som inte kan matchas varnas om och lämnas "
    "oförändrade."
)

_NEW = (" Välj ett befintligt fält eller skriv ett nytt namn, så skapas fältet. Lämna tomt "
        "för att inte fylla i uppgiften.")

TOOLTIPS = {
    "in_table": (
        "Lager, tabell, Excel-blad eller CSV-fil med artnamnen. Utan utdatatabell ändras "
        "fälten på plats, som i Beräkna fält; Excel och CSV kräver en utdatatabell. "
        "Finns ett urval eller en definitionsfråga på lagret gäller bara de raderna. "
        "Spara eller stoppa pågående redigering innan verktyget körs."
    ),
    "name_field": (
        "Textfält med artnamnen. Svenska och vetenskapliga namn och synonymer fungerar, med "
        "eller utan auktor. Namn som slutar på sp. matchas mot släktet. Tomma rader hoppas "
        "över."
    ),
    "red_field": (
        "Fält som sätts till Ja om arten har någon av de valda rödlistekategorierna i "
        "Dyntaxa, annars Nej. Textfält får Ja/Nej och heltalsfält 1/0; har fältet en kodad "
        "domän används dess ja/nej-värden." + _NEW
    ),
    "prot_field": (
        "Fält som sätts till Ja om arten är fridlyst enligt artskyddsförordningen (samma "
        "tabell som Fridlyst enligt), annars Nej. Alla vilda fåglar är fridlysta. En "
        "underart av en fridlyst art räknas som skyddad. Fridlyst bara i vissa län ger Ja." + _NEW
    ),
    "inv_field": (
        "Fält som sätts till Ja om arten finns i någon av de valda artlistorna för invasiva "
        "arter, annars Nej. Kräver SOS-nyckel." + _NEW
    ),
    "cat_field": (
        "Textfält som får artens rödlistekategori i Dyntaxa, till exempel VU, NT eller LC. "
        "Tomt om arten inte är bedömd." + _NEW
    ),
    "para_field": (
        "Textfält som får paragrafen i artskyddsförordningen som arten är fridlyst enligt, "
        "till exempel 4 § (alla vilda fåglar), 4 a §, 6 § eller 8 §. Tomt om arten inte är "
        "fridlyst. Bygger på en tabell ur förordningen; loggen visar vilken lydelse. "
        "(vissa län) betyder att arten bara är fridlyst i några län; länsstyrelsernas egna "
        "fridlysningar ingår inte." + _NEW
    ),
    "bird_field": (
        "Textfält som får Bilaga 1, Bilaga 2 eller Bilaga 1, 2 enligt fågeldirektivet, annars "
        "tomt. Kräver SOS-nyckel." + _NEW
    ),
    "hab_field": (
        "Textfält som får bilaga i art- och habitatdirektivet, till exempel Bilaga 2, 4, "
        "annars tomt. Kräver SOS-nyckel." + _NEW
    ),
    "out_table": (
        "Valfri ny tabell: geodatabastabell, .dbf, .xlsx eller .csv. Alla rader och fält "
        "kopieras dit (utan geometri) och uppgifterna fylls i där; indata ändras inte. "
        "CSV skrivs med semikolon och decimalkomma. Lämna tomt för att ändra indata på plats. "
        "En befintlig fil skrivs över om Överskriv utdata är på."
    ),
    "fix_names": (
        "Skriver om artnamnsfältet till Dyntaxas rekommenderade namn med stor första "
        "bokstav, till exempel backsipa -> Backsippa. Svenska namn blir svenska och "
        "vetenskapliga namn och synonymer blir gällande vetenskapligt namn. Taxa över "
        "artnivå (till exempel namn på sp.) och namn som inte matchas lämnas oförändrade. "
        "Varje ändring skrivs i loggen."
    ),
    "red_cats": (
        "Rödlistekategorier som räknas som rödlistad. Standard är RE, CR, EN, VU och NT. "
        "Kunskapsbrist (DD) ingår i Artdatabankens rödlista men är ingen hotkategori och är "
        "därför bortvald som standard. Gäller bara när ett fält för rödlistad är valt."
    ),
    "inv_lists": (
        "Artlistor som räknas som invasiv. Standard är EU:s förteckning och den nationella "
        "förteckningen. Alla främmande arter i Sverige är en mycket större lista (omkring "
        "5 000 taxa) som också innehåller arter som inte är invasiva. Gäller bara när ett "
        "fält för invasiv är valt."
    ),
    "dwca_file": (
        "Nedladdning av Dyntaxa (dwca.zip). Förvald är filen som följer med verktyget. Namn, "
        "släktskap och rödlistekategori slås upp i filen: snabbt och utan Dyntaxa-nyckel. "
        "Uppgifterna är så gamla som filen; en nyare hämtas på " + DYNTAXA_PAGE + ". Töm "
        "fältet för att i stället slå upp på nätet. Invasiv och direktivbilagorna hämtas "
        "alltid från SOS."
    ),
    "log_table": (
        "Valfri tabell (geodatabas, .dbf, .xlsx eller .csv) med körningens varningar, fel och "
        "närmaste träffar att kontrollera: en rad per namn med typ, namn, antal rader och "
        "meddelande. Alla namn kommer med, även de som loggen kortar av. Tabellen skapas "
        "även om den blir tom."
    ),
    "db_info": (
        "Datum då den valda Dyntaxa-filen skapades och sidan där en nyare kan hämtas: "
        + DYNTAXA_PAGE
    ),
    "min_similarity": (
        "Hur lik närmaste träff i Dyntaxa ska vara i procent när namnet inte finns exakt. "
        "Standard är 85. Lägre värde ger fler träffar och större risk för fel taxon; 100 "
        "kräver exakt namn. Varje närmaste träff skrivs i loggen så att den kan kontrolleras."
    ),
    "dyntaxa_key": (
        "Prenumerationsnyckel för Dyntaxa Taxon Service från api-portal.artdatabanken.se. "
        "Lämnas den tom används en sparad nyckel, miljövariabeln " + ENV_DYNTAXA + " eller "
        "SOS-nyckeln, som också fungerar mot Dyntaxa. Nyckeln sparas i projektets "
        "geoprocessing-historik om den skrivs här."
    ),
    "sos_key": (
        "Prenumerationsnyckel för Species Observation System, krävs för invasiv och "
        "direktivbilagorna. Lämnas den tom används en sparad nyckel eller miljövariabeln "
        + ENV_SOS + ". Nyckeln sparas i projektets geoprocessing-historik om den skrivs här."
    ),
    "save_keys": (
        "Sparar nycklarna i Windows Autentiseringshanteraren på den här datorn, efter att de "
        "har klarat ett testanrop. De används sedan när fälten lämnas tomma."
    ),
}


# =============================================================================
# Hjälpfunktioner: nycklar
# =============================================================================

def _saved_key(user):
    try:
        import keyring
        return keyring.get_password(CREDENTIAL_SERVICE, user) or ""
    except Exception:
        return ""


def _key(parameter, user, env):
    """Nyckel i ordningen: fältet, Autentiseringshanteraren, miljövariabeln."""
    value = (parameter.valueAsText or "").strip() if parameter is not None else ""
    return value or _saved_key(user) or os.environ.get(env, "").strip()


def _keys(p_dyntaxa, p_sos):
    """(Dyntaxa-nyckel, SOS-nyckel). SOS-nyckeln fungerar också mot Dyntaxa."""
    sos = _key(p_sos, CREDENTIAL_SOS, ENV_SOS)
    return _key(p_dyntaxa, CREDENTIAL_DYNTAXA, ENV_DYNTAXA) or sos, sos


def _missing_key_text(what, env):
    return ("Ingen {} angiven. Fyll i fältet, spara en nyckel med Spara nycklarna på den här "
            "datorn, eller sätt miljövariabeln {}. Nyckeln hämtas på "
            "api-portal.artdatabanken.se.".format(what, env))


def _remember_keys(p_dyntaxa, p_sos, need_sos, messages):
    """Spara nycklar som skrivits i fälten och klarat ett testanrop (annars ValueError)."""
    import keyring
    saved = []
    dyn = (p_dyntaxa.valueAsText or "").strip()
    sos = (p_sos.valueAsText or "").strip()
    if dyn:
        _get_json(DYNTAXA_API + "/taxa/search?searchString=abborre&searchFields=Both&pageSize=1",
                  dyn, "Dyntaxa")
        keyring.set_password(CREDENTIAL_SERVICE, CREDENTIAL_DYNTAXA, dyn)
        saved.append("Dyntaxa")
    if sos and need_sos:
        _get_json(SOS_API + "/TaxonLists", sos, "SOS")
        keyring.set_password(CREDENTIAL_SERVICE, CREDENTIAL_SOS, sos)
        saved.append("SOS")
    if saved:
        messages.addMessage("Nyckel för {} sparad i Windows Autentiseringshanteraren."
                            .format(" och ".join(saved)))


# =============================================================================
# Hjälpfunktioner: HTTP
# =============================================================================

def _http(request, what):
    """Skicka en begäran med omförsök vid 408, 429, 5xx och nätverksfel."""
    for attempt in range(HTTP_RETRIES):
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ValueError("{} godkände inte nyckeln (HTTP {}). Kontrollera nyckeln och "
                                 "att prenumerationen omfattar {} på api-portal.artdatabanken.se."
                                 .format(what, exc.code, what))
            if exc.code not in (408, 429) and exc.code < 500:
                raise ValueError("{} svarade HTTP {}: {}".format(
                    what, exc.code, exc.read()[:300].decode("utf-8", "replace")))
            wait = int(exc.headers.get("Retry-After") or 0) or 2 ** attempt
        except OSError:
            wait = 2 ** attempt
        time.sleep(min(wait, 30))
    raise ValueError("{} svarar inte efter {} försök. Försök igen senare."
                     .format(what, HTTP_RETRIES))


def _get_json(url, key, what):
    req = urllib.request.Request(url, headers={"Ocp-Apim-Subscription-Key": key,
                                               "User-Agent": USER_AGENT})
    return json.loads(_http(req, what).decode("utf-8"))


# =============================================================================
# Hjälpfunktioner: namn och Dyntaxa
# =============================================================================

_AUTHOR = re.compile(r"^([A-Z][a-z-]+ [a-z-]+)( [A-Z(].*| \w+\.)$")


def _clean(name):
    """Namnet utan cf., frågetecken, avslutande sp./spp. och auktor."""
    s = re.sub(r"\b(?:cf|aff)\.", " ", str(name), flags=re.I).replace("?", " ")
    s = re.sub(r"\s+spp?\.?$", "", " ".join(s.split()), flags=re.I)
    return _AUTHOR.sub(r"\1", s).strip()


def _fold(text):
    return text.strip().lower().replace("é", "e").replace("×", "x")


def _recommended(t, category):
    return next((n["name"] for n in t["names"]
                 if n["category"]["value"] == category and n["isRecommended"]), "")


def _label(t):
    vet, sv = _recommended(t, "ScientificName"), _recommended(t, "SwedishName")
    return "{} ({})".format(vet, sv) if vet and sv else (vet or sv or str(t["taxonId"]))


def _redlist_abbreviation(t):
    m = re.search(r"\((\w+)\)\s*$", t.get("redlistCategory") or "")
    return m.group(1) if m else None


RANKS_ABOVE_SPECIES = {
    "Genus", "Subgenus", "Section", "Subsection", "Series", "Tribe", "Subtribe", "Family",
    "Subfamily", "Superfamily", "Order", "Suborder", "Superorder", "Class", "Subclass",
    "Superclass", "Phylum", "Subphylum", "Division", "Kingdom", "Subkingdom", "Domain"}


class NoMatch(Exception):
    """Ett namn som inte kan matchas. Skiljs från ValueError, som är fel som stoppar körningen."""


class Dyntaxa:
    """Uppslag av artnamn i Dyntaxa med reglerna i modulens dokumentation."""

    def __init__(self, key, min_similarity, need_parents):
        self.key = key
        self.min_similarity = min_similarity / 100.0
        self.need_parents = need_parents
        self._search_memo = {}
        self._parents_memo = {}

    def _search(self, text, page=1):
        k = (text, page)
        if k not in self._search_memo:
            url = DYNTAXA_API + "/taxa/search?" + urllib.parse.urlencode({
                "searchString": text, "searchFields": "Both", "pageSize": PAGE_SIZE, "page": page})
            self._search_memo[k] = _get_json(url, self.key, "Dyntaxa")
        return self._search_memo[k]

    def parents(self, taxon_id):
        if taxon_id not in self._parents_memo:
            d = _get_json("{}/taxa/{}/parentids".format(DYNTAXA_API, taxon_id), self.key, "Dyntaxa")
            self._parents_memo[taxon_id] = set(d["taxonIds"])
        return self._parents_memo[taxon_id]

    def _exact(self, text):
        """Accepterade taxa som har exakt detta namn (svenskt, vetenskapligt eller synonym)."""
        key = _fold(text)
        hits = {}
        for page in range(1, MAX_PAGES + 1):
            d = self._search(text, page)
            for t in d["data"]:
                if t["status"]["value"] == "Accepted" and any(
                        _fold(n["name"]) == key for n in t["names"]):
                    hits[t["taxonId"]] = t
            if hits or page >= d["totalNrOfPages"]:
                break
        return list(hits.values())

    def _pick(self, hits, text):
        """Ett taxon av flera med samma namn, eller None om det är oklart."""
        key = _fold(text)
        rec = [t for t in hits if any(_fold(n["name"]) == key and n["isRecommended"]
                                      for n in t["names"])]
        if len(rec) == 1:
            return rec[0]
        return self._species_over_subspecies(hits)

    def _species_over_subspecies(self, taxa):
        """Arten när alla taxa är arten och dess underarter eller varieteter, annars None."""
        species = [t for t in taxa if t["category"]["value"] == "Species"]
        if len(species) == 1:
            sid = species[0]["taxonId"]
            if all(t["taxonId"] == sid or sid in self.parents(t["taxonId"]) for t in taxa):
                return species[0]
        return None

    def _nearest(self, text):
        """(taxon, matchat namn, likhet) eller ValueError med orsaken."""
        q = _fold(text)
        best = {}
        ranked = []
        tried = set()
        for k in (max(4, len(q) // 2), max(4, len(q) // 3)):
            if k >= len(q):
                continue
            for frag in (text[:k], text[-k:]):
                if frag in tried:
                    continue
                tried.add(frag)
                for t in self._search(frag)["data"]:
                    if t["status"]["value"] != "Accepted":
                        continue
                    for n in t["names"]:
                        if n["category"]["value"] not in ("SwedishName", "ScientificName"):
                            continue
                        r = difflib.SequenceMatcher(None, q, _fold(n["name"])).ratio()
                        if r > best.get(t["taxonId"], (0,))[0]:
                            best[t["taxonId"]] = (r, t, n["name"])
            ranked = sorted(best.values(), key=lambda x: -x[0])
            if ranked and ranked[0][0] >= self.min_similarity:
                break
        if not ranked or ranked[0][0] < self.min_similarity:
            raise NoMatch("ingen träff i Dyntaxa" + (
                " (närmast: {} {:.0f} %)".format(ranked[0][2], ranked[0][0] * 100)
                if ranked else ""))
        r, t, name = ranked[0]
        tied = [x[1] for x in ranked if r - x[0] < AMBIGUITY_MARGIN]
        if len(tied) > 1:
            t = self._species_over_subspecies(tied)
            if t is None:
                raise NoMatch("flera taxa är lika nära: " + " och ".join(
                    _label(x) for x in tied[:3]))
        return t, name, r

    def resolve(self, name):
        """
        Slår upp ett namn. Returnerar en post med ok, och för träff taxonId, label, name
        (rekommenderat namn i det matchade namnets kategori, stor första bokstav), category,
        redlist (förkortning eller None), how (exakt eller närmaste), sim och ids (taxonet
        och dess föräldrar när de behövs); för miss reason.
        """
        text = _clean(name)
        if not text:
            return {"ok": False, "reason": "namnet är tomt efter rensning"}
        try:
            hits = self._exact(text)
            if len(hits) == 1:
                t, how, sim = hits[0], "exakt", 1.0
            elif hits:
                t = self._pick(hits, text)
                if t is None:
                    raise NoMatch("namnet matchar flera taxa: " +
                                  ", ".join(_label(h) for h in hits[:5]))
                how, sim = "exakt", 1.0
            else:
                t, text, sim = self._nearest(text)
                how = "närmaste"
            ids = (self.parents(t["taxonId"]) | {t["taxonId"]}) if self.need_parents else set()
        except NoMatch as exc:
            return {"ok": False, "reason": str(exc)}
        # Rekommenderat namn i samma kategori som det matchade namnet (synonym -> vetenskapligt)
        cat = next((n["category"]["value"] for n in t["names"]
                    if _fold(n["name"]) == _fold(text)), None)
        name = _recommended(t, "SwedishName" if cat == "SwedishName" else "ScientificName")
        return {"ok": True, "taxonId": t["taxonId"], "label": _label(t),
                "name": name[:1].upper() + name[1:],
                "category": t["category"]["name"], "redlist": _redlist_abbreviation(t),
                "how": how, "sim": sim, "ids": ids,
                "above_species": t["category"]["value"] in RANKS_ABOVE_SPECIES}


def _dwca_date(path):
    """Datum då filen skapades (ur Taxon.csv i arkivet)."""
    with zipfile.ZipFile(path) as z:
        return "{}-{:02}-{:02}".format(*z.getinfo("Taxon.csv").date_time[:3])


def _db_info(path):
    """Raden som visar i dialogen vilken Dyntaxa som används."""
    if not path:
        return "Uppslag på nätet (aktuella uppgifter). " + DYNTAXA_PAGE
    try:
        return "Databasen uppdaterad {}. Nyare: {}".format(_dwca_date(path), DYNTAXA_PAGE)
    except (OSError, KeyError, zipfile.BadZipFile):
        return "Filen går inte att läsa. Hämta en ny på " + DYNTAXA_PAGE


def _paragraph_table():
    try:
        with open(PARAGRAPH_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        raise ValueError("Filen paragrafer.json saknas eller är trasig. Den ska ligga bredvid "
                         "verktygslådan.")


def _paragraph(table, taxon_id, ids):
    """Fridlysningsparagraf för taxonet (ids = taxonet och dess föräldrar), eller ""."""
    found = set(table["taxa"].get(str(taxon_id), ()))
    for source in ("taxa", "groups"):
        if not found:
            found = {p for i in ids for p in table[source].get(str(i), ())}
    if table["birds"] in ids:
        found.add("4 §")
    return ", ".join(sorted(found, key=lambda x: (int(x.split()[0]), x)))


def _annexes(lists, ids):
    """"Bilaga 1, 2" för de bilagor vars artlistor innehåller taxonet, annars ""."""
    hits = [annex for annex, members in lists.items() if ids & members]
    return "Bilaga " + ", ".join(hits) if hits else ""


class LocalDyntaxa(Dyntaxa):
    """Samma uppslag som Dyntaxa, men ur en nedladdad dwca.zip."""

    def __init__(self, path, min_similarity, need_parents):
        super().__init__("", min_similarity, need_parents)
        self.names = {}            # taxon-id -> [(namn, kategori, rekommenderat)]
        self.info = {}             # taxon-id -> (rang, förälder)
        self.redlist = {}
        try:
            with zipfile.ZipFile(path) as z:
                self.date = _dwca_date(path)
                for r in self._rows(z, "Taxon.csv"):
                    taxon_id, status = self._id(r["acceptedNameUsageID"]), r["taxonomicStatus"]
                    if status == "misapplied" or taxon_id is None:
                        continue
                    accepted = status == "accepted"
                    if accepted:
                        self.info[taxon_id] = (r["taxonRank"], self._id(r["parentNameUsageID"]))
                    self.names.setdefault(taxon_id, []).append(
                        (r["scientificName"], "ScientificName", accepted))
                for r in self._rows(z, "VernacularName.csv"):
                    if r["language"] == "sv":
                        self.names.setdefault(self._id(r["taxonId"]), []).append(
                            (r["vernacularName"], "SwedishName", r["isPreferredName"] == "true"))
                for r in self._rows(z, "SpeciesDistribution.csv"):
                    if r["threatStatus"]:
                        self.redlist[self._id(r["taxonId"])] = r["threatStatus"]
        except (OSError, KeyError, zipfile.BadZipFile) as exc:
            raise ValueError("Kan inte läsa Dyntaxa-nedladdningen {}: {}".format(path, exc))
        self.index = [(_fold(n[0]), i) for i, names in self.names.items() if i in self.info
                      for n in names]

    @staticmethod
    def _rows(z, name):
        with z.open(name) as fh:
            text = io.TextIOWrapper(fh, "utf-8-sig", newline="\n")
            header = next(text).rstrip("\r\n").split("\t")
            for line in text:
                yield dict(zip(header, line.rstrip("\r\n").split("\t")))

    @staticmethod
    def _id(urn):
        tail = urn.rsplit(":", 1)[-1]
        return int(tail) if tail.isdigit() else None

    def _taxon(self, taxon_id):
        rank = self.info[taxon_id][0]
        status = self.redlist.get(taxon_id)
        return {"taxonId": taxon_id, "status": {"value": "Accepted"},
                "category": {"value": rank[:1].upper() + rank[1:], "name": rank},
                "redlistCategory": "({})".format(status) if status else None,
                "names": [{"name": n, "category": {"value": c}, "isRecommended": r}
                          for n, c, r in self.names[taxon_id]]}

    def _search(self, text, page=1):
        if (text, page) not in self._search_memo:
            key = _fold(text)
            ids = dict.fromkeys(i for name, i in self.index if key in name)
            self._search_memo[text, page] = {"data": [self._taxon(i) for i in ids],
                                             "totalNrOfPages": 1}
        return self._search_memo[text, page]

    def parents(self, taxon_id):
        found = set()
        parent = self.info.get(taxon_id, (None, None))[1]
        while parent is not None and parent not in found:
            found.add(parent)
            parent = self.info.get(parent, (None, None))[1]
        return found


def _list_ids(list_id, key):
    """Taxon-id i en artlista i SOS."""
    return {x["id"] for x in _get_json("{}/TaxonLists/{}/Taxa".format(SOS_API, list_id),
                                       key, "SOS")}


# =============================================================================
# Hjälpfunktioner: fält
# =============================================================================

def _workspace_path(dataset):
    """Sökväg till filgeodatabasen som innehåller datasetet, eller None."""
    path = os.path.dirname(arcpy.Describe(dataset).catalogPath)
    while path and not path.lower().endswith((".gdb", ".sde")):
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent
    return path or None


def _pick_code(domain, words, what):
    for code, desc in domain.codedValues.items():
        if str(code).strip().lower() in words or str(desc).strip().lower() in words:
            return code
    raise ValueError("Domänen {} har inget värde för {} (väntar ja/nej, 1/0, yes/no eller "
                     "true/false).".format(domain.name, what))


def _yes_no(dataset, field):
    """(värde för Ja, värde för Nej) för ett fält, med hänsyn till typ, längd och domän."""
    if field.type in ("SmallInteger", "Integer"):
        yes, no = 1, 0
    elif field.type == "String":
        yes, no = "Ja", "Nej"
    else:
        raise ValueError("Fältet {} har typen {}. Använd ett textfält eller ett heltalsfält."
                         .format(field.name, field.type))
    if field.domain:
        workspace = _workspace_path(dataset)
        domain = next((d for d in arcpy.da.ListDomains(workspace) if d.name == field.domain),
                      None) if workspace else None
        if domain is not None and domain.domainType == "CodedValue":
            yes = _pick_code(domain, YES_WORDS, "Ja")
            no = _pick_code(domain, NO_WORDS, "Nej")
    need = max(len(str(yes)), len(str(no)))
    if field.type == "String" and field.length < need:
        raise ValueError("Textfältet {} är för kort för {} och {} (längd {}, minst {} behövs)."
                         .format(field.name, yes, no, field.length, need))
    return yes, no


def _read_only(dataset):
    """Excel och textfiler går inte att skriva i med arcpy."""
    d = arcpy.Describe(dataset)
    path = d.catalogPath.lower()
    return d.dataType == "TextFile" or ".xls" in path or path.endswith((".csv", ".txt"))


def _find_field(fields, name):
    """Fältet med detta namn eller alias (utan hänsyn till versaler), eller None."""
    key = name.strip().lower()
    for attr in ("name", "aliasName"):
        for f in fields:
            if getattr(f, attr).lower() == key:
                return f
    return None


def _copied_field(fields, name):
    """Fältet i en kopia som motsvarar indatafältet (dBASE kortar namnen till 10 tecken)."""
    f = _find_field(fields, name) or _find_field(fields, name[:10])
    if f is None:
        raise ValueError("Fältet {} finns inte i den kopierade tabellen.".format(name))
    return f.name


def _write_file(table, path):
    """Skriv tabellen till .xlsx eller .csv med alias som rubriker."""
    fields = [f for f in arcpy.ListFields(table)
              if f.type not in ("OID", "Geometry", "Blob", "Raster")]
    header = [f.aliasName or f.name for f in fields]
    with arcpy.da.SearchCursor(table, [f.name for f in fields]) as cur:
        if path.lower().endswith(".xlsx"):
            import openpyxl
            book = openpyxl.Workbook(write_only=True)
            sheet = book.create_sheet("Blad1")
            sheet.append(header)
            for row in cur:
                sheet.append(list(row))
            book.save(path)
        else:
            def text(v):
                if isinstance(v, float):
                    return str(int(v)) if v.is_integer() else str(v).replace(".", ",")
                return v
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh, delimiter=";")
                writer.writerow(header)
                writer.writerows([text(v) for v in row] for row in cur)


def _write_log(entries, path):
    """Skriv [(typ, namn, antal rader, meddelande)] till en tabell."""
    table = r"memory\logg_" + uuid.uuid4().hex
    arcpy.management.CreateTable("memory", table.split("\\")[1])
    arcpy.management.AddFields(table, [["Typ", "TEXT", "Typ", 20], ["Namn", "TEXT", "Namn", 255],
                                       ["Antal_rader", "LONG", "Antal rader"],
                                       ["Meddelande", "TEXT", "Meddelande", 2000]])
    try:
        with arcpy.da.InsertCursor(table, ["Typ", "Namn", "Antal_rader", "Meddelande"]) as cur:
            for kind, name, rows, text in entries:
                cur.insertRow((kind, name[:255], rows, text[:2000]))
        if path.lower().endswith((".xlsx", ".csv")):
            _write_file(table, path)
        else:
            arcpy.conversion.ExportTable(table, path)
    except PermissionError:
        raise ValueError("Kan inte skriva {}. Stäng filen om den är öppen i Excel.".format(path))
    finally:
        try:
            arcpy.management.Delete(table)
        except arcpy.ExecuteError:
            pass


def _fmt_duration(seconds):
    seconds = int(seconds)
    if seconds < 90:
        return "{} s".format(seconds)
    return "{} min".format(round(seconds / 60))


# =============================================================================
# Körning
# =============================================================================

def _rader(n):
    return "{} {}".format(n, "rad" if n == 1 else "rader")


def _run(in_table, name_field, red_field=None, prot_field=None, inv_field=None,
         red_cats=None, inv_lists=None, min_similarity=DEFAULT_MIN_SIMILARITY,
         dyntaxa_key="", sos_key="", messages=None, workers=WORKERS, fix_names=False,
         cat_field=None, para_field=None, bird_field=None, hab_field=None, out_table=None,
         dwca_file=None, log_table=None):
    """Hela körningen. Returnerar en ordbok med räknare, för test och loggning."""
    flag_fields = {"red": red_field, "prot": prot_field, "inv": inv_field, "cat": cat_field,
                   "para": para_field, "bird": bird_field, "hab": hab_field}
    chosen = {k: v.strip() for k, v in flag_fields.items() if v and v.strip()}
    if not chosen:
        raise ValueError("Välj minst ett fält att fylla i.")
    if len({name_field.lower(), *(v.lower() for v in chosen.values())}) != len(chosen) + 1:
        raise ValueError("Artnamnsfältet och fälten att fylla i måste vara olika fält.")
    if not out_table and _read_only(in_table):
        raise ValueError("Excel och CSV går inte att ändra på plats. Ange en utdatatabell.")
    table = _paragraph_table() if {"prot", "para"} & set(chosen) else None
    need_sos = bool({"inv", "bird", "hab"} & set(chosen))
    if not dyntaxa_key and not dwca_file:
        raise ValueError(_missing_key_text("Dyntaxa-nyckel", ENV_DYNTAXA))
    if need_sos and not sos_key:
        raise ValueError(_missing_key_text("SOS-nyckel", ENV_SOS) +
                         " Den krävs för invasiv och direktivbilagorna.")
    cats = {RED_CATEGORIES[c] for c in (red_cats or DEFAULT_RED)} if red_field else set()
    lists = [INVASIVE_LISTS[c] for c in (inv_lists or DEFAULT_INVASIVE)] if inv_field else []

    source = _find_field(arcpy.ListFields(in_table), name_field)
    if source is None:
        raise ValueError("Fältet {} finns inte i indata.".format(name_field))
    if source.type != "String":
        raise ValueError("Artnamnsfältet {} måste vara ett textfält.".format(name_field))

    # Steg 1: läs namnen. Lagret avgör vilka rader: urval och definitionsfråga gäller.
    messages.addMessage("Steg 1 av 4: läser artnamn")
    counts = {}
    n_rows = n_blank = 0
    with arcpy.da.SearchCursor(in_table, [name_field]) as cur:
        for (value,) in cur:
            n_rows += 1
            text = (value or "").strip()
            if not text:
                n_blank += 1
                continue
            counts[text] = counts.get(text, 0) + 1
    messages.addMessage("    {}, {} unika namn, {} utan namn".format(
        _rader(n_rows), len(counts), n_blank))
    if not counts:
        raise ValueError("Inga artnamn att slå upp i {}.".format(name_field))

    # Steg 2: artlistor i SOS
    invasive = set()
    birds = {}
    habitats = {}
    if need_sos:
        messages.addMessage("Steg 2 av 4: hämtar artlistor från SOS")
        for list_id in lists:
            ids = _list_ids(list_id, sos_key)
            invasive |= ids
            messages.addMessage("    Artlista {}: {} taxa".format(list_id, len(ids)))
        for key, annex_lists, target, what in (
                ("bird", LISTS_BIRD, birds, "Fågeldirektivet"),
                ("hab", LISTS_HABITAT, habitats, "Habitatdirektivet")):
            if key in chosen:
                for annex, list_ids in annex_lists.items():
                    target[annex] = set().union(*(_list_ids(i, sos_key) for i in list_ids))
                    messages.addMessage("    {} bilaga {}: {} taxa".format(
                        what, annex, len(target[annex])))
    else:
        messages.addMessage("Steg 2 av 4: inga artlistor behövs")

    # Steg 3: slå upp namnen
    need_parents = need_sos or table is not None
    if dwca_file:
        messages.addMessage("    Läser Dyntaxa-nedladdningen")
        arcpy.SetProgressorLabel("Läser Dyntaxa-nedladdningen")
        resolver = LocalDyntaxa(dwca_file, min_similarity, need_parents)
        messages.addMessage("    {} taxa. Databasen uppdaterad {}, se {}".format(
            len(resolver.info), resolver.date, DYNTAXA_PAGE))
    else:
        resolver = Dyntaxa(dyntaxa_key, min_similarity, need_parents)
    names = sorted(counts)
    results = {}
    t0 = time.time()
    arcpy.SetProgressor("step", "Slår upp namn i Dyntaxa", 0, len(names), 1)
    messages.addMessage("Steg 3 av 4: slår upp {} namn i Dyntaxa".format(len(names)))
    last_log = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            futures = {pool.submit(resolver.resolve, n): n for n in names}
            for done, fut in enumerate(concurrent.futures.as_completed(futures), 1):
                results[futures[fut]] = fut.result()
                text = "Slår upp namn i Dyntaxa: {} av {}".format(done, len(names))
                if done >= 5 and time.time() - t0 > 5:
                    text += ", ca {} kvar".format(
                        _fmt_duration((time.time() - t0) / done * (len(names) - done)))
                arcpy.SetProgressorPosition(done)
                arcpy.SetProgressorLabel(text)
                if time.time() - last_log > 30:
                    messages.addMessage("    " + text)
                    last_log = time.time()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    # Steg 4: skriv fälten
    messages.addMessage("Steg 4 av 4: skriver {} fält".format(len(chosen)))
    arcpy.SetProgressor("default", "Skriver fält")
    # Med utdatatabell kopieras raderna först (urvalet följer med) och kopian ändras. För
    # Excel och CSV byggs kopian i memory och skrivs till fil på slutet.
    target = in_table
    as_file = bool(out_table) and out_table.lower().endswith((".xlsx", ".csv"))
    if out_table:
        messages.addMessage("    Kopierar raderna")
        target = r"memory\flagga_" + uuid.uuid4().hex if as_file else out_table
        arcpy.conversion.ExportTable(in_table, target)
        name_field = _copied_field(arcpy.ListFields(target), source.name)
    else:
        name_field = source.name
    workspace = None if as_file else _workspace_path(target)

    # Skapa fält som saknas och kontrollera typerna
    fields = arcpy.ListFields(target)
    new_fields = []
    for key, wanted in chosen.items():
        f = _find_field(fields, wanted)
        if f is None:
            valid = arcpy.ValidateFieldName(wanted, os.path.dirname(
                arcpy.Describe(target).catalogPath))
            f = _find_field(fields, valid)
            if f is None:
                new_fields.append([valid, "TEXT", wanted, TEXT_FIELDS.get(key, 10)])
                f = valid
        chosen[key] = getattr(f, "name", f)
    if new_fields:
        arcpy.management.AddFields(target, new_fields)
        messages.addMessage("    Nya fält: " + ", ".join(x[2] for x in new_fields))
    fields = {f.name: f for f in arcpy.ListFields(target)}
    values = {k: _yes_no(target, fields[chosen[k]])
              for k in chosen if k not in TEXT_FIELDS}
    for key in chosen:
        if key in TEXT_FIELDS and fields[chosen[key]].type != "String":
            raise ValueError("Fältet {} måste vara ett textfält.".format(chosen[key]))

    tally = {k: [0, 0] for k in chosen}
    too_short = {}
    updated = 0
    renamed = {}                   # gammalt namn -> (nytt namn, antal rader)
    too_long = set()
    max_len = fields[name_field].length
    # Lager med bilagor/relationsklasser kräver en edit session för att kunna skrivas.
    session = arcpy.da.Editor(workspace) if workspace else contextlib.nullcontext()
    with session, arcpy.da.UpdateCursor(target, [name_field] + list(chosen.values())) as cur:
        for row in cur:
            res = results.get((row[0] or "").strip())
            if not res or not res["ok"]:
                continue
            out = [row[0]]
            new = res["name"]
            if fix_names and new and new != row[0] and not res["above_species"]:
                if len(new) > max_len:
                    too_long.add(new)
                else:
                    old = row[0].strip()
                    renamed[old] = (new, renamed.get(old, (new, 0))[1] + 1)
                    out[0] = new
            for key, field_name in chosen.items():
                if key in TEXT_FIELDS:
                    if key == "cat":
                        value = res["redlist"] or ""
                    elif key == "para":
                        value = _paragraph(table, res["taxonId"], res["ids"])
                    else:
                        value = _annexes(birds if key == "bird" else habitats, res["ids"])
                    tally[key][0 if value else 1] += 1
                    f = fields[field_name]
                    if len(value) > f.length:
                        too_short[field_name] = max(len(value), too_short.get(field_name, 0))
                        value = None if f.isNullable else ""
                    out.append(value or (None if f.isNullable else ""))
                    continue
                if key == "red":
                    flag = res["redlist"] in cats
                elif key == "prot":
                    flag = bool(_paragraph(table, res["taxonId"], res["ids"]))
                else:
                    flag = bool(res["ids"] & invasive)
                tally[key][0 if flag else 1] += 1
                out.append(values[key][0 if flag else 1])
            cur.updateRow(out)
            updated += 1
    if as_file:
        messages.addMessage("    Skriver " + out_table)
        try:
            _write_file(target, out_table)
        except PermissionError:
            raise ValueError("Kan inte skriva {}. Stäng filen om den är öppen i Excel."
                             .format(out_table))
        finally:
            try:
                arcpy.management.Delete(target)
            except arcpy.ExecuteError:
                pass

    # Sammanfattning och varningar
    approx = {n: r for n, r in results.items() if r["ok"] and r["how"] == "närmaste"}
    missed = {n: r for n, r in results.items() if not r["ok"]}
    above = {n: r for n, r in results.items() if r["ok"] and r["above_species"]}
    messages.addMessage("Klart: {} av {} rader uppdaterade".format(updated, n_rows))
    for key, (ja, nej) in tally.items():
        messages.addMessage(("    {} ({}): {} med uppgift, {} utan" if key in TEXT_FIELDS
                             else "    {} ({}): {} Ja, {} Nej").format(
                                 LABELS[key], chosen[key], ja, nej))
    if table:
        messages.addMessage("Paragrafer enligt artskyddsförordningen ändrad t.o.m. SFS {}. "
                            "Länsstyrelsernas egna fridlysningar ingår "
                            "inte.".format(table["sfs"]))
    for name, need in too_short.items():
        messages.addWarningMessage("Fältet {} är för kort; {} tecken behövs. De för långa "
                                   "värdena lämnades tomma.".format(name, need))
    if approx:
        messages.addMessage("{} namn matchades till närmaste träff i Dyntaxa. Kontrollera:"
                            .format(len(approx)))
        for n in sorted(approx)[:MAX_LISTED]:
            messages.addMessage("    '{}' -> {} ({:.0f} %), {}".format(
                n, approx[n]["label"], approx[n]["sim"] * 100, _rader(counts[n])))
        if len(approx) > MAX_LISTED:
            messages.addMessage("    ... och {} till".format(len(approx) - MAX_LISTED))
    if fix_names:
        messages.addMessage("Artnamn omskrivna enligt Dyntaxa: {} namn, {}".format(
            len(renamed), _rader(sum(c for _, c in renamed.values()))))
        for n in sorted(renamed):
            new, c = renamed[n]
            messages.addMessage("    '{}' -> '{}', {}".format(n, new, _rader(c)))
        if too_long:
            messages.addWarningMessage(
                "{} namn ryms inte i {} ({} tecken) och skrevs inte om: {}".format(
                    len(too_long), name_field, max_len, ", ".join(sorted(too_long))))
    if above:
        messages.addWarningMessage(
            "{} namn är bestämda högre än art ({}). Ja/Nej gäller då taxonet på den nivån, "
            "inte dess arter.".format(len(above), ", ".join(sorted(above)[:5]) +
                                      (" ..." if len(above) > 5 else "")))
    if missed:
        rows = sum(counts[n] for n in missed)
        messages.addWarningMessage(
            "{} namn ({}) kunde inte matchas i Dyntaxa. Deras fält lämnades oförändrade:"
            .format(len(missed), _rader(rows)))
        for n in sorted(missed)[:MAX_LISTED]:
            messages.addWarningMessage("    '{}' ({}): {}".format(
                n, _rader(counts[n]), missed[n]["reason"]))
        if len(missed) > MAX_LISTED:
            messages.addWarningMessage("    ... och {} till".format(len(missed) - MAX_LISTED))
    if n_blank:
        messages.addWarningMessage("{} saknar artnamn och lämnades oförändrad{}."
                                   .format(_rader(n_blank), "" if n_blank == 1 else "e"))
    if log_table:
        entries = [("Varning", n, counts[n], "Kunde inte matchas: " + missed[n]["reason"])
                   for n in sorted(missed)]
        entries += [("Kontrollera", n, counts[n], "Närmaste träff: {} ({:.0f} %)".format(
            approx[n]["label"], approx[n]["sim"] * 100)) for n in sorted(approx)]
        entries += [("Varning", n, counts[n], "Bestämd högre än art; Ja/Nej gäller den nivån")
                    for n in sorted(above)]
        entries += [("Varning", n, None, "Ryms inte i {} och skrevs inte om".format(name_field))
                    for n in sorted(too_long)]
        entries += [("Varning", "", None, "Fältet {} är för kort; {} tecken behövs".format(f, need))
                    for f, need in too_short.items()]
        if n_blank:
            entries.append(("Varning", "", n_blank, "Rader utan artnamn lämnades oförändrade"))
        _write_log(entries, log_table)
        messages.addMessage("Varningar och fel: {} rader i {}".format(len(entries), log_table))
    return {"rows": n_rows, "updated": updated, "blank": n_blank, "unique": len(names),
            "exact": sum(1 for r in results.values() if r["ok"] and r["how"] == "exakt"),
            "approx": {n: r["label"] for n, r in approx.items()},
            "missed": {n: r["reason"] for n, r in missed.items()}, "tally": tally,
            "renamed": {n: new for n, (new, _) in renamed.items()}}


# =============================================================================
# Toolbox
# =============================================================================

def _write_tool_metadata(tool_cls, toolbox_alias):
    """
    Skriv verktygets metadatafil med parameterförklaringar från TOOLTIPS.

    Pro läser verktygstipsen i dialogen från <verktygslåda>.<verktyg>.pyt.xml (elementet
    dialogReference per parameter). Det finns inget attribut på arcpy.Parameter för detta.
    Filen skrivs bara om innehållet har ändrats.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    toolbox = os.path.splitext(os.path.basename(__file__))[0]
    path = os.path.join(here, "{}.{}.pyt.xml".format(toolbox, tool_cls.__name__))

    def html(text):
        body = escape(text).replace("\n", "</SPAN></P><P><SPAN>")
        return escape('<DIV STYLE="text-align:Left;"><P><SPAN>{}</SPAN></P></DIV>'.format(body))

    tool = tool_cls()
    params = []
    for p in tool.getParameterInfo():
        tip = TOOLTIPS.get(p.name)
        if not tip:
            continue
        params.append(
            '<param name="{n}" displayname="{d}" type="{t}" direction="{r}">'
            "<dialogReference>{h}</dialogReference>"
            "<pythonReference>{h}</pythonReference></param>".format(
                n=p.name, d=escape(p.displayName, {'"': "&quot;"}),
                t=p.parameterType, r=p.direction, h=html(tip)))
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<metadata xml:lang="sv"><Esri><ArcGISFormat>1.0</ArcGISFormat></Esri>'
        '<tool name="{name}" displayname="{label}" toolboxalias="{alias}" xmlns="">'
        "<parameters>{params}</parameters><summary>{summary}</summary></tool>"
        "<dataIdInfo><idCitation><resTitle>{label}</resTitle></idCitation>"
        "<idAbs>{summary}</idAbs></dataIdInfo></metadata>\n"
    ).format(name=tool_cls.__name__, label=escape(tool.label), alias=toolbox_alias,
             params="".join(params), summary=html(TOOL_SUMMARY))
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.read() == xml:
                return
    except OSError:
        pass
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(xml)
    except OSError:
        pass  # skrivskyddad plats: verktyget fungerar ändå, bara utan verktygstips


def _needs_sos(p):
    return any(p[n].value for n in ("inv_field", "bird_field", "hab_field"))


class Toolbox:
    def __init__(self):
        self.label = "Flagga arter från Dyntaxa"
        self.alias = "flagga_arter_dyntaxa"
        self.tools = [FlaggaArter]
        _write_tool_metadata(FlaggaArter, self.alias)


class FlaggaArter:
    def __init__(self):
        self.label = "Flagga arter (rödlistad, skyddad, invasiv)"
        self.description = TOOL_SUMMARY
        self.canRunInBackground = False

    def getParameterInfo(self):
        def param(name, display, datatype, ptype="Optional", category=None,
                  direction="Input"):
            return arcpy.Parameter(displayName=display, name=name, datatype=datatype,
                                   parameterType=ptype, direction=direction,
                                   category=category)

        p_in = param("in_table", "Indatatabell", "GPTableView", "Required")
        p_name = param("name_field", "Artnamnsfält", "Field", "Required")
        p_name.filter.list = ["Text"]
        p_name.parameterDependencies = [p_in.name]
        flag = []
        for name, display in zip(FLAG_PARAMS, (
                "Fält för rödlistad", "Fält för skyddad", "Fält för invasiv",
                "Fält för rödlistekategori", "Fält för fridlyst enligt",
                "Fält för fågeldirektivet", "Fält för habitatdirektivet")):
            # Sammansatt typ: listan visar tabellens fält men ett nytt namn går att skriva.
            p = param(name, display, ["Field", "GPString"])
            p.parameterDependencies = [p_in.name]
            flag.append(p)
        p_fix = param("fix_names", "Skriv om artnamn enligt Dyntaxa", "GPBoolean")
        p_fix.value = False
        p_dwca = param("dwca_file", "Dyntaxa-databas (dwca.zip)", "DEFile")
        p_dwca.filter.list = ["zip"]
        if os.path.exists(BUNDLED_DWCA):
            p_dwca.value = BUNDLED_DWCA
        p_info = param("db_info", "Databasens datum", "GPString")
        p_info.enabled = False
        p_info.value = _db_info(p_dwca.valueAsText)
        p_log = param("log_table", "Utdatatabell för varningar och fel", ["DETable", "DEFile"],
                      direction="Output")
        p_out = param("out_table", "Utdatatabell", ["DETable", "DEFile"], direction="Output")
        p_updated = param("updated_table", "Uppdaterad tabell", "GPTableView", "Derived",
                          direction="Output")
        p_updated.parameterDependencies = [p_in.name]

        cat = "Alternativ"
        p_red = param("red_cats", "Rödlistekategorier som räknas som rödlistad",
                      "GPString", category=cat)
        p_red.multiValue = True
        p_red.filter.type = "ValueList"
        p_red.filter.list = list(RED_CATEGORIES)
        p_red.values = DEFAULT_RED
        p_inv = param("inv_lists", "Artlistor som räknas som invasiv", "GPString",
                      category=cat)
        p_inv.multiValue = True
        p_inv.filter.type = "ValueList"
        p_inv.filter.list = list(INVASIVE_LISTS)
        p_inv.values = DEFAULT_INVASIVE
        p_sim = param("min_similarity", "Minsta likhet för närmaste träff (%)", "GPLong",
                      category=cat)
        p_sim.filter.type = "Range"
        p_sim.filter.list = [50, 100]
        p_sim.value = DEFAULT_MIN_SIMILARITY

        cat = "Inloggning"
        p_dyn = param("dyntaxa_key", "Dyntaxa-nyckel", "GPStringHidden", category=cat)
        p_sos = param("sos_key", "SOS-nyckel", "GPStringHidden", category=cat)
        p_save = param("save_keys", "Spara nycklarna på den här datorn", "GPBoolean",
                       category=cat)
        p_save.value = False
        return [p_in, p_name, *flag, p_out, p_fix, p_dwca, p_info, p_log, p_updated, p_red, p_inv, p_sim,
                p_dyn, p_sos, p_save]

    def isLicensed(self):
        return True

    @staticmethod
    def _p(parameters):
        return {p.name: p for p in parameters}

    def updateParameters(self, parameters):
        p = self._p(parameters)
        p["red_cats"].enabled = bool(p["red_field"].value)
        p["inv_lists"].enabled = bool(p["inv_field"].value)
        p["db_info"].value = _db_info(p["dwca_file"].valueAsText)

    def updateMessages(self, parameters):
        p = self._p(parameters)
        chosen = [n for n in FLAG_PARAMS if p[n].value]
        if p["in_table"].value and not chosen:
            p["red_field"].setErrorMessage("Välj minst ett fält att fylla i.")
        out = p["out_table"].valueAsText
        if out:
            ext = os.path.splitext(out)[1].lower()
            if ext not in ("", ".dbf", ".xlsx", ".csv"):
                p["out_table"].setErrorMessage(
                    "Utdata måste vara en geodatabastabell, .dbf, .xlsx eller .csv.")
        elif p["in_table"].value:
            try:
                if _read_only(p["in_table"].value):
                    p["out_table"].setErrorMessage(
                        "Excel och CSV går inte att ändra på plats. Ange en utdatatabell.")
            except (OSError, RuntimeError, AttributeError):
                pass
        log = p["log_table"].valueAsText
        if log:
            if os.path.splitext(log)[1].lower() not in ("", ".dbf", ".xlsx", ".csv"):
                p["log_table"].setErrorMessage(
                    "Utdata måste vara en geodatabastabell, .dbf, .xlsx eller .csv.")
            elif out and os.path.normcase(log) == os.path.normcase(out):
                p["log_table"].setErrorMessage("Välj en annan tabell än Utdatatabell.")
        names = [p[n].valueAsText.lower() for n in ("name_field", *chosen) if p[n].value]
        if len(set(names)) != len(names):
            for n in chosen:
                p[n].setErrorMessage("Fälten måste vara olika, och olika artnamnsfältet.")
        if p["red_field"].value and not p["red_cats"].values:
            p["red_cats"].setErrorMessage("Välj minst en rödlistekategori.")
        if p["inv_field"].value and not p["inv_lists"].values:
            p["inv_lists"].setErrorMessage("Välj minst en artlista.")
        dyn, sos = _keys(p["dyntaxa_key"], p["sos_key"])
        if not dyn and not p["dwca_file"].value:
            p["dyntaxa_key"].setErrorMessage(_missing_key_text("Dyntaxa-nyckel", ENV_DYNTAXA))
        if _needs_sos(p) and not sos:
            p["sos_key"].setErrorMessage(_missing_key_text("SOS-nyckel", ENV_SOS) +
                                         " Den krävs för invasiv och "
                                         "direktivbilagorna.")

    def execute(self, parameters, messages):
        p = self._p(parameters)
        error = None
        try:
            dyn, sos = _keys(p["dyntaxa_key"], p["sos_key"])
            if p["save_keys"].value:
                _remember_keys(p["dyntaxa_key"], p["sos_key"], _needs_sos(p), messages)
            _run(p["in_table"].value, p["name_field"].valueAsText,
                 p["red_field"].valueAsText, p["prot_field"].valueAsText,
                 p["inv_field"].valueAsText,
                 red_cats=list(p["red_cats"].values or []),
                 inv_lists=list(p["inv_lists"].values or []),
                 min_similarity=p["min_similarity"].value or DEFAULT_MIN_SIMILARITY,
                 dyntaxa_key=dyn, sos_key=sos, messages=messages,
                 fix_names=bool(p["fix_names"].value),
                 cat_field=p["cat_field"].valueAsText, para_field=p["para_field"].valueAsText,
                 bird_field=p["bird_field"].valueAsText, hab_field=p["hab_field"].valueAsText,
                 out_table=p["out_table"].valueAsText,
                 dwca_file=p["dwca_file"].valueAsText,
                 log_table=p["log_table"].valueAsText)
            if not p["out_table"].valueAsText:
                p["updated_table"].value = p["in_table"].value
        except (ValueError, arcpy.ExecuteError) as exc:
            error = str(exc)
            if p["log_table"].valueAsText:
                try:
                    _write_log([("Fel", "", None, error)], p["log_table"].valueAsText)
                except (ValueError, OSError, arcpy.ExecuteError) as log_exc:
                    messages.addWarningMessage("Loggtabellen kunde inte skrivas: {}".format(log_exc))
        finally:
            arcpy.ResetProgressor()
        if error:
            messages.addErrorMessage(error)
            raise arcpy.ExecuteError
