"""Deterministic MySQL e-commerce database generator (`seed_db.py`).

Role in project:
    Builds and optionally loads the reproducible 6-table `ecommerce_agent` MySQL
    database (`sql/init_ecommerce.sql`, 12,226 rows anchored at 2026-11-28 18:00:00)
    used as the ground-truth sandbox across all agent phases, human-in-the-loop
    mutation tests, and the 20-question evaluation benchmark.
"""

from __future__ import annotations

import argparse
import os
import random
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

REFERENCE_NOW = datetime(2026, 11, 28, 18, 0, 0)
PRICE_UPDATE_DATE = datetime(2026, 7, 1, 0, 0, 0)
DEAD_STOCK_CUTOFF = datetime(2026, 9, 15, 0, 0, 0)
BFCM_START = datetime(2026, 11, 20, 0, 0, 0)

DB_NAME = "ecommerce_agent"
DEFAULT_SQL_PATH = Path(__file__).resolve().parent / "sql" / "init_ecommerce.sql"

MYSQL_DDL = f"""-- E-Commerce SQL Agent Database (MySQL 8.0+ / MariaDB)
-- Reference timestamp for time-relative queries: 2026-11-28 18:00:00

CREATE DATABASE IF NOT EXISTS `{DB_NAME}`
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE `{DB_NAME}`;

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

DROP TABLE IF EXISTS `refunds`;
DROP TABLE IF EXISTS `order_items`;
DROP TABLE IF EXISTS `orders`;
DROP TABLE IF EXISTS `coupons`;
DROP TABLE IF EXISTS `products`;
DROP TABLE IF EXISTS `customers`;

SET FOREIGN_KEY_CHECKS = 1;

CREATE TABLE `customers` (
    `id` INT NOT NULL,
    `email` VARCHAR(190) NOT NULL,
    `full_name` VARCHAR(120) NOT NULL,
    `city` VARCHAR(80) NOT NULL,
    `country` VARCHAR(80) NOT NULL,
    `acquisition_channel` ENUM(
        'organic_search', 'paid_social', 'email',
        'influencer', 'direct', 'referral'
    ) NOT NULL,
    `created_at` DATETIME NOT NULL,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_customers_email` (`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE `products` (
    `id` INT NOT NULL,
    `sku` VARCHAR(40) NOT NULL,
    `title` VARCHAR(160) NOT NULL,
    `category` ENUM(
        'Electronics', 'Home & Kitchen', 'Apparel',
        'Fitness', 'Beauty & Personal Care', 'Accessories'
    ) NOT NULL,
    `unit_cost` DECIMAL(10, 2) NOT NULL,
    `list_price` DECIMAL(10, 2) NOT NULL,
    `stock_qty` INT NOT NULL,
    `reorder_point` INT NOT NULL,
    `is_active` TINYINT(1) NOT NULL DEFAULT 1,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_products_sku` (`sku`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE `coupons` (
    `code` VARCHAR(40) NOT NULL,
    `discount_type` ENUM('percentage', 'fixed_amount') NOT NULL,
    `discount_value` DECIMAL(10, 2) NOT NULL,
    `min_order_subtotal` DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    `valid_from` DATETIME NOT NULL,
    `valid_until` DATETIME NOT NULL,
    `is_active` TINYINT(1) NOT NULL DEFAULT 1,
    PRIMARY KEY (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE `orders` (
    `id` INT NOT NULL,
    `customer_id` INT NOT NULL,
    `order_status` ENUM('pending', 'paid', 'shipped', 'delivered', 'cancelled') NOT NULL,
    `coupon_code` VARCHAR(40) NULL,
    `subtotal` DECIMAL(10, 2) NOT NULL,
    `discount_amount` DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    `shipping_fee` DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    `total_amount` DECIMAL(10, 2) NOT NULL,
    `payment_method` ENUM('credit_card', 'paypal', 'apple_pay', 'bank_transfer') NOT NULL,
    `created_at` DATETIME NOT NULL,
    PRIMARY KEY (`id`),
    KEY `idx_orders_customer_id` (`customer_id`),
    KEY `idx_orders_status_created` (`order_status`, `created_at`),
    KEY `idx_orders_created_at` (`created_at`),
    KEY `idx_orders_coupon_code` (`coupon_code`),
    CONSTRAINT `fk_orders_customer` FOREIGN KEY (`customer_id`) REFERENCES `customers` (`id`),
    CONSTRAINT `fk_orders_coupon` FOREIGN KEY (`coupon_code`) REFERENCES `coupons` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE `order_items` (
    `id` INT NOT NULL,
    `order_id` INT NOT NULL,
    `product_id` INT NOT NULL,
    `quantity` INT NOT NULL,
    `unit_price` DECIMAL(10, 2) NOT NULL,
    `unit_cost` DECIMAL(10, 2) NOT NULL,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_order_items_order_product` (`order_id`, `product_id`),
    KEY `idx_order_items_product_id` (`product_id`),
    CONSTRAINT `fk_order_items_order` FOREIGN KEY (`order_id`) REFERENCES `orders` (`id`) ON DELETE CASCADE,
    CONSTRAINT `fk_order_items_product` FOREIGN KEY (`product_id`) REFERENCES `products` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE `refunds` (
    `id` INT NOT NULL,
    `order_id` INT NOT NULL,
    `order_item_id` INT NOT NULL,
    `refunded_qty` INT NOT NULL,
    `refund_amount` DECIMAL(10, 2) NOT NULL,
    `reason` ENUM(
        'wrong_size', 'defective', 'damaged_in_transit',
        'not_as_described', 'changed_mind', 'late_delivery'
    ) NOT NULL,
    `status` ENUM('processed', 'pending_inspection', 'rejected') NOT NULL,
    `created_at` DATETIME NOT NULL,
    PRIMARY KEY (`id`),
    KEY `idx_refunds_order_id` (`order_id`),
    KEY `idx_refunds_item_id` (`order_item_id`),
    KEY `idx_refunds_status` (`status`),
    CONSTRAINT `fk_refunds_order` FOREIGN KEY (`order_id`) REFERENCES `orders` (`id`) ON DELETE CASCADE,
    CONSTRAINT `fk_refunds_item` FOREIGN KEY (`order_item_id`) REFERENCES `order_items` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
"""

