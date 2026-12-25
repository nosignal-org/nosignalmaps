-- Canonical DuckDB + SQLite3 compatible anti-cheat audit queries.
-- Executed directly against `receipts_parquet` (DuckDB read_parquet view or SQLite3 staging table).

-- @query: closed_loop_clusters
WITH seeder_totals AS (
    SELECT
        seeder_lid,
        SUM(credited_bytes) AS total_bytes,
        COUNT(DISTINCT downloader_lid) AS unique_downloaders,
        COUNT(DISTINCT asn_hmac) AS unique_asns
    FROM receipts_parquet
    GROUP BY seeder_lid
),
pair_totals AS (
    SELECT
        seeder_lid,
        downloader_lid,
        SUM(credited_bytes) AS pair_bytes
    FROM receipts_parquet
    GROUP BY seeder_lid, downloader_lid
),
top_downloader AS (
    SELECT
        seeder_lid,
        MAX(pair_bytes) AS max_downloader_bytes
    FROM pair_totals
    GROUP BY seeder_lid
),
reciprocal_pairs AS (
    SELECT DISTINCT p1.seeder_lid AS seeder_lid
    FROM pair_totals p1
    JOIN pair_totals p2
      ON p1.seeder_lid = p2.downloader_lid
     AND p1.downloader_lid = p2.seeder_lid
)
SELECT
    st.seeder_lid,
    st.total_bytes,
    st.unique_downloaders,
    st.unique_asns,
    td.max_downloader_bytes,
    ROUND(CAST(td.max_downloader_bytes AS DOUBLE) / NULLIF(st.total_bytes, 0), 4) AS top_downloader_share,
    CASE WHEN rp.seeder_lid IS NOT NULL THEN 1 ELSE 0 END AS has_reciprocal_pair
FROM seeder_totals st
JOIN top_downloader td ON td.seeder_lid = st.seeder_lid
LEFT JOIN reciprocal_pairs rp ON rp.seeder_lid = st.seeder_lid
WHERE st.total_bytes > 0
  AND (
      rp.seeder_lid IS NOT NULL
      OR st.unique_downloaders < 3
      OR (CAST(td.max_downloader_bytes AS DOUBLE) / st.total_bytes) > 0.60
  )
ORDER BY st.total_bytes DESC, st.seeder_lid ASC;

-- @query: pack_cap_violations
SELECT
    seeder_lid,
    downloader_lid,
    pack_blake3_root,
    SUM(verified_bytes) AS raw_verified_bytes,
    SUM(credited_bytes) AS total_credited_bytes,
    MAX(pack_size_bytes) AS pack_size_bytes
FROM receipts_parquet
GROUP BY seeder_lid, downloader_lid, pack_blake3_root
HAVING SUM(verified_bytes) > MAX(pack_size_bytes)
   OR SUM(credited_bytes) > MAX(pack_size_bytes)
ORDER BY raw_verified_bytes DESC, seeder_lid ASC;

-- @query: sybil_asn_bursts
SELECT
    asn_hmac,
    seeder_lid,
    COUNT(DISTINCT downloader_lid) AS distinct_downloaders,
    COUNT(*) AS receipt_count,
    SUM(credited_bytes) AS total_bytes,
    MIN(hour_epoch) AS min_hour_epoch,
    MAX(hour_epoch) AS max_hour_epoch
FROM receipts_parquet
GROUP BY asn_hmac, seeder_lid
HAVING COUNT(DISTINCT downloader_lid) >= 3
ORDER BY distinct_downloaders DESC, total_bytes DESC, asn_hmac ASC;
