# CLALE

Autonomous Economic Opportunity Intelligence & Activation.

Vývoj probíhá ve větvích přes pull requesty. Tento úvodní commit obsahuje jen README, aby šlo otevírat PR.

## T-001 v2: Research-Hacker Engine 1.0, offline jádro

```bash
pip install -r requirements.txt
python -m pytest -q
python -m clale_core.synthetic data/SYNTHETIC/world.json      # znovu vytvoří syntetický svět
python -m clale_core.cycle --db clale.db --input data/SYNTHETIC/   # 8 radarů do radary/, audit do radary/audit/
```

- `research_hacker_cycle()` pro pilot EED, PPWR a CBAM: RHE-02 entity resolution (EMS, konfliktní ID blokuje),
  RHE-03 profil (EPI, ECI, EDI, UCI, DAI, OPC), RHE-04 RIS + RS0–RS5, RHE-05 FDI s P(potřeba) a P(nákup),
  RHE-06 PFS, RHE-07 SCS + C0/C1/C2, RHE-08 EGI (jen C2), RHE-09 SNS, RHE-10 OPS + brána MOST (právní STOP).
- SHGA oddělí lokální deficit C2 od dostupné ověřené kapacity v okolních regionech; `supply_hole_radar.csv`
  označí přerozdělitelnou kapacitu i případy, kde je nutné vytvořit novou kapacitu.
- SQLite, 26 tabulek s historií a proveniencí (source_id, retrieved_at, raw_record_hash povinné).
- 8 radarů jako CSV + audit sjednocení subjektů.
- Data v `data/SYNTHETIC/` jsou smyšlená: 30 odběratelů + 3 testovací záznamy (B031 a B032 jsou dvojníci
  B001 a B002 a sloučí se; B033 má stejné údaje jako B003, ale jiné IČO, a sloučit se nesmí), takže po
  sjednocení vznikne 31 odběratelů. Dále 12 dodavatelů a 3 předpisy (EED, PPWR, CBAM).
- Příležitost s právním STOP se do mapy příležitostí nedostane, je jen v `audit/stopped_opportunities.csv`.

## T-001 v3: RHE 1.1 nad PostgreSQL (Etapa 1 + prioritizace)

```bash
pip install -r requirements.txt            # numpy, pytest, psycopg[binary]
# lokální PostgreSQL 16 přes unixový socket; DSN lze změnit proměnnou CLALE_DSN nebo --dsn
python -m clale_core.ciod --input data/SYNTHETIC/ --out reports/
python -m pytest -q
```

- `migrations/001_init.sql`: 17 tabulek z oddílů II–V RHE 1.1. PostGIS a pgvector v prostředí nejsou, proto chybí
  sloupec `entity_locations.coordinates` (náhradní typ se nevymýšlí). Přidané sloupce: `demand_predictions.riec_status`,
  `supplier_capacity_assertions.capacity_class`, `opportunities.activation_priority` a `priority_band`.
- Databáze sama hlídá: `source_records` jen přibývá (UPDATE, DELETE i TRUNCATE odmítne), predikce nikdy nemá stav
  VERIFIED, CONFIRMED expozice jen s ověřeným důkazem působnosti téže firmy a téhož předpisu, C2 jen s potvrzením
  dodavatele, AP ≤ EOS, pásmo odpovídá AP a BLOCKED nikdy není v P1–P5.
- EOS = 0,20 FDI + 0,15 EPI + 0,15 RIS + 0,15 EGI + 0,15 SNS + 0,10 PFS + 0,10 SCS; AP = EOS × OPC / 100; pásma P1–P5.
  Právní STOP nebo zásadní datový konflikt = BLOCKED bez ohledu na AP.
- Výstup: `reports/opportunities/RHE-CZ-*.md|json` (Economic Opportunity Report z oddílu XII se stopou ke
  konkrétním source_records), `company_opportunity_radar.csv` seřazený podle AP, `entity_resolution_audit.csv`.