PRODUCT_CATALOG: list[tuple[str, str, str, float, float, int, int, int, str]] = [
    ("ELEC-ANC-001", "Wireless ANC Headphones", "Electronics", 58.00, 149.00, 4, 20, 1, "bestseller_low_stock"),
    ("ELEC-KBD-002", "Compact Mechanical Keyboard", "Electronics", 42.00, 109.00, 38, 15, 1, "bestseller"),
    ("ELEC-GAN-003", "65W USB-C GaN Fast Charger", "Electronics", 14.50, 39.00, 0, 30, 1, "bestseller_low_stock"),
    ("ELEC-MSE-004", "Ergonomic Vertical Mouse", "Electronics", 19.00, 54.00, 44, 15, 1, "normal"),
    ("ELEC-SSD-005", "Portable NVMe SSD 1TB", "Electronics", 52.00, 119.00, 29, 15, 1, "normal"),
    ("ELEC-LMP-006", "Adaptive LED Desk Lamp", "Electronics", 21.00, 59.00, 51, 12, 1, "normal"),
    ("ELEC-SPK-007", "Pocket Bluetooth Speaker", "Electronics", 24.00, 65.00, 33, 15, 1, "defective_prone"),
    ("ELEC-CAM-008", "4K Auto-Focus Webcam", "Electronics", 39.00, 99.00, 22, 12, 1, "normal"),
    ("HOME-KTL-009", "Gooseneck Pour-Over Kettle", "Home & Kitchen", 26.00, 74.00, 6, 20, 1, "bestseller_low_stock"),
    ("HOME-SKL-010", "Seasoned Cast Iron Skillet 10in", "Home & Kitchen", 18.00, 52.00, 62, 20, 1, "bestseller"),
    ("HOME-CRM-011", "Stoneware Dinnerware Set", "Home & Kitchen", 46.00, 128.00, 19, 10, 1, "normal"),
    ("HOME-TMB-012", "Insulated Travel Tumbler 24oz", "Home & Kitchen", 9.50, 29.00, 7, 25, 1, "bestseller_low_stock"),
    ("HOME-BRD-013", "End-Grain Bamboo Cutting Board", "Home & Kitchen", 15.00, 44.00, 48, 15, 1, "normal"),
    ("HOME-CBR-014", "Borosilicate Cold Brew Carafe", "Home & Kitchen", 13.00, 38.00, 35, 15, 1, "normal"),
    ("HOME-SCL-015", "Precision Espresso Scale", "Home & Kitchen", 16.50, 48.00, 41, 15, 1, "normal"),
    ("HOME-LNN-016", "Woven Linen Table Runner", "Home & Kitchen", 14.00, 42.00, 112, 10, 1, "dead_stock"),
    ("APPR-MRN-017", "Merino Wool Crewneck Sweater", "Apparel", 34.00, 95.00, 28, 15, 1, "bestseller"),
    ("APPR-OVR-018", "Relaxed Linen Overshirt", "Apparel", 27.00, 78.00, 34, 15, 1, "normal"),
    ("APPR-CHN-019", "Stretch Everyday Chino Pants", "Apparel", 25.00, 72.00, 40, 15, 1, "normal"),
    ("APPR-HOD-020", "Heavyweight Loopback Hoodie", "Apparel", 29.00, 84.00, 3, 20, 1, "bestseller_low_stock"),
    ("APPR-SHR-021", "Lightweight Lined Running Shorts", "Apparel", 15.50, 46.00, 55, 20, 1, "normal"),
    ("APPR-JKT-022", "Packable Rain Shell Jacket", "Apparel", 38.00, 110.00, 26, 12, 1, "normal"),
    ("APPR-BNE-023", "Ribbed Cashmere Blend Beanie", "Apparel", 14.00, 42.00, 47, 15, 1, "normal"),
    ("APPR-CHR-024", "Organic Duck Canvas Chore Coat", "Apparel", 44.00, 125.00, 18, 10, 1, "normal"),
    ("FITN-YGA-025", "Natural Cork Non-Slip Yoga Mat", "Fitness", 23.00, 68.00, 52, 20, 1, "bestseller"),
    ("FITN-KTB-026", "Powder-Coated Kettlebell 16kg", "Fitness", 28.00, 79.00, 24, 12, 1, "normal"),
    ("FITN-BND-027", "Fabric Resistance Band Kit", "Fitness", 8.50, 28.00, 73, 25, 1, "bestseller"),
    ("FITN-RLR-028", "High-Density Recovery Roller", "Fitness", 11.00, 34.00, 46, 15, 1, "normal"),
    ("FITN-SHK-029", "Stainless Protein Shaker 28oz", "Fitness", 8.00, 26.00, 64, 20, 1, "normal"),
    ("FITN-JMP-030", "Ball-Bearing Speed Jump Rope", "Fitness", 7.50, 24.00, 58, 20, 1, "normal"),
    ("FITN-STR-031", "Padded Cotton Lifting Straps", "Fitness", 6.00, 19.00, 0, 15, 0, "discontinued"),
    ("FITN-TMR-032", "Magnetic Pocket Gym Interval Timer", "Fitness", 17.00, 49.00, 94, 10, 1, "dead_stock"),
    ("BEAU-VIT-033", "15% Vitamin C Brightening Serum", "Beauty & Personal Care", 11.50, 38.00, 0, 25, 1, "bestseller_low_stock"),
    ("BEAU-CLN-034", "Ceramide Gentle Hydrating Cleanser", "Beauty & Personal Care", 8.00, 26.00, 67, 25, 1, "bestseller"),
    ("BEAU-SPF-035", "Sheer Mineral Sunscreen SPF 50", "Beauty & Personal Care", 9.50, 32.00, 53, 20, 1, "normal"),
    ("BEAU-OIL-036", "Rosemary Mint Scalp Treatment Oil", "Beauty & Personal Care", 7.50, 25.00, 49, 20, 1, "normal"),
    ("BEAU-BLM-037", "Shea & Oat Repair Hand Balm", "Beauty & Personal Care", 5.50, 18.00, 81, 20, 1, "normal"),
    ("BEAU-TBR-038", "Rechargeable Sonic Toothbrush", "Beauty & Personal Care", 22.00, 64.00, 31, 15, 1, "normal"),
    ("BEAU-MSK-039", "Charcoal Clay Clarifying Mask", "Beauty & Personal Care", 8.50, 27.00, 0, 15, 0, "discontinued"),
    ("BEAU-MST-040", "Lavender Chamomile Pillow Mist", "Beauty & Personal Care", 6.50, 22.00, 42, 15, 1, "normal"),
    ("ACCS-CRD-041", "Full-Grain Leather Slim Cardholder", "Accessories", 13.00, 45.00, 59, 20, 1, "bestseller"),
    ("ACCS-BAG-042", "Waxed Canvas Weekender Duffel", "Accessories", 48.00, 139.00, 21, 10, 1, "normal"),
    ("ACCS-SUN-043", "Polarized Acetate Sunglasses", "Accessories", 24.00, 76.00, 36, 15, 1, "normal"),
    ("ACCS-PSP-044", "RFID Leather Passport Folio", "Accessories", 16.00, 52.00, 88, 10, 1, "dead_stock"),
    ("ACCS-PCH-045", "Recycled Ripstop Tech Organizer", "Accessories", 12.50, 39.00, 45, 15, 1, "normal"),
    ("ACCS-SCK-046", "Cushioned Merino Crew Socks 3-Pack", "Accessories", 10.50, 34.00, 68, 20, 1, "normal"),
    ("ACCS-KEY-047", "Solid Brass Screw Key Carabiner", "Accessories", 9.00, 29.00, 105, 10, 1, "dead_stock"),
    ("ACCS-SLV-048", "Merino Felt 14in Laptop Sleeve", "Accessories", 15.00, 48.00, 0, 10, 0, "discontinued"),
]

