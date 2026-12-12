#!/usr/bin/env python3
"""
Calculates daily/monthly electricity costs from history.db.
Uses 15-min interval data + VT/NT schedule (tariffs.json) + rates and advances
(config_rates.py RATES / ADVANCES).

Usage:
  python3 costs.py                    # yesterday
  python3 costs.py --date 2026-10-14  # specific day
  python3 costs.py --month 2026-10    # full month
  python3 costs.py --all              # recompute every day in history.db (after a rate change)
"""

import argparse
import copy
import json
import os
import sqlite3
import sys
from calendar import monthrange
from datetime import date, timedelta


def _load_module(name):
    try:
        mod = __import__(name)
        return {k: v for k, v in vars(mod).items() if not k.startswith("_")}
    except ImportError:
        return {}

_cfg       = _load_module("config")
_rates_cfg = _load_module("config_rates")

DATA_DIR             = _cfg.get("DATA_DIR", "data")
RATES                = sorted(_rates_cfg.get("RATES", []), key=lambda r: r["valid_from"])
ADVANCES             = _rates_cfg.get("ADVANCES", [])
BILLING_START_MONTH  = _rates_cfg.get("BILLING_PERIOD_START_MONTH", 1)


# ---------------------------------------------------------------------------
# Slovak public holidays (needed for Flexi buy-back rate)
# ---------------------------------------------------------------------------

def _easter(year):
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day   = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def sk_holidays(year):
    easter = _easter(year)
    return {
        date(year, 1,  1),
        date(year, 1,  6),
        easter - timedelta(days=2),   # Veľký piatok
        easter + timedelta(days=1),   # Veľkonočný pondelok
        date(year, 5,  1),
        date(year, 5,  8),
        date(year, 7,  5),
        date(year, 8, 29),
        date(year, 9,  1),
        date(year, 9, 15),
        date(year, 11, 1),
        date(year, 11,17),
        date(year, 12,24),
        date(year, 12,25),
        date(year, 12,26),
    }


# ---------------------------------------------------------------------------
# Tariff helpers
# ---------------------------------------------------------------------------

def load_tariffs():
    path = os.path.join(DATA_DIR, "tariffs.json")
    if not os.path.exists(path):
        raise FileNotFoundError(f"tariffs.json not found — run tariffs.py first.")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _t2m(t):
    h, m = map(int, t.split(":"))
    return h * 60 + m


def _build_nt_ranges(tariffs):
    nt_weekday, nt_weekend = [], []
    for iv in tariffs["nt_intervals"]:
        s, e = _t2m(iv["t_from"]), _t2m(iv["t_to"])
        if iv.get("weekday", True):
            nt_weekday.append((s, e))
        if iv.get("weekend", True):
            nt_weekend.append((s, e))
    return nt_weekday, nt_weekend


def _in_range(m, s, e):
    if s < e:
        return s <= m < e
    return m >= s or m < e   # wraps midnight


def is_nt(slot_hhmm, is_weho, nt_weekday, nt_weekend):
    m = _t2m(slot_hhmm)
    return any(_in_range(m, s, e) for s, e in (nt_weekend if is_weho else nt_weekday))


# ---------------------------------------------------------------------------
# Rate helpers
# ---------------------------------------------------------------------------

def _deep_merge(base, override):
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


_rates_cache = {}
_warned_years = set()


def get_rates(day: date):
    """Rates valid on `day`: all RATES periods with valid_from <= day merged in order."""
    key = day.isoformat()
    if key in _rates_cache:
        return _rates_cache[key]
    periods = [p for p in RATES if p["valid_from"] <= key]
    if not periods:
        first = RATES[0]["valid_from"] if RATES else "žiadne"
        raise KeyError(
            f"Chýba cenník pre {key} (prvé obdobie v config_rates.py: {first}). "
            f"Doplň RATES v config_rates.py podľa cenníka ZSE."
        )
    merged = {}
    for p in periods:
        _deep_merge(merged, p)
    last_from = periods[-1]["valid_from"]
    if int(last_from[:4]) < day.year and day.year not in _warned_years:
        _warned_years.add(day.year)
        print(
            f"UPOZORNENIE: v config_rates.py chýba cenník pre rok {day.year} — "
            f"počítam so sadzbami platnými od {last_from}.",
            file=sys.stderr,
        )
    _rates_cache[key] = merged
    return merged