- Řádky mají UUID v5 z přirozeného klíče, takže stejný vstup dá stejnou databázi i reporty a opakovaný běh nic nezdvojí.

## T-001 v4: RHE 1.2 ENOE (optimalizace ekonomických sítí, offline)

```bash
python -m clale_core.enoe_synthetic data/SYNTHETIC/            # syntetické scénáře (SYNTHETIC)
python -m clale_core.enoe --scenario data/SYNTHETIC/enoe_msoexample.json   # MSO příklad A–D
python -m clale_core.enoe --scenario data/SYNTHETIC/enoe_network.json --store   # síť 30×12 do PostgreSQL
python -m clale_core.enoe --ado data/SYNTHETIC/enoe_ado_example.json       # ADO příklad A–E
```

- MILP (OR-Tools, SCIP): x_ijkt, y_ij, z_jp, min Z = nákup + doprava + aktivace + riziko + kapacita + regulace − synergie,
  omezení A–F. Právní zákaz L_ij = 0 je tvrdá mez y_ij, ne penalizace.
- Predikovaná poptávka jde do omezení A jen se `--include CONFIRMED,PREDICTED` a výsledek je pak SCENARIO.
- MOST: SEI z EE, RE, FE, OE, IE; RE < RE_min (60) ⇒ BLOCK. NNV (nediskontované „NPV“), Φ(G) bez dvojího započtení.
- DAgI = Demand Aggregation Index (DAI zůstává Data Availability Index).
- Migrace 002: tabulky sítě s auditní historií a triggery pro invarianty 10 a 11; zároveň opravuje D8.

## ARES VREO: čtení a normalizace

Workflow `.github/workflows/ares-ingest.yml` stahuje ARES archiv, kontroluje jej, objevuje XML strukturu
a vytváří komprimovaný `records.jsonl.gz`. Reader streamuje `.jsonl` i `.jsonl.gz`; výchozí vstup je
`data/ares/records.jsonl.gz`. Záznamy se ukládají do historizovaných SQLite tabulek `entities`,
`entity_identifiers` a `entity_locations`; původní SHA-256 je v provenienci. Opakované načtení beze změny
nevytváří další verzi. Kontrolní součet IČO se zachovává jako `REJECTED`, pokud nesouhlasí; záznam se
nevyřadí a neplatné IČO se nepoužije ke sloučení subjektů. Lze zapsat také do RHE PostgreSQL tabulek
`source_records`, `entities`, `entity_identifiers`, `entity_locations` a `evidence_records`; workflow samo
vydává archivní artifact, databázový zápis se spouští s explicitním DSN. Záznam bez názvu, ale s IČO,
zůstává pod viditelným „name unavailable“ placeholderem; bez názvu i IČO ingest skončí chybou.

```bash
python -m clale_core.ares                       # výchozí data/ares/records.jsonl.gz → clale.db
python -m clale_core.ares --input records.jsonl.gz --db ares.db --limit 1000
python -m clale_core.ares --backend postgres --dsn "host=/tmp/pg port=5433 user=postgres dbname=clale"
```

K omezení nákladů se parsování a normalizace provádí deterministicky lokálně bez LLM/API volání;
u milionových veřejných záznamů je to levnější než posílat obsah modelu nebo generovat AI shrnutí.
Varianty byly: zpracovat každý XML záznam modelem (nejdražší), dávkovat záznamy a zkrátit prompt (levnější,
ale stále tokenově úměrné datům), nebo použít lokální parser a deterministické skórování (zvoleno: nulové
LLM tokeny, reprodukovatelné výsledky).

## CLALE 3.0 intelligence core