COUPONS: list[tuple[str, str, float, float, str, str, int]] = [
    ("WELCOME10", "percentage", 10.0, 40.0, "2025-11-01 00:00:00", "2026-12-31 23:59:59", 1),
    ("VIP20", "percentage", 20.0, 150.0, "2025-11-01 00:00:00", "2026-12-31 23:59:59", 1),
    ("SAVE15", "fixed_amount", 15.0, 85.0, "2026-01-01 00:00:00", "2026-12-31 23:59:59", 1),
    ("SPRING10", "percentage", 10.0, 50.0, "2026-03-01 00:00:00", "2026-04-30 23:59:59", 0),
    ("EXPIRED50", "fixed_amount", 50.0, 120.0, "2026-04-01 00:00:00", "2026-05-31 23:59:59", 1),
    ("SUMMER15", "percentage", 15.0, 60.0, "2026-06-01 00:00:00", "2026-08-31 23:59:59", 1),
    ("INFLUENCER15", "percentage", 15.0, 50.0, "2026-02-01 00:00:00", "2026-12-31 23:59:59", 1),
    ("LOYALTY25", "fixed_amount", 25.0, 130.0, "2025-11-01 00:00:00", "2026-12-31 23:59:59", 1),
    ("FREESHIP", "fixed_amount", 0.0, 35.0, "2025-11-01 00:00:00", "2026-12-31 23:59:59", 1),
    ("FLASH40", "percentage", 40.0, 80.0, "2026-10-01 00:00:00", "2026-12-15 23:59:59", 1),
    ("BFCM25", "percentage", 25.0, 100.0, "2026-11-20 00:00:00", "2026-11-30 23:59:59", 1),
    ("CLEARANCE30", "percentage", 30.0, 70.0, "2026-09-01 00:00:00", "2026-09-30 23:59:59", 0),
]

