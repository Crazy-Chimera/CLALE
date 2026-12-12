# CLALE

Autonomous Economic Opportunity Intelligence & Activation.

Vývoj probíhá ve větvích přes pull requesty. Tento úvodní commit obsahuje jen README, aby šlo otevírat PR.

## T-001 v1: CLALE 3.0 Intelligence Core (offline)

```bash
pip install -r requirements.txt
python -m pytest -q
python -m clale_core.radar --db clale.db --input data/sample_entities_SYNTHETIC.csv --out radar.csv
```

- SQLite schéma 21 tabulek s historií: řádek se nepřepisuje ani nemaže, změna = nová verze.
- Skóre EPI, RSP, FDI, DAI, GPI, UCI → OPS = 0,20 EPI + 0,20 RSP + 0,25 FDI + 0,10 GPI + 0,10 DAI + 0,15 UCI,
  OPC (součin, penalizuje chybějící a rozporné údaje), AP = OPS × OPC / 100, horizonty T0–T4.
- Štítky CONFIRMED / VERIFIED / INFERRED / PREDICTED / UNKNOWN; predikce nikdy nemá štítek faktu
  a bez důkazního záznamu ji databáze odmítne.
- Data v `data/` jsou smyšlená (SYNTHETIC).
