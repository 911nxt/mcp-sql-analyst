"""Deterministic seeder that creates a realistic SaaS SQLite database."""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "demo_saas.db"

PLANS = {
    "starter": {"monthly_price_cents": 4900, "annual_multiplier": 10},
    "growth": {"monthly_price_cents": 19900, "annual_multiplier": 10},
    "enterprise": {"monthly_price_cents": 79900, "annual_multiplier": 10},
}

SEGMENTS = ["smb", "mid_market", "enterprise"]
COUNTRIES = ["US", "GB", "DE", "CA", "FR", "NL", "AU", "SG", "JP", "SE"]
INDUSTRIES = [
    "fintech",
    "devtools",
    "ecommerce",
    "healthcare",
    "logistics",
    "education",
    "security",
]
COMPANY_PREFIXES = [
    "Northstar",
    "Cobalt",
    "Vektor",
    "Harbor",
    "Quarry",
    "Beacon",
    "Summit",
    "Drift",
    "Loomis",
    "Meridian",
    "Cinder",
    "Strata",
    "Signal",
    "Canopy",
    "Foundry",
    "Kestrel",
    "Opal",
    "Bridge",
    "Pulse",
    "Aether",
]
COMPANY_SUFFIXES = ["Labs", "Systems", "Cloud", "Analytics", "Works", "AI", "Data", "Ops"]
EVENT_TYPES = [
    "login",
    "query_executed",
    "dashboard_viewed",
    "report_exported",
    "alert_created",
    "api_key_rotated",
    "invite_sent",
]

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    company_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL,
    industry TEXT,
    segment TEXT NOT NULL CHECK (segment IN ('smb', 'mid_market', 'enterprise')),
    acquisition_channel TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE subscriptions (
    subscription_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    plan_name TEXT NOT NULL CHECK (plan_name IN ('starter', 'growth', 'enterprise')),
    billing_interval TEXT NOT NULL CHECK (billing_interval IN ('monthly', 'annual')),
    status TEXT NOT NULL CHECK (status IN ('active', 'trialing', 'past_due', 'canceled')),
    mrr_cents INTEGER NOT NULL CHECK (mrr_cents >= 0),
    seats INTEGER NOT NULL CHECK (seats > 0),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
);

CREATE TABLE invoices (
    invoice_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    subscription_id INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL CHECK (status IN ('paid', 'open', 'void', 'uncollectible')),
    issued_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    paid_at TEXT,
    FOREIGN KEY (customer_id) REFERENCES customers (customer_id),
    FOREIGN KEY (subscription_id) REFERENCES subscriptions (subscription_id)
);

CREATE TABLE product_events (
    event_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    user_email TEXT NOT NULL,
    event_name TEXT NOT NULL,
    duration_ms INTEGER,
    metadata_json TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
);

