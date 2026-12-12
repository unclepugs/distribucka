# Cenník ZSE a zálohové platby — používa costs.py.
# Tento súbor je v gite (neobsahuje tajomstvá), na HA sa dostane cez `git pull`.
#
# ---------------------------------------------------------------------------
# RATES — cenník s dátumom platnosti
# ---------------------------------------------------------------------------
# Zoznam období zoradený podľa `valid_from`. Prvé obdobie musí byť úplné, každé
# ďalšie obsahuje LEN položky, ktoré sa zmenili — zvyšok sa prevezme z predošlého.
# Pre daný deň platí zlúčenie všetkých období s `valid_from` <= deň.
#
# Všetky ceny sú BEZ DPH, presne ako na faktúre ZSE (stĺpec „Cena bez DPH“):
#   - odber (supply + distribution) a fixné poplatky → costs.py pripočíta `vat`
#   - výkup (buyback) → BEZ DPH, domácnosť-výrobca nie je platiteľ DPH
#
# Pri zmene cenníka (typicky 1. januára) pridaj nové obdobie, napr.:
#   {"valid_from": "2027-01-01", "supply_eur_kwh": {"vt": ..., "nt": ...}, ...}
# Ak pre aktuálny rok chýba obdobie, costs.py počíta s poslednými sadzbami
# a vypíše upozornenie.
#
# Zdroj: vyúčtovacia faktúra 7011148793 (odber, produkt DD5/DD6 + D3 aktiv)
#        a faktúry za výrobu 1100005582 / 1300006996 (obdobie 12/2025 – 11/2026).

RATES = [
    {
        "valid_from": "2025-12-01",
        "vat": 0.19,
        # Dodávka elektriny — DomovVykurovanie DD5/DD6 (€/kWh)
        "supply_eur_kwh": {
            "vt": 0.0992,
            "nt": 0.0669,
        },
        # Distribúcia a regulované poplatky — D3 aktiv (€/kWh, platí pre VT aj NT)
        "distribution_eur_kwh": {
            "system_services":   0.0124207,   # Platba za systémové služby
            "system_operation":  0.0159,      # Platba za prevádzkovanie systému
            "distribution_var":  0.00414,     # Variabilná zložka tarify za distribúciu
            "losses":            0.01029,     # Platba za straty elektr. pri distribúcii
            "nuclear_fund":      0.00327,     # Odvod do jadrového fondu
        },
        # Fixné mesačné poplatky (€/mesiac, bez DPH)
        "fixed_eur_month": {
            "supply_meter":       1.50,       # Mesačná platba za jedno odberné miesto
            "distribution_fixed": 12.04,      # Pevná mesačná zložka tarify za 1 OM (96,013 A × 0,1254)
            "production_meter":   2.521008,   # Výroba: mesačná platba za odberné miesto (fakturuje sa s DPH)
        },
        # Výkup — Dynamický výkupný produkt (€/kWh, BEZ DPH)
        "buyback_eur_kwh": {
            "band1":   0.069,   # Po–Pi 00:00–09:59
            "band2":   0.040,   # Po–Pi 10:00–17:59
            "band3":   0.068,   # Po–Pi 18:00–23:59
            "weekend": 0.041,   # So–Ne + sviatky, celý deň
        },
    },
    {
        "valid_from": "2026-01-01",
        "supply_eur_kwh": {
            "vt": 0.1533,
            "nt": 0.1073,
        },
        "distribution_eur_kwh": {
            "system_services":   0.0109796,
            "system_operation":  0.014071,
            "distribution_var":  0.003962,
            "losses":            0.007468,
            "nuclear_fund":      0.00327,
        },
    },
    {
        "valid_from": "2026-07-01",
        "buyback_eur_kwh": {
            "band2":   0.036,
            "weekend": 0.034,
        },
    },
    # {"valid_from": "2027-01-01", ...},   # doplniť po zverejnení cenníka ZSE na rok 2027
]

# ---------------------------------------------------------------------------
# Fakturačné obdobie a zálohové platby (preddavky) za elektrinu
# ---------------------------------------------------------------------------
# Fakturačné obdobie začína 1. dňa tohto mesiaca (ZSE: 1.12. – 30.11.).
BILLING_PERIOD_START_MONTH = 12

# Zálohy za elektrinu s DPH (bez poplatku za ZSE Služby pre domov).
# `due` = dátum splatnosti; záloha sa ráta ako zaplatená, keď `due` <= dnes.
# Zálohu priraďuje costs.py do fakturačného obdobia podľa `due`.
# Zdroj: faktúra 7011148793 — prehľad preddavkov a harmonogram budúcich platieb.
ADVANCES = [
    # Obdobie 12/2025 – 11/2026 (vyúčtované faktúrou 7011148793)
    {"due": "2025-12-29", "amount_eur": 220.00},
    {"due": "2026-01-19", "amount_eur": 220.00},
    {"due": "2026-02-18", "amount_eur": 279.00},
    {"due": "2026-03-18", "amount_eur": 279.00},
    {"due": "2026-04-20", "amount_eur": 279.00},
    {"due": "2026-05-18", "amount_eur": 279.00},
    {"due": "2026-06-18", "amount_eur": 279.00},
    {"due": "2026-07-20", "amount_eur": 279.00},
    {"due": "2026-08-18", "amount_eur": 279.00},
    {"due": "2026-09-18", "amount_eur": 279.00},
    {"due": "2026-10-19", "amount_eur": 279.00},
    # Obdobie 12/2026 – 11/2027 (harmonogram z faktúry 7011148793)
    {"due": "2026-12-23", "amount_eur": 279.00},
    {"due": "2027-01-18", "amount_eur": 279.00},
    {"due": "2027-02-18", "amount_eur": 279.00},
    {"due": "2027-03-18", "amount_eur": 279.00},
    {"due": "2027-04-18", "amount_eur": 279.00},
    {"due": "2027-05-18", "amount_eur": 279.00},
    {"due": "2027-06-18", "amount_eur": 279.00},
    {"due": "2027-07-18", "amount_eur": 279.00},
    {"due": "2027-08-18", "amount_eur": 279.00},
    {"due": "2027-09-18", "amount_eur": 279.00},
    {"due": "2027-10-18", "amount_eur": 279.00},
]
