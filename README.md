# CLALE

Autonomous Economic Opportunity Intelligence & Activation.

Vývoj probíhá ve větvích přes pull requesty. Tento úvodní commit obsahuje jen README, aby šlo otevírat PR.

## T-001 v2: Research-Hacker Engine 1.0, offline jádro

```bash
pip install -r requirements.txt
python -m pytest -q
python -m clale_core.synthetic data/SYNTHETIC/world.json      # znovu vytvoří syntetický svět
python -m clale_core.cycle --db clale.db --input data/SYNTHETIC/   # 7 radarů do radary/, audit do radary/audit/
```

- `research_hacker_cycle()` pro pilot EED, PPWR a CBAM: RHE-02 entity resolution (EMS, konfliktní ID blokuje),
  RHE-03 profil (EPI, ECI, EDI, UCI, DAI, OPC), RHE-04 RIS + RS0–RS5, RHE-05 FDI s P(potřeba) a P(nákup),
  RHE-06 PFS, RHE-07 SCS + C0/C1/C2, RHE-08 EGI (jen C2), RHE-09 SNS, RHE-10 OPS + brána MOST (právní STOP).
- SQLite, 26 tabulek s historií a proveniencí (source_id, retrieved_at, raw_record_hash povinné).
- 7 radarů jako CSV + audit sjednocení subjektů.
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

## T-001 v6: RHE 1.4 ENAP (offline, nic neodesílá)

```bash
python -m clale_core.enap_synthetic data/SYNTHETIC/pilot_30.json   # 30 smyšlených podniků, 2 případy
python -m clale_core.enap --pilot data/SYNTHETIC/pilot_30.json [--store]
```

- Stavový automat 17 + 5 stavů (`migrations/004_enap.sql`, tabulka `enap_transitions`); každý přechod
  kontroluje databáze a zapisuje do neměnné `activation_case_history` s autorem změny (`clale.actor`).
- OVI (DQ, EV, CV, DV, LV), PRI (chybějící údaj = neutrální 50), ESN varianty A/B/C (jen návrh),
  AAG 9 kontrol → PASS / CONDITIONAL_PASS / BLOCKED, EAV a EAV_activation (ETF, FRICTION_ID), CV, DCI, EAI, KPI.
- EAE připraví jen koncept zprávy se 7 náležitostmi. Odeslání zapisuje člověk (`SENT_BY_HUMAN` s odkazem);
  bez něj případ nejde do CONTACTED. V pilotu jsou to smyšlené záznamy `synthetic:…`.
- ACTIVE jen s posledním AAG = PASS a souhlasem všech nezbytných účastníků (inv. 16).
- EAC-P/V/S jen z ověřeného výsledku a ověřeného příspěvku, P → V → S, součet ≤ EAV (inv. 17, 18);
  export přes pohled `eac_report`, kde EAC-P nikdy nenese ověřenou hodnotu (inv. 19).
- Odkazy na důkazy jen v povoleném formátu `doc|contract|meter|invoice|audit|registry|synthetic:<id>`.
- Příspěvky k výsledku jsou v tabulce `outcome_contributions` (RHE 1.4); `contribution_records` z RHE 1.3
  zůstává pro analytické příspěvky ke struktuře.
