"""Cedar Ridge Supply, a fictitious farm and hardware wholesaler, as a SQLite database (SPEC.md section 6.3).

    python make_db.py OUT

writes the database to OUT, replacing any file there. The rows come from random.Random(20261202) and the lists
below, so every run writes the same rows under any hash seed. Every name, number and code is made up. Emails use
example.test, phone numbers use 555-0100 to 555-0159, and tax ids start with 00, a prefix that is never issued.
The generator is committed and the database is not.

Only ORD_LN.ORD_NO declares a foreign key. Five more joins hold in the data with no declaration, for Auto
Ontology's join inference to find: ORD_HDR.CUST_REF to CUST_MSTR, ORD_HDR.APPR_BY to EMP, ORD_LN.ITEM_CD to ITEM,
ORD_PROMO.ORD_NO to ORD_HDR and ORD_PROMO.PROMO_ID to PROMO. Two of them fail the value test of section 3.3 on
purpose: three managers approve all orders, and orders use four of the ten promotions. Each has fewer than 5 distinct
values, so a person decides them.

Codes are at most 3 characters and numeric keys are below 1000, so they cannot match the value scan of the gate's
check P3. Prices, limits and discounts are 10 or more, so no row value is a prefix of a SQLite version string.
"""

import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

SEED = 20261202

SCHEMA = """
CREATE TABLE CUST_MSTR (
    CUST_ID    INTEGER PRIMARY KEY,
    CUST_NM    VARCHAR(60) NOT NULL,
    EMAIL_ADDR VARCHAR(80),
    PHONE_NO   VARCHAR(20),
    TAX_ID     CHAR(10),
    STS_CD     CHAR(1) NOT NULL DEFAULT 'A'
);
CREATE TABLE CUST_X (
    CUST_ID    INTEGER PRIMARY KEY,
    CREDIT_LMT NUMERIC(12,2),
    CURR_CD    CHAR(3) NOT NULL DEFAULT 'USD'
);
CREATE TABLE ITEM (
    ITEM_CD   VARCHAR(8) PRIMARY KEY,
    ITEM_DESC VARCHAR(80) NOT NULL,
    LIST_PRC  NUMERIC(12,2) NOT NULL
);
CREATE TABLE EMP (
    EMP_ID     INTEGER PRIMARY KEY,
    EMP_NM     VARCHAR(60) NOT NULL,
    EMAIL_ADDR VARCHAR(80)
);
CREATE TABLE PROMO (
    PROMO_ID INTEGER PRIMARY KEY,
    PROMO_NM VARCHAR(40) NOT NULL,
    DISC_PCT NUMERIC(5,2) NOT NULL
);
CREATE TABLE ORD_HDR (
    ORD_NO   INTEGER PRIMARY KEY,
    CUST_REF INTEGER NOT NULL,
    APPR_BY  INTEGER,
    ORD_DT   DATE NOT NULL,
    STS_CD   CHAR(2) NOT NULL DEFAULT 'OP',
    TOT_AMT  NUMERIC(12,2) NOT NULL DEFAULT 0,
    CURR_CD  CHAR(3) NOT NULL
);
CREATE TABLE ORD_LN (
    ORD_NO   INTEGER NOT NULL REFERENCES ORD_HDR (ORD_NO),
    LN_NO    INTEGER NOT NULL,
    ITEM_CD  VARCHAR(8) NOT NULL,
    QTY      INTEGER NOT NULL,
    UNIT_PRC NUMERIC(12,2) NOT NULL,
    PRIMARY KEY (ORD_NO, LN_NO)
);
CREATE TABLE ORD_PROMO (
    ORD_NO   INTEGER NOT NULL,
    PROMO_ID INTEGER NOT NULL,
    PRIMARY KEY (ORD_NO, PROMO_ID)
);
CREATE TRIGGER ORD_HDR_BU BEFORE UPDATE ON ORD_HDR
WHEN OLD.STS_CD = 'CL' AND NEW.STS_CD <> 'CL'
BEGIN
    SELECT RAISE(ABORT, 'a closed order stays closed');
END;
"""

PLACES = ("Alder Creek", "Bluestem", "Copper Flat", "Deer Lodge", "Elk Ridge", "Fox Hollow", "Granite Bay",
          "Hawk Valley", "Iron Gate", "Juniper", "Kettle River", "Lone Pine")