def consumption_rate(tariff, rates):
    """Final €/kWh incl. VAT: supply (VT/NT) + all per-kWh distribution fees."""
    net = rates["supply_eur_kwh"][tariff] + sum(rates["distribution_eur_kwh"].values())
    return net * (1 + rates["vat"])


def fixed_month(rates):
    """Fixed monthly fees incl. VAT."""
    return sum(rates["fixed_eur_month"].values()) * (1 + rates["vat"])


def fixed_day(day: date):
    """Share of fixed monthly fees for one day (rates valid on that day)."""
    return fixed_month(get_rates(day)) / monthrange(day.year, day.month)[1]


def buyback_rate(slot_hhmm, is_weho, rates):
    """Buy-back €/kWh, without VAT (household producer is not a VAT payer)."""
    b = rates["buyback_eur_kwh"]
    if is_weho:
        return b["weekend"]
    h = int(slot_hhmm.split(":")[0])
    if h < 10:
        return b["band1"]
    if h < 18:
        return b["band2"]
    return b["band3"]


# ---------------------------------------------------------------------------
# DB — readings (read) + costs (read/write)
# ---------------------------------------------------------------------------

def open_db():
    db_path = os.path.join(DATA_DIR, "history.db")
    if not os.path.exists(db_path):
        raise FileNotFoundError("history.db not found — run collector.py first.")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS costs (
            date             TEXT PRIMARY KEY,
            consumption_vt   REAL,
            consumption_nt   REAL,
            consumption_total REAL,
            production_vt    REAL,
            production_nt    REAL,
            production_total REAL,
            cost_consumption REAL,
            credit_flexi     REAL,
            net_variable     REAL,
            rates_year       INTEGER,
            computed_at      TEXT
        )
    """)
    conn.commit()
    return conn


def load_intervals(conn, day_str):
    return conn.execute(
        """SELECT ts, type, value_kwh FROM readings
           WHERE interval_minutes = 15 AND DATE(ts) = ?
           ORDER BY ts""",
        (day_str,),
    ).fetchall()


def save_cost(conn, r, rates_year, computed_at):
    conn.execute(
        """INSERT OR REPLACE INTO costs
           (date, consumption_vt, consumption_nt, consumption_total,
            production_vt, production_nt, production_total,
            cost_consumption, credit_flexi, net_variable,
            rates_year, computed_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            r["date"],
            r["consumption_vt"], r["consumption_nt"], r["consumption_total"],
            r["production_vt"],  r["production_nt"],  r["production_total"],
            r["cost_consumption"], r["credit_flexi"], r["net_variable"],
            rates_year, computed_at,
        ),
    )
    conn.commit()


def _load_cost_rows(conn):
    return conn.execute(
        """SELECT date, consumption_vt, consumption_nt, consumption_total,
                  production_total, cost_consumption, credit_flexi
           FROM costs ORDER BY date"""
    ).fetchall()


def _summarize(rows):
    """Totals over cost rows (date, cons_vt, cons_nt, cons, prod, cost, credit).
    Fixed fees are prorated per day with data, using rates valid on that day."""
    cons_vt = sum(r[1] for r in rows)
    cons_nt = sum(r[2] for r in rows)
    cons    = sum(r[3] for r in rows)
    prod    = sum(r[4] for r in rows)
    cost    = sum(r[5] for r in rows)
    cred    = sum(r[6] for r in rows)
    fixed   = sum(fixed_day(date.fromisoformat(r[0])) for r in rows)
    total   = cost - cred + fixed
    return {
        "days_with_data":     len(rows),
        "consumption_vt_kwh": round(cons_vt, 4),
        "consumption_nt_kwh": round(cons_nt, 4),
        "consumption_kwh":    round(cons, 4),
        "production_kwh":     round(prod, 4),
        "cost_eur":           round(cost, 4),
        "credit_eur":         round(cred, 4),
        "net_variable_eur":   round(cost - cred, 4),
        "fixed_eur":          round(fixed, 2),
        "total_eur":          round(total, 4),
        "avg_price_eur_kwh":  round(total / cons, 4) if cons else None,
    }