LOCATIONS: list[tuple[str, str, int]] = [
    ("New York", "United States", 18),
    ("Austin", "United States", 11),
    ("Chicago", "United States", 12),
    ("Seattle", "United States", 10),
    ("San Francisco", "United States", 10),
    ("Boston", "United States", 8),
    ("Denver", "United States", 7),
    ("Miami", "United States", 7),
    ("Toronto", "Canada", 9),
    ("Vancouver", "Canada", 6),
    ("London", "United Kingdom", 11),
    ("Manchester", "United Kingdom", 5),
    ("Paris", "France", 8),
    ("Lyon", "France", 4),
    ("Berlin", "Germany", 8),
    ("Munich", "Germany", 5),
]

FIRST_NAMES = [
    "Liam", "Noah", "Olivia", "Emma", "Sophia", "Lucas", "Mason", "Mia",
    "Ethan", "Chloe", "Nora", "Amira", "Youssef", "Sana", "Karim", "Leila",
    "Clara", "Hugo", "Mateo", "Elena", "Hannah", "Julian", "Zoe", "Caleb",
    "Maya", "Owen", "Aria", "Leo", "Camille", "Felix", "Nina", "Samir",
]

LAST_NAMES = [
    "Bennett", "Morgan", "Patel", "Chen", "Kim", "Reyes", "Dubois", "Moreau",
    "Weber", "Fischer", "Haddad", "Mansour", "Brooks", "Hayes", "Turner", "Foster",
    "Sullivan", "Wallace", "Keller", "Silva", "Novak", "Ferreira", "Mercier", "Bauer",
    "Vance", "Griffin", "Coleman", "Laurent", "Garcia", "Rossi", "Shah", "Lin",
]