CREATE INDEX idx_subscriptions_customer_id ON subscriptions (customer_id);
CREATE INDEX idx_subscriptions_status ON subscriptions (status);
CREATE INDEX idx_invoices_customer_id ON invoices (customer_id);
CREATE INDEX idx_invoices_status_issued_at ON invoices (status, issued_at);
CREATE INDEX idx_product_events_customer_occurred ON product_events (customer_id, occurred_at);
"""


def _add_months(dt: date, months: int) -> date:
    month_idx = (dt.month - 1) + months
    year = dt.year + month_idx // 12
    month = month_idx % 12 + 1
    day = min(dt.day, 28)
    return date(year, month, day)


def seed_database(db_path: Path = DEFAULT_DB_PATH, seed: int = 42) -> dict[str, int]:
    """Generate a fresh, deterministic demo SaaS SQLite database."""
    rng = random.Random(seed)
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)

        base_start = date(2025, 1, 1)
        reference_date = date(2026, 12, 1)

        # 1. Seed 40 customers
        channels = ["organic", "product_hunt", "outbound", "partner", "paid_search"]
        customer_rows: list[tuple[object, ...]] = []
        customer_meta: dict[int, dict[str, object]] = {}

        for cid in range(1, 41):
            prefix = COMPANY_PREFIXES[(cid - 1) % len(COMPANY_PREFIXES)]
            suffix = COMPANY_SUFFIXES[(cid - 1) // len(COMPANY_PREFIXES) + (cid % 3)]
            company = f"{prefix} {suffix}"
            if cid > 20:
                company = f"{prefix} {suffix} {cid}"
            slug = company.lower().replace(" ", "")
            email = f"billing@{slug}.example.com"
            country = rng.choice(COUNTRIES)
            # Leave a few industries NULL so data quality audits find realistic gaps
            industry = None if cid in (7, 19, 33) else rng.choice(INDUSTRIES)
            segment = rng.choices(SEGMENTS, weights=[50, 35, 15], k=1)[0]
            channel = rng.choice(channels)
            created_at = base_start + timedelta(days=rng.randint(0, 420))

            customer_rows.append(
                (cid, company, email, country, industry, segment, channel, created_at.isoformat())
            )
            customer_meta[cid] = {
                "slug": slug,
                "segment": segment,
                "created_at": created_at,
            }

        conn.executemany(
            """
            INSERT INTO customers (
                customer_id, company_name, email, country, industry,
                segment, acquisition_channel, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            customer_rows,
        )

        # 2. Seed subscriptions (one primary + occasional upgrades/re-subscriptions)
        subscription_rows: list[tuple[object, ...]] = []
        invoice_rows: list[tuple[object, ...]] = []
        sub_id = 1
        inv_id = 1

        for cid, meta in customer_meta.items():
            segment = str(meta["segment"])
            created_at = meta["created_at"]
            assert isinstance(created_at, date)

            if segment == "enterprise":
                plan = rng.choices(["growth", "enterprise"], weights=[25, 75], k=1)[0]
                interval = rng.choices(["monthly", "annual"], weights=[20, 80], k=1)[0]
                seats = rng.randint(25, 120)
            elif segment == "mid_market":
                plan = rng.choices(
                    ["starter", "growth", "enterprise"],
                    weights=[15, 70, 15],
                    k=1,
                )[0]
                interval = rng.choices(["monthly", "annual"], weights=[55, 45], k=1)[0]
                seats = rng.randint(8, 35)
            else:
                plan = rng.choices(["starter", "growth"], weights=[75, 25], k=1)[0]
                interval = rng.choices(["monthly", "annual"], weights=[80, 20], k=1)[0]
                seats = rng.randint(2, 10)

            started_at = created_at + timedelta(days=rng.randint(0, 7))
            status = rng.choices(
                ["active", "trialing", "past_due", "canceled"],
                weights=[62, 10, 8, 20],
                k=1,
            )[0]

            plan_price = PLANS[plan]["monthly_price_cents"]
            mrr_cents = (
                plan_price
                if interval == "monthly"
                else int(round(plan_price * PLANS[plan]["annual_multiplier"] / 12))
            )

            ended_at: date | None = None
            if status == "canceled":
                months_active = rng.randint(2, 7)
                ended_at = min(_add_months(started_at, months_active), reference_date)

            subscription_rows.append(
                (
                    sub_id,
                    cid,
                    plan,
                    interval,
                    status,
                    mrr_cents,
                    seats,
                    started_at.isoformat(),
                    ended_at.isoformat() if ended_at else None,
                )
            )

            # Generate invoices for this subscription
            billing_cursor = started_at
            end_limit = ended_at if ended_at else reference_date
            step_months = 12 if interval == "annual" else 1
            invoice_amount = mrr_cents * (12 if interval == "annual" else 1)

            while billing_cursor <= end_limit:
                due_at = billing_cursor + timedelta(days=14)
                is_trial_first = status == "trialing" and billing_cursor == started_at
                is_past_due_last = (
                    status == "past_due"
                    and _add_months(billing_cursor, step_months) > end_limit
                )
                if is_trial_first or is_past_due_last:
                    inv_status = "open"
                    paid_at = None
                else:
                    roll = rng.random()
                    if roll < 0.88:
                        inv_status = "paid"
                        paid_at = (billing_cursor + timedelta(days=rng.randint(0, 18))).isoformat()
                    elif roll < 0.94:
                        inv_status = "open"
                        paid_at = None
                    elif roll < 0.98:
                        inv_status = "void"
                        paid_at = None
                    else:
                        inv_status = "uncollectible"
                        paid_at = None

                invoice_rows.append(
                    (
                        inv_id,
                        cid,
                        sub_id,
                        invoice_amount,
                        "USD",
                        inv_status,
                        billing_cursor.isoformat(),
                        due_at.isoformat(),
                        paid_at,
                    )
                )
                inv_id += 1
                billing_cursor = _add_months(billing_cursor, step_months)

            sub_id += 1

            # Give every 4th customer an earlier canceled starter subscription (upgrade story)
            if cid % 4 == 0 and started_at > date(2025, 3, 1):
                prior_start = _add_months(started_at, -3)
                prior_end = started_at - timedelta(days=1)
                prior_mrr = PLANS["starter"]["monthly_price_cents"]
                subscription_rows.append(
                    (
                        sub_id,
                        cid,
                        "starter",
                        "monthly",
                        "canceled",
                        prior_mrr,
                        rng.randint(2, 6),
                        prior_start.isoformat(),
                        prior_end.isoformat(),
                    )
                )
                for m in range(3):
                    issued = _add_months(prior_start, m)
                    if issued >= started_at:
                        break
                    invoice_rows.append(
                        (
                            inv_id,
                            cid,
                            sub_id,
                            prior_mrr,
                            "USD",
                            "paid",
                            issued.isoformat(),
                            (issued + timedelta(days=14)).isoformat(),
                            (issued + timedelta(days=rng.randint(1, 7))).isoformat(),
                        )
                    )
                    inv_id += 1
                sub_id += 1

        conn.executemany(
            """
            INSERT INTO subscriptions (
                subscription_id, customer_id, plan_name, billing_interval,
                status, mrr_cents, seats, started_at, ended_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            subscription_rows,
        )
        conn.executemany(
            """
            INSERT INTO invoices (
                invoice_id, customer_id, subscription_id, amount_cents,
                currency, status, issued_at, due_at, paid_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            invoice_rows,
        )

        # 3. Seed 320 product events across customers
        event_rows: list[tuple[object, ...]] = []
        base_ts = datetime(2026, 6, 1, 8, 0, 0)
        for eid in range(1, 321):
            cid = rng.randint(1, 40)
            slug = str(customer_meta[cid]["slug"])
            user_num = rng.randint(1, 5)
            user_email = f"analyst{user_num}@{slug}.example.com"
            event_name = rng.choices(
                EVENT_TYPES,
                weights=[22, 30, 18, 12, 8, 4, 6],
                k=1,
            )[0]
            # Inject occasional latency spikes and NULL durations for realism
            if event_name == "query_executed":
                duration_ms: int | None = (
                    rng.randint(4500, 12000) if rng.random() < 0.05 else rng.randint(40, 1200)
                )
            elif event_name == "report_exported":
                duration_ms = rng.randint(150, 2800)
            else:
                duration_ms = None if rng.random() < 0.4 else rng.randint(20, 400)

            occurred_at = base_ts + timedelta(
                days=rng.randint(0, 180),
                hours=rng.randint(0, 23),
                minutes=rng.randint(0, 59),
            )
            metadata = json.dumps(
                {
                    "region": rng.choice(["us-east", "eu-west", "ap-southeast"]),
                    "source": rng.choice(["web", "api", "mcp"]),
                }
            )
            event_rows.append(
                (eid, cid, user_email, event_name, duration_ms, metadata, occurred_at.isoformat())
            )

        conn.executemany(
            """
            INSERT INTO product_events (
                event_id, customer_id, user_email, event_name,
                duration_ms, metadata_json, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            event_rows,
        )

        conn.commit()
        return {
            "customers": len(customer_rows),
            "subscriptions": len(subscription_rows),
            "invoices": len(invoice_rows),
            "product_events": len(event_rows),
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the demo SaaS SQLite database.")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Output SQLite database path (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    args = parser.parse_args()

    counts = seed_database(db_path=args.db_path, seed=args.seed)
    total = sum(counts.values())
    print(f"Seeded {args.db_path} ({total} total rows):")
    for table, count in counts.items():
        print(f"  - {table}: {count}")


if __name__ == "__main__":
    main()