`clale_core.clale3` přidává kompatibilní predikční a aktivační vrstvu; stávající RHE 1.x skóre a výstupy
se nemění. OPS 3.0 používá zadané váhy `0,20 EPI + 0,20 RSP + 0,25 FDI + 0,10 GPI + 0,10 DAI + 0,15 UCI`.
GPI je pro MVP průměr sedmi dimenzí: infrastruktura, energie, doprava, blízkost dodavatelů, pracovní síla,
investiční programy a přeshraniční vazby. VAI roste po sedmi doložených, navazujících fázích od kontaktu
po ověřený výsledek; každá fáze má v MVP stejnou váhu. ESM je počet nových ověřených příležitostí dělený
počtem výchozích projektů.

EAC lze připsat pouze po VERIFIED aktivaci a ekonomickém výsledku, s explicitním lidským schválením,
doloženým přispěvatelem a podílem. SQLite trigger hlídá unikátní příspěvek přispěvatele, součet podílů
nejvýše 100 %. Částka EAC se automaticky neodvozuje z ekonomické hodnoty, protože nebyla určena převodní
pravidla; musí ji výslovně schválit oprávněná osoba. RISE počítá Brier skóre a přesnost nad ověřenými
výsledky; běh model sám neupraví. Nová verze parametrů vyžaduje samostatné schválení a historii.
Nezadaná pravidla rozdělení kreditů zůstávají výslovným vstupem schvalovatele, systém je nehádá.
PostgreSQL migrace `003_clale3.sql` doplňuje trvalé tabulky pro GPI/ESM, MOST, VAI, ověřené výsledky,
EAC, outcomes a RISE; vynucuje historii, důkazy i součet podílů kreditů. SQLite a PostgreSQL si zatím
ponechávají oddělené migrace a databázové adaptéry.
`clale3.dashboard_snapshot(con)` poskytuje souhrnné počty, ověřenou hodnotu/kredity a poslední RISE
výsledek jako data pro dashboard; webové dashboard UI zatím není. Automatický aktuální konektor je nyní
ARES VREO; TED, GLEIF, Eurostat a ostatní EU zdroje zůstávají další integrační prací.

## T-001 v5: RHE 1.3 AENF (návrh nových ekonomických struktur, offline)

```bash
python -m clale_core.aenf_synthetic data/SYNTHETIC/pilot_50.json     # pilot z oddílu XIV (SYNTHETIC)
python -m clale_core.aenf --pilot data/SYNTHETIC/pilot_50.json [--store]
```

- Mezery (ECONOMIC_GAP_OBJECT), komplementarita ECoI (= ECI z RHE 1.3, přejmenováno kvůli ECI z RHE 1.1).
- Varianty A–E (A centrální integrátor, B decentralizovaná síť, C regionální klastr, D sdílená infrastruktura,
  E finančně koordinovaný ekosystém – pořadí podle oddílu III a zadání), Ω(S) > 0 s tvrdými omezeními (Legal, Capacity ≥ Demand, Financial, ParticipantViability ≥ 50,
  nezbytný účastník přínos ≥ náklad + vnější možnost, EvidenceQuality ≥ 60, NodeCapacity: žádný uzel nad svou
  kapacitou v celých projektech, AllMembersConnected: člen bez vztahu do struktury nepatří), Pareto množina přes 6 cílů.
  Každé přidělení projektu (dodavatel, specialista, ověřovatel → podnik) je vztah, který kontroluje Legal;
  zakázaná dvojice se nepřidělí. Regionalita = podíl přidělených projektových vztahů uvnitř regionu.
  V pilotu je Pareto A, B, C.
- EPE profily účasti, NVD (Shapley přesně do 12 hráčů, jinak Monte Carlo se semínkem) i marginální příspěvek v(N) − v(N∖{i});
  obě metody se ukládají zvlášť (method SHAPLEY / MARGINAL) a nesčítají se. Kredity a odměny v DB zatím neexistují (až RHE 1.4),
  5 oddělených kategorií hodnoty. NFP jen jako evidence mandátu: bez hodnoty, nevýhradní, odměna jen smlouvou.
