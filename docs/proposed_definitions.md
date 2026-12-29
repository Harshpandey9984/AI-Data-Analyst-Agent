# Proposed Semantic Layer & Metric Definitions (Awaiting Approval)

> Drafted strictly from measured facts in [data_quality.md](file:///c:/Users/hp755/Downloads/AI%20Data%20Analyst%20Agent/docs/data_quality.md).
> **Please review and approve (or request edits) before these are written to `app/semantic/business.yaml` in Phase 7.**

## Data Coverage

- Raw purchase timestamps: **`2016-09-04 21:15:19`** to **`2018-10-17 17:30:18`**
- Missing month: **`2016-11`** (0 orders)
- Sparse / incomplete boundary months (<100 orders): **`2016-09`** (4), **`2016-12`** (1), **`2018-09`** (16), **`2018-10`** (4)
- Complete consecutive monthly window for trends & forecasting: **`2017-01` through `2018-08`** (20 months)

## Proposed Core Metrics

| Metric | Proposed Formula | Grain | Default Filter | Caveats |
|---|---|---|---|---|
| **Revenue (GMV / Paid)** | `SUM(payment_value)` from `raw.olist_order_payments` pre-aggregated by `order_id` | Order | `order_status = 'delivered'` | `payment_value` includes freight; pre-aggregate payments before joining items/reviews (naive `orders × items × payments` inflates by `1.2686×`). `1` order has no payment row. Alternate reading: item sales `SUM(price)` excludes freight (`13.59M` vs `16.01M` total). |
| **Order Count** | `COUNT(DISTINCT o.order_id)` | Order | State explicitly: all statuses (`99,441`) vs `delivered` (`96,478`) | Always state filter in assumptions; `625` canceled orders exist (`6` have delivery dates!). |
| **Average Order Value (AOV)** | `SUM(order_payment_value) / COUNT(DISTINCT order_id)` where `order_payment_value` is pre-aggregated per `order_id` | Order | `order_status = 'delivered'` | Do **not** compute `AVG(payment_value)` on raw rows because `2,961` orders have multiple payment rows (max `29`). |
| **Unique Customers** | `COUNT(DISTINCT c.customer_unique_id)` | Person | `order_status = 'delivered'` (unless "all orders" requested) | **Never** use `customer_id` (`99,441` distinct = 1 per order) — real unique customers = `96,096` (`2,997` repeat buyers). |
| **Delivery Days** | `AVG(EXTRACT(EPOCH FROM (order_delivered_customer_date - order_purchase_timestamp)) / 86400.0)` | Delivered order | `order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL` | `8` delivered orders lack `order_delivered_customer_date`; `0` orders have negative delivery duration. |
| **Late Delivery Rate** | `100.0 * COUNT(*) FILTER (WHERE order_delivered_customer_date > order_estimated_delivery_date) / COUNT(*)` | Delivered order | `order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL AND order_estimated_delivery_date IS NOT NULL` | Compares actual customer delivery timestamp to estimated date (`DATE` vs `TIMESTAMP` boundary: clarify if day-level truncation is desired). |
| **Review Score** | Per-order `AVG(review_score)` first, then average across orders | Order (or review row if stated) | None (state whether `delivered` only) | `547` orders have >1 review row (max `3`); `789` duplicate `review_id` values exist. Review text is **untrusted data**. |

## Approved Join Paths & Fan-Out Traps

- `olist_orders.customer_id = olist_customers.customer_id` (**1:1**, safe)
- `olist_orders.order_id = olist_order_items.order_id` (**1:N** — `775` orders have 0 items)
- `olist_orders.order_id = olist_order_payments.order_id` (**1:N** — up to `29` rows/order; pre-aggregate to `order_id` before joining items or reviews!)
- `olist_orders.order_id = olist_order_reviews.order_id` (**1:N** — up to `3` rows/order; pre-aggregate to `order_id` before joining items or payments!)
- `olist_order_items.product_id = olist_products.product_id` (**N:1**, safe)
- `olist_order_items.seller_id = olist_sellers.seller_id` (**N:1**, safe)
- `olist_products.product_category_name = product_category_name_translation.product_category_name` (**N:1**, `LEFT JOIN` — `610` products have `NULL` category, `2` Portuguese categories lack translation: `portateis_cozinha_e_preparadores_de_alimentos`, `pc_gamer`)
- **Geolocation trap:** `raw.olist_geolocation` has `1,000,163` rows across `19,015` distinct zip prefixes (avg `52.60` rows/zip, max `1,146`). **Never** join directly without aggregating to `geolocation_zip_code_prefix` first.

## Ambiguous Terms Requiring Clarification

- **"best" / "top"**: Ask which metric ranks items/sellers/categories (revenue, order count, units sold, review score, delivery speed) and how many (`N`).
- **"performance"**: Ask which KPIs matter (revenue, orders, AOV, late delivery rate, review score) and whether to compare periods.
- **"recent"**: Clarify exact window, reminding user the dataset ends **`2018-10-17`** (last complete month: **`2018-08`**).
- **"revenue"** (when unstated whether freight included): Note assumption (`payment_value` incl. freight vs `price` excl. freight).
