# Flagga arter från Dyntaxa

ArcGIS Pro-verktyg som slår upp artnamnen i ett fält i Dyntaxa och fyller i valfria fält: rödlistad, skyddad (fridlyst) och invasiv (Ja/Nej) samt rödlistekategori, paragraf i artskyddsförordningen och bilaga i fågel- och habitatdirektivet. Fungerar på lager, tabeller, Excel och CSV. Namn som inte stavas exakt matchas mot närmaste träff. Namn som inte kan matchas varnas om och lämnas oförändrade. Valfritt kan artnamnen också skrivas om till Dyntaxas rekommenderade namn.

## Krav

- ArcGIS Pro 3.x (utvecklat och testat på 3.6). Inga paket utöver dem som följer med Pro.
- Ingen nyckel behövs för rödlistad, skyddad, rödlistekategori och paragraf med den medföljande databasen. För övrigt prenumerationsnyckel från [api-portal.artdatabanken.se](https://api-portal.artdatabanken.se/):
  - Dyntaxa Taxon Service, bara när databasfältet töms och namnen slås upp på nätet.
  - Species Observation System (SOS) krävs för invasiv och direktivbilagorna. SOS-nyckeln fungerar också mot Dyntaxa, så en nyckel med båda prenumerationerna räcker.
- Internetåtkomst till `api.artdatabanken.se`.

## Dyntaxa-databasen

`dwca.zip` är Dyntaxas nedladdning (SLU Artdatabanken, CC0) och förvald i verktyget. **Uppdaterad 2026-12-14.** Dialogen och loggen visar datumet för den valda filen. En nyare hämtas på [artfakta.se/metadata/dyntaxa](https://artfakta.se/metadata/dyntaxa); ersätt `dwca.zip` bredvid verktygslådan. Töm fältet för att slå upp på nätet i stället. Skillnad: filen ger `LC` som rödlistekategori, nätuppslaget lämnar fältet tomt för arter som inte är rödlistade.

## Lägga till i ArcGIS Pro

1. Öppna Catalog-fönstret, högerklicka på Toolboxes och välj Add Toolbox.
2. Välj `FlaggaArterDyntaxa.pyt`.
3. Öppna verktyget Flagga arter (rödlistad, skyddad, invasiv).

## Parametrar

| Parameter | Beskrivning |
|---|---|
| Indatatabell | Lager, tabell, Excel-blad eller CSV. Utan utdatatabell ändras fälten på plats, som i Beräkna fält. Urval och definitionsfråga gäller: bara de raderna läses, ändras och kopieras. |
| Artnamnsfält | Textfält med svenska eller vetenskapliga namn eller synonymer, med eller utan auktor. |
| Fält för rödlistad, skyddad, invasiv | Valfria. Textfält får Ja/Nej, heltalsfält 1/0. Har fältet en kodad domän används dess ja/nej-värden. Minst ett fält måste väljas. Ett nytt namn skapar fältet. |
| Fält för rödlistekategori | Valfritt textfält. Kategorin i Dyntaxa, till exempel VU eller LC. |
| Fält för fridlyst enligt | Valfritt textfält. Paragraf, till exempel 4 §, 4 a §, 6 §, 8 § eller 9 § (vissa län). |
| Fält för fågeldirektivet, habitatdirektivet | Valfria textfält. Bilaga 1, 2 respektive 2, 4, 5. |
| Utdatatabell | Valfri. Geodatabastabell, .dbf, .xlsx eller .csv (semikolon, decimalkomma). Alla rader och fält kopieras utan geometri; indata ändras inte. Krävs för Excel och CSV. |
| Skriv om artnamn enligt Dyntaxa | Av som standard. Ersätter artnamnet med Dyntaxas rekommenderade namn med stor första bokstav: svenskt namn blir svenskt, vetenskapligt namn och synonym blir gällande vetenskapligt. Rättar stavning vid närmaste träff. Taxa över artnivå, omatchade namn och namn som inte ryms i fältet lämnas oförändrade. Alla ändringar listas i loggen. |
| Rödlistekategorier | Standard RE, CR, EN, VU, NT. DD kan läggas till. |
| Artlistor för invasiv | Standard EU-förordning 1143/2014 och Nationell förteckning över invasiva främmande arter. Alla främmande arter i Sverige kan väljas. |
| Minsta likhet (%) | Standard 85. Gräns för närmaste träff. 100 kräver exakt namn. |
| Utdatatabell för varningar och fel | Valfri. En rad per namn som inte matchats, matchats till närmaste träff eller är bestämt högre än art, samt fel som stoppat körningen. Kolumner: Typ, Namn, Antal rader, Meddelande. |
| Dyntaxa-databas | Förvald: medföljande `dwca.zip`. Tomt fält ger uppslag på nätet. |
| Databasens datum | Visar när den valda filen skapades och var en nyare finns. |
| Dyntaxa-nyckel, SOS-nyckel | Lämnas tomma om nyckeln är sparad eller finns i miljövariabeln `DYNTAXA_KEY` respektive `ARTDATABANKEN_API_KEY`. |
| Spara nycklarna | Sparar i Windows Autentiseringshanteraren, samma post som verktyget Rapportera till Artportalen. |

## Så sätts fälten

- Rödlistad: taxonets egen kategori i Dyntaxa ingår i de valda kategorierna.
- Skyddad: Ja om taxonet har en paragraf enligt Fridlyst enligt nedan, även bara i vissa län. Arter som förordningen endast förbjuder vissa fångstmetoder för (5 §, till exempel lax och mård) får Nej.
- Invasiv: taxonet finns i någon av de valda artlistorna.
- Fridlyst enligt: alla vilda fåglar får 4 §. Övriga slås upp i `paragrafer.json`, byggd ur artskyddsförordningen (2007:845) hos riksdagen: bilaga 1 märkta N eller n ger 4 a § (djur) eller 7 § (växter), bilaga 2 ger 5 a, 6, 8 eller 9 §, och orkidéer och lummerväxter får gruppens paragraf. Loggen visar vilken lydelse tabellen bygger på. Kör `propy bygg_paragraftabell.py` när förordningen ändrats.
- Fågeldirektivet: SOS artlistor 15 och 16. Habitatdirektivet: 9, 10, 11 och 12.
- Skyddad och invasiv ärvs nedåt: en underart av en fridlyst art räknas som skyddad. Rödlistad ärvs inte, eftersom kategorin är satt per taxon.

## Att tänka på

- Nej betyder att taxonet hittades och inte ingår. Rader vars namn inte kan matchas, och rader utan namn, lämnas oförändrade och varnas om, så ett gammalt värde i fältet blir kvar.
- Närmaste träff: verktyget söker på delar av namnet och rankar med difflib. Träffen måste nå minsta likhet och får inte ligga lika nära ett annat taxon (en art och dess underart räknas som samma träff, arten väljs). Varje närmaste träff skrivs i loggen så att den kan kontrolleras. Namnen i fältet ändras bara om Skriv om artnamn enligt Dyntaxa är ikryssad.
- Namn som slutar på sp. matchas mot släktet, och namn bestämda högre än art ger en varning, eftersom Ja/Nej då gäller släktet och inte dess arter.
- Spara eller stoppa pågående redigering innan verktyget körs. Verktyget skriver direkt i datat.
- I en geodatabas skriver verktyget inom en egen edit session, så lager med bilagor eller relationsklasser (som annars ger "Objects in this class cannot be updated outside an edit session") fungerar.
- Uppslagningen tar ungefär 1 sekund per unikt namn (3 till 4 sekunder för närmaste träff), fördelat på fyra anrop samtidigt. Samma namn slås bara upp en gång.
- Rödlistekategori och artlistor hämtas vid varje körning, så resultatet följer Artdatabankens aktuella listor.
