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