TRADES = ("Feed", "Farm Supply", "Hardware", "Co-op", "Ranch", "Garden Center")
STAFF = ("Ada Alder", "Ben Brook", "Cora Cole", "Dev Dunn", "Elin Ellis", "Faye Frost", "Gus Grant", "Hana Hale")
MANAGERS = (11, 12, 13)  # EMP_ID of the three employees who approve orders
ITEMS = (
    ("F01", "Layer pellets 50 lb"), ("F02", "Scratch grains 50 lb"), ("F03", "Sweet feed 50 lb"),
    ("F04", "Calf starter 25 lb"), ("F05", "Mineral block 33 lb"), ("G01", "Garden hose 50 ft"),
    ("G02", "Tomato cage 54 in"), ("G03", "Seed starter tray"), ("G04", "Bark mulch 2 cu ft"),
    ("G05", "Pruning shears"), ("H01", "Galvanized pail 10 qt"), ("H02", "Fence staples 1 lb"),
    ("H03", "Gate hinge set"), ("H04", "Hex bolts 3/8 in"), ("H05", "Barbed wire spool"),
    ("P01", "Barn paint red 5 gal"), ("P02", "Deck stain 1 gal"), ("P03", "Paint roller 9 in"),
    ("P04", "Canvas drop cloth"), ("P05", "Exterior primer 1 gal"), ("T01", "Square shovel"),
    ("T02", "Hay fork"), ("T03", "Wheelbarrow 6 cu ft"), ("T04", "Post hole digger"), ("T05", "Fence pliers"),
)
PROMOS = ("Spring Planting", "Mud Season", "Hay Days", "Fencing Week", "Harvest Close-out", "Paint Event",
          "Tool Days", "Winter Feed", "Garden Kickoff", "Year End")
USED_PROMOS = (21, 23, 26, 28)  # PROMO_ID of the four promotions orders use


def rows(rng: random.Random) -> dict[str, list[tuple]]:
    """Every row of every table, in insert order."""
    names = rng.sample([f"{place} {trade}" for place in PLACES for trade in TRADES], 60)
    customers = []
    for n, name in enumerate(names):
        cust_id = 101 + n
        email = None if rng.random() < 0.1 else f"buyer{cust_id}@example.test"
        phone = None if rng.random() < 0.1 else f"208-555-01{n:02d}"
        tax_id = None if rng.random() < 0.2 else f"00-{rng.randrange(1000000, 10000000)}"
        customers.append((cust_id, name, email, phone, tax_id, rng.choices("AIH", weights=(50, 7, 3))[0]))
    extended = sorted(rng.sample([c[0] for c in customers], 48))
    currency = {cust_id: rng.choices(("USD", "CAD"), weights=(5, 1))[0] for cust_id in extended}
    cust_x = [(cust_id, rng.choice((2500.0, 5000.0, 7500.0, 10000.0, 15000.0, 25000.0)), currency[cust_id])
              for cust_id in extended]
    items = [(code, desc, round(rng.uniform(12, 480), 2)) for code, desc in ITEMS]
    price = {code: list_price for code, _, list_price in items}
    staff = [(11 + n, name, f"{name.lower().replace(' ', '.')}@cedar-ridge.example.test")
             for n, name in enumerate(STAFF)]
    promos = [(21 + n, name, rng.choice((10.0, 12.5, 15.0, 20.0, 25.0))) for n, name in enumerate(PROMOS)]

    days = sorted(rng.randrange(360) for _ in range(400))
    lines_per_order = [1] * 400
    while sum(lines_per_order) < 1200:
        n = rng.randrange(400)
        if lines_per_order[n] < 5:
            lines_per_order[n] += 1
    orders, lines = [], []
    for n, (day, count) in enumerate(zip(days, lines_per_order)):
        ord_no = 501 + n
        cust_id = rng.choice(customers)[0]
        total = 0.0
        for ln_no, code in enumerate(rng.sample([code for code, _ in ITEMS], count), 1):
            qty = rng.randint(1, 24)
            unit = round(price[code] * (0.95 if qty >= 12 else 1.0), 2)
            total += round(qty * unit, 2)
            lines.append((ord_no, ln_no, code, qty, unit))
        total = round(total, 2)
        approver = rng.choice(MANAGERS) if total >= 1500 else None
        status = rng.choices(("OP", "SH", "CL", "CN"), weights=(8, 12, 75, 5))[0]
        ordered = (date(2025, 1, 2) + timedelta(days=day)).isoformat()
        orders.append((ord_no, cust_id, approver, ordered, status, total, currency.get(cust_id, "USD")))
    promoted = sorted(rng.sample([order[0] for order in orders], 90))
    order_promos = [(ord_no, rng.choice(USED_PROMOS)) for ord_no in promoted]
    return {"CUST_MSTR": customers, "CUST_X": cust_x, "ITEM": items, "EMP": staff, "PROMO": promos,
            "ORD_HDR": orders, "ORD_LN": lines, "ORD_PROMO": order_promos}


def main(out: str) -> None:
    path = Path(out)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    try:
        con.executescript(SCHEMA)
        for table, values in rows(random.Random(SEED)).items():
            marks = ", ".join("?" * len(values[0]))
            con.executemany(f"INSERT INTO {table} VALUES ({marks})", values)
        con.commit()
    finally:
        con.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python make_db.py OUT")
    main(sys.argv[1])
