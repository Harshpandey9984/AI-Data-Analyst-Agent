# Synthetic Test-Only Fixture

These tiny CSV files contain **100% synthetic, fabricated records** strictly for offline unit tests and CI.
They are **NOT** the real Olist Brazilian E-Commerce dataset and intentionally include:
- repeat buyers (`customer_unique_id` vs `customer_id`)
- multi-payment and multi-review orders (fan-out traps)
- duplicate `review_id` and duplicate `geolocation_zip_code_prefix`
- non-delivered orders and missing delivery dates
- Portuguese category names, an untranslated category, and a `NULL` category
- misspelled column names (`product_name_lenght`, `product_description_lenght`)
- indirect prompt-injection text inside a review comment and a product category/name
- multiline quoted CSV fields in `review_comment_message`