CHANNELS = ["organic_search", "paid_social", "email", "influencer", "direct", "referral"]
CHANNEL_WEIGHTS = [30, 24, 16, 12, 11, 7]

PAYMENT_METHODS = ["credit_card", "paypal", "apple_pay", "bank_transfer"]
PAYMENT_WEIGHTS = [54, 21, 19, 6]


def _fmt(dt: datetime) -> str:
    """Format a Python `datetime` as a MySQL `DATETIME` literal string."""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse(ts: str) -> datetime:
    """Parse a `YYYY-MM-DD HH:MM:SS` timestamp string back into a `datetime`."""
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")


def _sql_val(val: object, is_decimal: bool = False) -> str:
    """Serialize a single Python value into a properly escaped MySQL SQL literal."""
    if val is None:
        return "NULL"
    if is_decimal and isinstance(val, (int, float)):
        return f"{val:.2f}"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return f"{val:.2f}"
    escaped = str(val).replace("\\", "\\\\").replace("'", "''")
    return f"'{escaped}'"


def _write_batches(
    fh,
    table: str,
    cols: list[str],
    rows: list[tuple],
    decimal_indices: set[int],
    batch_size: int = 500,
) -> None:
    """Write multi-row batched `INSERT INTO` statements for one table to `fh`."""
    col_sql = ", ".join(f"`{c}`" for c in cols)
    fh.write(f"\n-- `{table}` ({len(rows)} rows)\n")
    for idx in range(0, len(rows), batch_size):
        chunk = rows[idx : idx + batch_size]
        vals_sql = ",\n  ".join(
            "(" + ", ".join(_sql_val(v, i in decimal_indices) for i, v in enumerate(row)) + ")"
            for row in chunk
        )
        fh.write(f"INSERT INTO `{table}` ({col_sql}) VALUES\n  {vals_sql};\n")


