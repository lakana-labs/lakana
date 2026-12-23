/* lakana
description: What each shop sold in each month from April 2022 to March 2026; generated for the example.
grain: One row per shop and month.
key: [shop_id, month]
columns:
  month: The first day of the month.
  sales: What the shop sold in that month, in euros.
*/
SELECT
  'S-' || lpad(CAST(shop AS VARCHAR), 2, '0') AS shop_id,
  CAST(DATE '2022-04-01' + to_months(CAST(n AS INTEGER)) AS DATE) AS month,
  CAST(
    round((5000 + 400 * shop + 25 * n) * (1 + 0.2 * sin(n * pi() / 6)) + (shop * 37 + n * 53) % 170)
    AS DOUBLE
  ) AS sales
FROM range(1, 21) AS shops(shop), range(0, 48) AS months(n)