- MOST 2.0: regulatorní brána mimo průměr, NFS = průměr EE, OE, NE, CE, IE, SE; pásma 90/75/60/40.
- Potvrzené mezery (DETECTED) se počítají bez PREDICTED a REJECTED údajů; predikovaná poptávka jde jen do
  scénářové mezery (PREDICTED). Predikovaný účastník vede jen ke scénáři (nikdy READY). Nikdo se neoslovuje: účastníci zůstávají CANDIDATE.

## T-001 v6: RHE 1.4 ENAP (Economic Network Activation Protocol, offline)

```bash
python -m clale_core.enap_synthetic data/SYNTHETIC/pilot_30.json      # syntetický pilot, 30 účastníků
python -m clale_core.enap --pilot data/SYNTHETIC/pilot_30.json         # simulace + auditní stopa, nic neukládá
python -m clale_core.enap --pilot data/SYNTHETIC/pilot_30.json --store # totéž přes PostgreSQL (migrace 007)
```

- Stavový automat DISCOVERED → … → APPROVED → ACTIVE → VERIFYING → SETTLED → CLOSED se zvláštními stavy
  REJECTED, WITHDRAWN, SUSPENDED, EXPIRED a DISPUTED. Přechody hlídá databáze; historie vzniká jen triggerem.
- OVI, PRI, ESN, AAG (9 kontrol, stav musí odpovídat kontrolám), EAV, CV/DCI, EAI, koncepty EAE a ETF.
- Kód nic neodesílá. Záznam SENT_BY_HUMAN zapisuje jen člověk, který zprávu odeslal (sent_by = aktér),
  a odkaz `synthetic:` je dovolený jen u syntetického případu.
- Kredity EAC-P / EAC-V / EAC-S vznikají jen z ověřeného výsledku a ověřeného příspěvku; součet nepřekročí EAV.
  EAC-P je vždy označen jako předběžný.
- Souběh: zámek přes tabulku `enap_guard` platí v READ COMMITTED, REPEATABLE READ i SERIALIZABLE.
- `007_enap.sql` nahrazuje modul z `004_activation_protocol.sql`; tabulky z 004 zůstávají v databázi, ale kód je
  nepoužívá. Kolidující názvy jsou v 007 přejmenované na `enap_participants`, `enap_participant_history`,
  `enap_approvals` a `enap_credits`.

## MOST VALUE 2.0

`clale_core.most_value` odděluje EAV, Contribution Score/Share, důkazní důvěryhodnost, DCI, NPV, K_AB, Φ
a latentní LVI. EAC zůstává interní a je vydávatelný jen po ověřeném výsledku a lidském schválení.
Migrace `005_most_value.sql` přidává historii původu hodnoty, proti-faktických modelů, důkazy, atributy,
kontroly MOST/DCI, ERC, K_AB, Φ snapshoty a předběžné LVDE posouzení. Předběžná hodnota nikdy nevzniká
automaticky jako EAC; peněžní platby, převody a smluvní nároky zůstávají mimo MVP.

## RHE 1.5 EVO

`clale_core.evo` poskytuje deterministické primitivy LVI, UCI, ECI, EAP, EOP, MGI a portfolio kategorizace.
Neprovádí automatické oslovení, smlouvy ani financování a regulatorní nepřípustnost blokuje EAP/EOP.
Migrace `006_evo.sql` ukládá latentní signály, poptávku, nabídku, komplementaritu, kandidátní síťové varianty,
predikce aktivace, priority, hodnotové snapshoty, rozhodnutí EVO, orchestrační události a RISE 6.0 záznamy.

## IZO Source Format

`clale_core.source_format.IzoCodeProcessor` poskytuje lokální kontrolu konzistence generovaného kódu:
extrakci typu, architektury, bezpečnosti a stylu, Jaccardovo κ, klasifikaci E_T/E_A/E_S/E_C,
omezené bezpečné substituce, integritu a JSON/hash auditního záznamu. Neodesílá na blockchain,
neprovádí neviditelnou instalaci ani automatickou externí akci. `.github/copilot-instructions.md`
nastavuje stejné pravidlo jako výchozí režim při práci s repozitářem.