def generate_mysql_sql(sql_path: Path = DEFAULT_SQL_PATH, seed: int = 42) -> tuple[Path, dict[str, int]]:
    """Generate the complete `init_ecommerce.sql` DDL and seeded dataset deterministically."""
    rng = random.Random(seed)
    sql_path.parent.mkdir(parents=True, exist_ok=True)

    loc_choices = [(c, country) for c, country, _ in LOCATIONS]
    loc_weights = [w for _, _, w in LOCATIONS]

    customers_rows: list[tuple] = []
    customer_signup: dict[int, datetime] = {}
    for cid in range(1, 501):
        fname = rng.choice(FIRST_NAMES)
        lname = rng.choice(LAST_NAMES)
        email = f"{fname.lower()}.{lname.lower()}{cid}@example.com"
        city, country = rng.choices(loc_choices, weights=loc_weights, k=1)[0]
        channel = rng.choices(CHANNELS, weights=CHANNEL_WEIGHTS, k=1)[0]
        days_offset = int(rng.betavariate(1.4, 2.0) * 415)
        signup_dt = datetime(2025, 10, 1, 9, 0, 0) + timedelta(
            days=days_offset,
            hours=rng.randint(0, 13),
            minutes=rng.randint(0, 59),
        )
        if signup_dt > datetime(2026, 11, 20, 23, 0, 0):
            signup_dt = datetime(2026, 11, 20, 12, 0, 0)
        customer_signup[cid] = signup_dt
        customers_rows.append((cid, email, f"{fname} {lname}", city, country, channel, _fmt(signup_dt)))

    products_rows = [
        (idx, sku, title, cat, ucost, lprice, sqty, rpoint, active)
        for idx, (sku, title, cat, ucost, lprice, sqty, rpoint, active, _role) in enumerate(
            PRODUCT_CATALOG, start=1
        )
    ]
    product_meta = {
        idx: {"category": cat, "unit_cost": ucost, "list_price": lprice, "role": role}
        for idx, (_sku, _title, cat, ucost, lprice, _sqty, _rpoint, _active, role) in enumerate(
            PRODUCT_CATALOG, start=1
        )
    }
    coupon_meta = {
        code: {"type": dtype, "value": dval, "min_sub": min_sub, "from": _parse(vfrom), "until": _parse(vuntil)}
        for code, dtype, dval, min_sub, vfrom, vuntil, _active in COUPONS
    }

    active_buyers = list(range(1, 463))
    buyer_weights = [6.5 if cid <= 35 else (2.5 if cid <= 160 else 1.0) for cid in active_buyers]
    month_schedule = [
        (2025, 11, 310), (2025, 12, 340), (2026, 1, 210), (2026, 2, 195),
        (2026, 3, 225), (2026, 4, 235), (2026, 5, 250), (2026, 6, 255),
        (2026, 7, 265), (2026, 8, 270), (2026, 9, 280), (2026, 10, 325),
        (2026, 11, 340),
    ]

    raw_order_timestamps: list[datetime] = []
    for yr, mo, count in month_schedule:
        max_day = 28 if (yr == 2026 and mo == 11) else (30 if mo in (4, 6, 9, 11) else (28 if mo == 2 else 31))
        for _ in range(count):
            day = rng.randint(20, 28) if (yr == 2026 and mo == 11 and rng.random() < 0.35) else rng.randint(1, max_day)
            max_hour = 17 if (yr == 2026 and mo == 11 and day == 28) else 23
            raw_order_timestamps.append(
                datetime(yr, mo, day, rng.randint(0, max_hour), rng.randint(0, 59), rng.randint(0, 59))
            )
    raw_order_timestamps.sort()

    orders_rows: list[tuple] = []
    order_items_rows: list[tuple] = []
    fulfilled_items: list[tuple] = []
    next_item_id = 1
    customer_country = {r[0]: r[4] for r in customers_rows}

    for oid, order_dt in enumerate(raw_order_timestamps, start=1):
        elig_idx = [i for i, cid in enumerate(active_buyers) if customer_signup[cid] <= order_dt]
        cid = rng.choices([active_buyers[i] for i in elig_idx], weights=[buyer_weights[i] for i in elig_idx], k=1)[0] if elig_idx else 1

        prod_ids, prod_weights = [], []
        for pid, pm in product_meta.items():
            role = pm["role"]
            if (role == "discontinued" and order_dt >= datetime(2026, 6, 1)) or (role == "dead_stock" and order_dt >= DEAD_STOCK_CUTOFF):
                continue
            w = 4.2 if role in ("bestseller", "bestseller_low_stock") else (2.4 if role == "defective_prone" else (0.5 if role == "dead_stock" else (0.8 if role == "discontinued" else 1.6)))
            prod_ids.append(pid)
            prod_weights.append(w)

        num_items = rng.choices([1, 2, 3, 4, 5], weights=[32, 34, 20, 10, 4], k=1)[0]
        chosen_pids: list[int] = []
        while len(chosen_pids) < num_items:
            pick = rng.choices(prod_ids, weights=prod_weights, k=1)[0]
            if pick not in chosen_pids:
                chosen_pids.append(pick)

        subtotal = 0.0
        cur_items: list[tuple] = []
        for pid in chosen_pids:
            pm = product_meta[pid]
            qty = rng.choices([1, 2, 3, 4], weights=[68, 22, 7, 3], k=1)[0]
            uprice = round(pm["list_price"] * 0.90, 2) if order_dt < PRICE_UPDATE_DATE else (
                round(pm["list_price"] * 0.92, 2) if (BFCM_START <= order_dt <= REFERENCE_NOW and pm["role"] in ("bestseller", "bestseller_low_stock")) else pm["list_price"]
            )
            ucost = round(pm["unit_cost"] * 0.95, 2) if order_dt < PRICE_UPDATE_DATE else pm["unit_cost"]
            subtotal = round(subtotal + qty * uprice, 2)
            cur_items.append((next_item_id, oid, pid, qty, uprice, ucost))
            next_item_id += 1

        age_hours = (REFERENCE_NOW - order_dt).total_seconds() / 3600.0
        r_st = rng.random()
        if age_hours <= 48:
            status = "pending" if r_st < 0.24 else ("paid" if r_st < 0.68 else ("shipped" if r_st < 0.88 else ("delivered" if r_st < 0.92 else "cancelled")))
        elif age_hours <= 14 * 24:
            status = "pending" if r_st < 0.06 else ("paid" if r_st < 0.20 else ("shipped" if r_st < 0.55 else ("delivered" if r_st < 0.89 else "cancelled")))
        else:
            status = "pending" if (order_dt >= datetime(2026, 10, 15) and r_st < 0.035) else ("delivered" if r_st < 0.88 else "cancelled")

        coupon_code = None
        discount_amount = 0.0
        if rng.random() < 0.28:
            valid_codes = [c for c, cm in coupon_meta.items() if cm["from"] <= order_dt <= cm["until"] and subtotal >= cm["min_sub"]]
            if valid_codes:
                c_w = [4.0 if c == "BFCM25" else (2.5 if c == "FLASH40" else 1.0) for c in valid_codes]
                coupon_code = rng.choices(valid_codes, weights=c_w, k=1)[0]
                cm = coupon_meta[coupon_code]
                discount_amount = round(subtotal * (cm["value"] / 100.0), 2) if cm["type"] == "percentage" else round(min(cm["value"], subtotal), 2)

        net_merch = round(subtotal - discount_amount, 2)
        shipping_fee = 0.0 if (coupon_code == "FREESHIP" or net_merch >= 100.0) else (7.99 if customer_country[cid] == "United States" else 14.99)
        total_amount = round(net_merch + shipping_fee, 2)
        pay_method = rng.choices(PAYMENT_METHODS, weights=PAYMENT_WEIGHTS, k=1)[0]

        orders_rows.append((oid, cid, status, coupon_code, subtotal, discount_amount, shipping_fee, total_amount, pay_method, _fmt(order_dt)))
        order_items_rows.extend(cur_items)
        if status in ("paid", "shipped", "delivered"):
            for item_id, _oid, pid, qty, uprice, _ucost in cur_items:
                fulfilled_items.append((item_id, oid, qty, uprice, product_meta[pid]["category"], product_meta[pid]["role"], order_dt))

    disc_ratio_map = {r[0]: (r[5] / r[4] if r[4] > 0 else 0.0) for r in orders_rows}
    refunds_rows: list[tuple] = []
    next_ref_id = 1
    for item_id, oid, qty, uprice, category, role, order_dt in fulfilled_items:
        if (REFERENCE_NOW - order_dt).total_seconds() < 48 * 3600:
            continue
        prob = 0.27 if role == "defective_prone" else (0.12 if category == "Apparel" else (0.065 if category == "Electronics" else 0.045))
        if rng.random() < prob:
            ref_qty = 1 if qty == 1 else rng.choices([1, qty], weights=[40, 60], k=1)[0]
            ref_amt = round(max(1.00, ref_qty * uprice * (1.0 - disc_ratio_map[oid])), 2)
            if role == "defective_prone":
                reason = rng.choices(["defective", "not_as_described", "changed_mind"], weights=[78, 12, 10], k=1)[0]
            elif category == "Apparel":
                reason = rng.choices(["wrong_size", "changed_mind", "not_as_described", "defective"], weights=[62, 22, 10, 6], k=1)[0]
            else:
                reason = rng.choices(["changed_mind", "damaged_in_transit", "defective", "late_delivery", "not_as_described", "wrong_size"], weights=[30, 22, 18, 14, 12, 4], k=1)[0]
            max_delay = int(min(21 * 24, (REFERENCE_NOW - order_dt).total_seconds() // 3600))
            ref_dt = min(REFERENCE_NOW - timedelta(hours=2), order_dt + timedelta(hours=rng.randint(36, max(37, max_delay)), minutes=rng.randint(0, 59)))
            age_d = (REFERENCE_NOW - ref_dt).total_seconds() / 86400.0
            r_stat = rng.choices(["processed", "pending_inspection", "rejected"], weights=[45, 45, 10] if age_d < 7 else [84, 4, 12], k=1)[0]
            refunds_rows.append((next_ref_id, oid, item_id, ref_qty, ref_amt, reason, r_stat, _fmt(ref_dt)))
            next_ref_id += 1

    with sql_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(MYSQL_DDL)
        fh.write("\nSTART TRANSACTION;\n")
        _write_batches(fh, "customers", ["id", "email", "full_name", "city", "country", "acquisition_channel", "created_at"], customers_rows, set())
        _write_batches(fh, "products", ["id", "sku", "title", "category", "unit_cost", "list_price", "stock_qty", "reorder_point", "is_active"], products_rows, {4, 5})
        _write_batches(fh, "coupons", ["code", "discount_type", "discount_value", "min_order_subtotal", "valid_from", "valid_until", "is_active"], COUPONS, {2, 3})
        _write_batches(fh, "orders", ["id", "customer_id", "order_status", "coupon_code", "subtotal", "discount_amount", "shipping_fee", "total_amount", "payment_method", "created_at"], orders_rows, {4, 5, 6, 7})
        _write_batches(fh, "order_items", ["id", "order_id", "product_id", "quantity", "unit_price", "unit_cost"], order_items_rows, {4, 5})
        _write_batches(fh, "refunds", ["id", "order_id", "order_item_id", "refunded_qty", "refund_amount", "reason", "status", "created_at"], refunds_rows, {4})
        fh.write("\nCOMMIT;\n")

    counts = {
        "customers": len(customers_rows),
        "products": len(products_rows),
        "coupons": len(COUPONS),
        "orders": len(orders_rows),
        "order_items": len(order_items_rows),
        "refunds": len(refunds_rows),
    }
    return sql_path, counts


def _load_env_file(env_path: Path) -> dict[str, str]:
    """Read key-value pairs from `.env` without requiring third-party packages."""
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def apply_to_mysql(sql_path: Path) -> None:
    """Import `sql_path` directly into the local MySQL 8.0 instance using `.env`."""
    env_vars = _load_env_file(Path(__file__).resolve().parent / ".env")
    host = env_vars.get("MYSQL_HOST") or os.environ.get("MYSQL_HOST", "127.0.0.1")
    port = env_vars.get("MYSQL_PORT") or os.environ.get("MYSQL_PORT", "3306")
    user = env_vars.get("MYSQL_USER") or os.environ.get("MYSQL_USER", "root")
    password = env_vars.get("MYSQL_PASSWORD") or os.environ.get("MYSQL_PASSWORD", "")

    mysql_bin = Path(r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe")
    if not mysql_bin.exists():
        mysql_bin = Path("mysql")

    child_env = os.environ.copy()
    if password:
        child_env["MYSQL_PWD"] = password

    source_cmd = f"SOURCE {sql_path.resolve().as_posix()}; SHOW TABLES FROM `{DB_NAME}`;"
    subprocess.run(
        [str(mysql_bin), "-h", host, "-P", str(port), "-u", user, "-e", source_cmd],
        env=child_env,
        check=True,
    )


def main() -> None:
    """CLI entry point to regenerate `sql/init_ecommerce.sql` and optionally load MySQL."""
    parser = argparse.ArgumentParser(description="Generate (and optionally load) the MySQL e-commerce DB.")
    parser.add_argument("--apply", action="store_true", help="Import directly into local MySQL using .env")
    args = parser.parse_args()

    out, row_counts = generate_mysql_sql()
    print(f"Generated {out} ({out.stat().st_size / 1024:.1f} KB)")
    for tbl, cnt in row_counts.items():
        print(f"  {tbl:<14}: {cnt:>6,}")
    print(f"  {'TOTAL':<14}: {sum(row_counts.values()):>6,}")

    if args.apply:
        apply_to_mysql(out)
        print(f"\nSuccessfully loaded `{DB_NAME}` into MySQL ({out.name}).")


if __name__ == "__main__":
    main()
