"""Seed the sample database. Plain sqlite3, no ORM.

Not the subject of the scenario. Exists so the SQL step has something real to
hit. Rebuilt from scratch on every call — deterministic rows, deterministic
answers.

`build(path)` writes the ten curated rows the drivers and their captured output
depend on. `build(path, n_orders=50_000)` keeps those ten and pads with seeded
synthetic rows, for probing how checkpoint size responds to table size. It does
not: see growth_check.py.
"""

import random
import sqlite3

ROWS = [
    # id, region, product, amount, order_date, ship_days, promised_days
    (1, "west", "widget", 1200.00, "2024-01-14", 2, 3),
    (2, "west", "gadget", 3400.00, "2024-02-03", 5, 3),
    (3, "east", "widget", 900.00, "2024-02-19", 1, 3),
    (4, "east", "doohickey", 5100.00, "2024-03-07", 4, 5),
    (5, "north", "gadget", 2200.00, "2024-03-22", 9, 5),
    (6, "west", "doohickey", 4800.00, "2024-05-11", 3, 3),
    (7, "east", "gadget", 1750.00, "2024-06-30", 7, 5),
    (8, "north", "widget", 640.00, "2024-08-08", 2, 3),
    (9, "west", "widget", 1500.00, "2024-09-01", 6, 3),
    (10, "north", "doohickey", 3900.00, "2024-11-17", 4, 5),
]

REGIONS = ("west", "east", "north", "south")
PRODUCTS = ("widget", "gadget", "doohickey", "sprocket", "flange")

DDL = """
CREATE TABLE orders (
    id             INTEGER PRIMARY KEY,
    region         TEXT    NOT NULL,
    product        TEXT    NOT NULL,
    amount         REAL    NOT NULL,
    order_date     TEXT    NOT NULL,
    ship_days      INTEGER NOT NULL,
    promised_days  INTEGER NOT NULL
);
"""


def synthetic(n_orders: int, seed: int = 0) -> list[tuple]:
    """Filler rows after the curated ten. Seeded, so a rebuild repeats itself."""
    rng = random.Random(seed)
    return [
        (
            i,
            rng.choice(REGIONS),
            rng.choice(PRODUCTS),
            round(rng.uniform(50, 9500), 2),
            f"{rng.choice((2023, 2024, 2025))}-"
            f"{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
            rng.randint(1, 12),
            rng.choice((3, 5, 7)),
        )
        for i in range(len(ROWS) + 1, n_orders + 1)
    ]


def build(path: str, n_orders: int | None = None) -> None:
    """Drop and recreate `orders` at `path`.

    Default is the ten curated rows — the drivers' captured output depends on
    them. A larger `n_orders` keeps those ten and appends synthetic rows.
    """
    rows = ROWS if n_orders is None else ROWS + synthetic(n_orders)
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("DROP TABLE IF EXISTS orders")
        conn.execute(DDL)
        conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.close()


def query(path: str, sql: str) -> tuple[list[str], list[tuple]]:
    """Run read-only SQL. Returns (column names, rows)."""
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(sql)
        cols = [d[0] for d in cur.description or []]
        return cols, cur.fetchall()
    finally:
        conn.close()