def _month_summaries(all_rows):
    by_month = {}
    for r in all_rows:
        by_month.setdefault(r[0][:7], []).append(r)
    return [{"month": m, **_summarize(rows)} for m, rows in sorted(by_month.items())]


def billing_period_start(day: date) -> date:
    year = day.year if day.month >= BILLING_START_MONTH else day.year - 1
    return date(year, BILLING_START_MONTH, 1)


def billing_period_end(start: date) -> date:
    return date(start.year + 1, start.month, 1) - timedelta(days=1)


def _billing_periods(all_rows, today):
    """One summary per billing period that has cost data, incl. advances and balance.
    balance_eur < 0 → expected overpayment (preplatok), > 0 → underpayment (nedoplatok)."""
    by_period = {}
    for r in all_rows:
        by_period.setdefault(billing_period_start(date.fromisoformat(r[0])), []).append(r)

    result = []
    for start, rows in sorted(by_period.items()):
        end = billing_period_end(start)
        in_period = [a for a in ADVANCES
                     if start.isoformat() <= a["due"] <= end.isoformat()]
        paid    = [a for a in in_period if a["due"] <= today.isoformat()]
        summary = _summarize(rows)
        paid_eur = sum(a["amount_eur"] for a in paid)
        result.append({
            "period_from":          start.isoformat(),
            "period_to":            end.isoformat(),
            "months":               sorted({r[0][:7] for r in rows}),
            **summary,
            "advances_count":       len(paid),
            "advances_paid_eur":    round(paid_eur, 2),
            "advances_planned_eur": round(sum(a["amount_eur"] for a in in_period), 2),
            "balance_eur":          round(summary["total_eur"] - paid_eur, 2),
        })
    return result


DAILY_DAYS = 31   # rolling window for the "daily" list (spans month boundaries)


def write_costs_json(conn, computed_at):
    # Data arrive with a 1-day lag, so the summary month is the month of yesterday
    # (on the 1st this still shows the just-finished month instead of an empty one).
    today = date.today()
    ref   = today - timedelta(days=1)
    month_key   = f"{ref.year}-{ref.month:02d}"
    daily_start = (ref - timedelta(days=DAILY_DAYS - 1)).isoformat()

    all_rows = _load_cost_rows(conn)
    daily    = conn.execute(
        """SELECT date, consumption_total, production_total,
                  cost_consumption, credit_flexi, net_variable,
                  consumption_vt, consumption_nt
           FROM costs WHERE date >= ? ORDER BY date""",
        (daily_start,),
    ).fetchall()

    if not daily:
        return

    month_rows = [r for r in all_rows if r[0].startswith(month_key)]
    current    = _summarize(month_rows)
    months     = _month_summaries(all_rows)
    periods    = _billing_periods(all_rows, today)
    cur_start  = billing_period_start(ref).isoformat()
    cur_period = next((p for p in periods if p["period_from"] == cur_start), None)

    payload = {
        "computed_at":        computed_at,
        "month":              month_key,
        "days_with_data":     current["days_with_data"],
        "consumption_kwh":    current["consumption_kwh"],
        "production_kwh":     current["production_kwh"],
        "cost_eur":           current["cost_eur"],
        "credit_eur":         current["credit_eur"],
        "net_variable_eur":   current["net_variable_eur"],
        "fixed_eur":          current["fixed_eur"],
        "total_eur":          current["total_eur"],
        "avg_price_eur_kwh":  current["avg_price_eur_kwh"],
        "daily": [
            {
                "date":              r[0],
                "consumption_vt":    r[6],
                "consumption_nt":    r[7],
                "consumption_total": r[1],
                "production_total":  r[2],
                "cost_consumption":  r[3],
                "credit_flexi":      r[4],
                "net_variable":      r[5],
            }
            for r in daily
        ],
        "months": months,
        # Months of the reference year only — rows for the HA "Invoice" flex-table-card
        # (the card cannot filter rows; its footer sums them into the yearly total).
        "months_current_year": [m for m in months if m["month"].startswith(f"{ref.year}-")],
        # Months of the current billing period (e.g. 12/2026 – 11/2027) — HA "Invoice" table.
        "months_billing_period": [m for m in months
                                  if cur_period and m["month"] in cur_period["months"]],
        # Current billing period incl. advances paid and expected balance.
        "billing_period": cur_period,
        # All billing periods with data (history, e.g. to compare with ZSE invoices).
        "billing_periods": periods,
    }

    path = os.path.join(DATA_DIR, "costs.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"costs.json written → {path}")


# ---------------------------------------------------------------------------
# Calculation
# ---------------------------------------------------------------------------

def calc_day(conn, day: date, tariffs, holidays_set):
    rates   = get_rates(day)
    is_weho = day.weekday() >= 5 or day in holidays_set
    nt_weekday, nt_weekend = _build_nt_ranges(tariffs)
    price   = {t: consumption_rate(t, rates) for t in ("vt", "nt")}

    rows = load_intervals(conn, day.isoformat())
    if not rows:
        return None

    cons = {"vt": 0.0, "nt": 0.0}
    prod = {"vt": 0.0, "nt": 0.0}
    cost_cons = 0.0
    credit    = 0.0

    for ts, type_, kwh in rows:
        hhmm   = ts[11:16]
        tariff = "nt" if is_nt(hhmm, is_weho, nt_weekday, nt_weekend) else "vt"

        if type_ == "consumption":
            cons[tariff] += kwh
            cost_cons    += kwh * price[tariff]
        elif type_ == "production":
            prod[tariff] += kwh
            credit       += kwh * buyback_rate(hhmm, is_weho, rates)

    return {
        "date":              day.isoformat(),
        "is_weho":           is_weho,
        "consumption_vt":    round(cons["vt"], 4),
        "consumption_nt":    round(cons["nt"], 4),
        "consumption_total": round(cons["vt"] + cons["nt"], 4),
        "production_vt":     round(prod["vt"], 4),
        "production_nt":     round(prod["nt"], 4),
        "production_total":  round(prod["vt"] + prod["nt"], 4),
        "cost_consumption":  round(cost_cons, 4),
        "credit_flexi":      round(credit, 4),   # DB column name kept for compatibility
        "net_variable":      round(cost_cons - credit, 4),
    }


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def _sep(char="-", width=54):
    print(char * width)


def print_day(r):
    fixed = fixed_day(date.fromisoformat(r["date"]))
    label = "  [víkend/sviatok]" if r["is_weho"] else ""
    print()
    _sep("=")
    print(f"  {r['date']}{label}")
    _sep("=")
    print(f"  Odber   VT {r['consumption_vt']:>7.3f} kWh   NT {r['consumption_nt']:>7.3f} kWh   Σ {r['consumption_total']:>7.3f} kWh")
    print(f"  Výroba  VT {r['production_vt']:>7.3f} kWh   NT {r['production_nt']:>7.3f} kWh   Σ {r['production_total']:>7.3f} kWh")
    _sep()
    print(f"  Náklad odber:        {r['cost_consumption']:>8.4f} €")
    print(f"  Výkup:              -{r['credit_flexi']:>8.4f} €")
    print(f"  Variabilné náklady:  {r['net_variable']:>8.4f} €")
    print(f"  Fixné (podiel dňa):+ {fixed:>8.4f} €")
    _sep()
    print(f"  Celkom:              {r['net_variable'] + fixed:>8.4f} €")


def print_month(results, month_str):
    fixed = sum(fixed_day(date.fromisoformat(r["date"])) for r in results)
    cons  = sum(r["consumption_total"] for r in results)
    prod  = sum(r["production_total"]  for r in results)
    cost  = sum(r["cost_consumption"]  for r in results)
    cred  = sum(r["credit_flexi"]      for r in results)
    net   = cost - cred + fixed

    print()
    _sep("=")
    print(f"  Mesiac: {month_str}   ({len(results)} dní s dátami)")
    _sep("=")
    print(f"  Odber celkom:        {cons:>8.3f} kWh")
    print(f"  Výroba celkom:       {prod:>8.3f} kWh")
    _sep()
    print(f"  Náklad odber:        {cost:>8.4f} €")
    print(f"  Výkup:              -{cred:>8.4f} €")
    print(f"  Variabilné náklady:  {cost - cred:>8.4f} €")
    print(f"  Fixné poplatky:    + {fixed:>8.2f} €")
    _sep()
    print(f"  CELKOM:              {net:>8.4f} €")
    if cons > 0:
        print(f"  Priem. cena/kWh:     {net / cons:>8.4f} €/kWh")

    print()
    print("  Deň          Odber    Výroba   Náklad    Výkup  Netto var.")
    _sep()
    for r in results:
        flag = " *" if r["is_weho"] else ""
        print(
            f"  {r['date']}"
            f"  {r['consumption_total']:>6.3f}"
            f"  {r['production_total']:>7.3f}"
            f"  {r['cost_consumption']:>7.4f}"
            f"  {r['credit_flexi']:>7.4f}"
            f"  {r['net_variable']:>8.4f}{flag}"
        )


def print_billing_period(p):
    state = "preplatok" if p["balance_eur"] < 0 else "nedoplatok"
    print()
    _sep("=")
    print(f"  Fakturačné obdobie {p['period_from']} – {p['period_to']}   ({p['days_with_data']} dní s dátami)")
    _sep("=")
    print(f"  Náklady spolu:       {p['total_eur']:>8.2f} €")
    print(f"  Zálohy zaplatené:  - {p['advances_paid_eur']:>8.2f} €   ({p['advances_count']}×, plán {p['advances_planned_eur']:.2f} €)")
    _sep()
    print(f"  Odhad ({state}): {abs(p['balance_eur']):>8.2f} €")


def _calc_and_save(conn, days, tariffs, computed_at):
    holidays = {}
    results  = []
    for day in days:
        if day.year not in holidays:
            holidays[day.year] = sk_holidays(day.year)
        r = calc_day(conn, day, tariffs, holidays[day.year])
        if r:
            save_cost(conn, r, day.year, computed_at)
            results.append(r)
    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Kalkulácia nákladov na elektrinu")
    group  = parser.add_mutually_exclusive_group()
    group.add_argument("--date",  metavar="YYYY-MM-DD", help="Konkrétny deň (default: včera)")
    group.add_argument("--month", metavar="YYYY-MM",    help="Celý mesiac")
    group.add_argument("--all",   action="store_true",
                       help="Prepočítať všetky dni v history.db (po zmene cenníka)")
    args = parser.parse_args()

    from datetime import datetime
    tariffs     = load_tariffs()
    conn        = open_db()
    computed_at = datetime.now().isoformat(timespec="seconds")

    if args.all:
        first, last = conn.execute(
            "SELECT MIN(DATE(ts)), MAX(DATE(ts)) FROM readings WHERE interval_minutes = 15"
        ).fetchone()
        if not first:
            print("Žiadne 15-minútové dáta v history.db.")
            conn.close()
            return
        d0, d1 = date.fromisoformat(first), date.fromisoformat(last)
        days   = [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]
        results = _calc_and_save(conn, days, tariffs, computed_at)
        print(f"Prepočítaných {len(results)} dní ({first} – {last}).")
        for p in _billing_periods(_load_cost_rows(conn), date.today()):
            print_billing_period(p)

    elif args.month:
        year, month = map(int, args.month.split("-"))
        days    = [date(year, month, d) for d in range(1, monthrange(year, month)[1] + 1)]
        results = _calc_and_save(conn, days, tariffs, computed_at)
        if not results:
            print(f"Žiadne dáta pre {args.month}.")
            conn.close()
            return
        print_month(results, args.month)

    else:
        day     = date.fromisoformat(args.date) if args.date else date.today() - timedelta(days=1)
        results = _calc_and_save(conn, [day], tariffs, computed_at)
        if not results:
            print(f"Žiadne 15-minútové dáta pre {day}.")
            conn.close()
            return
        print_day(results[0])

    write_costs_json(conn, computed_at)
    conn.close()


if __name__ == "__main__":
    main()
