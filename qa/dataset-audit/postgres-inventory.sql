-- Run only against the isolated QA database. Raises on any attempted write.
\set ON_ERROR_STOP on
\pset pager off
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '45s';
SET LOCAL max_parallel_workers_per_gather = 0;

SELECT c.relname AS table_name, pg_table_size(c.oid) AS table_bytes,
       pg_indexes_size(c.oid) AS index_bytes, pg_total_relation_size(c.oid) AS total_bytes,
       s.n_live_tup AS estimated_live_rows, s.n_dead_tup, s.seq_scan, s.idx_scan,
       s.last_analyze, s.last_autoanalyze
FROM pg_class c JOIN pg_stat_all_tables s ON s.relid = c.oid
WHERE s.schemaname = 'drivee_data' ORDER BY c.relname;

SELECT 'shifts' AS source, count(*) AS rows, min(shift_start) AS first_time, max(shift_end) AS last_time,
       count(DISTINCT driver_id) AS drivers, count(DISTINCT shift_id) AS shifts, NULL::bigint AS orders
FROM drivee_data.shifts
UNION ALL SELECT 'orders', count(*), min(created_ts), max(created_ts), NULL, NULL, count(DISTINCT order_id) FROM drivee_data.orders
UNION ALL SELECT 'bids', count(*), min(bid_ts), max(bid_ts), count(DISTINCT driver_id), count(DISTINCT shift_id), count(DISTINCT order_id) FROM drivee_data.bids
UNION ALL SELECT 'smart_notifications', count(*), min(sent_ts), max(sent_ts), count(DISTINCT driver_id), count(DISTINCT shift_id), count(DISTINCT order_id) FROM drivee_data.smart_notifications
UNION ALL SELECT 'zone_demand', count(*), min(slot_start), max(slot_start), NULL, NULL, NULL FROM drivee_data.zone_demand
UNION ALL SELECT 'zone_distances', count(*), NULL, NULL, NULL, NULL, NULL FROM drivee_data.zone_distances;

SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'drivee_data' ORDER BY 1, 2;
SELECT c.relname, conname, convalidated, pg_get_constraintdef(k.oid)
FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
WHERE k.connamespace = 'drivee_data'::regnamespace ORDER BY 1, 2;

SELECT name, setting, unit
FROM pg_settings
WHERE lower(name) IN ('server_version','timezone','work_mem','shared_buffers','effective_cache_size',
                      'max_connections','statement_timeout','lock_timeout','idle_in_transaction_session_timeout',
                      'track_io_timing','default_transaction_isolation','jit')
ORDER BY name;
SELECT temp_files, temp_bytes, blks_read, blks_hit FROM pg_stat_database WHERE datname=current_database();

SELECT count(*) FILTER (WHERE shift_end < shift_start) AS negative_duration,
       count(*) FILTER (WHERE rides = 0) AS without_rides,
       count(*) FILTER (WHERE shift_start::date <> shift_end::date) AS cross_midnight,
       count(*) FILTER (WHERE shift_end - shift_start > interval '8 hours') AS longer_than_8h,
       max(shift_end-shift_start) AS max_duration
FROM drivee_data.shifts;

SELECT count(*) FILTER (WHERE passenger_price <= 0) AS nonpositive_price,
       count(*) FILTER (WHERE recommended_price IS NULL OR recommended_price <= 0) AS invalid_recommendation,
       count(*) FILTER (WHERE trip_duration_s <= 0) AS nonpositive_trip_duration,
       count(*) FILTER (WHERE cancel_ts < created_ts) AS cancellation_before_creation,
       count(*) FILTER (WHERE from_zone = 'other' OR to_zone = 'other') AS other_zone
FROM drivee_data.orders;

SELECT count(*) FILTER (WHERE s.shift_id IS NULL) AS missing_shift,
       count(*) FILTER (WHERE o.order_id IS NULL) AS missing_order,
       count(*) FILTER (WHERE n.driver_id <> s.driver_id) AS wrong_driver,
       count(*) FILTER (WHERE n.sent_ts < s.shift_start) AS before_shift,
       count(*) FILTER (WHERE n.sent_ts >= s.shift_end) AS after_shift,
       count(*) FILTER (WHERE n.sent_ts < o.created_ts) AS before_order,
       count(*) FILTER (WHERE n.reaction_ts < n.sent_ts) AS reaction_before_send,
       count(*) FILTER (WHERE n.pickup_m < 0 OR n.price <= 0) AS invalid_distance_or_price
FROM drivee_data.smart_notifications n
LEFT JOIN drivee_data.shifts s USING (shift_id)
LEFT JOIN drivee_data.orders o USING (order_id);

SELECT count(*) FILTER (WHERE s.shift_id IS NULL) AS missing_shift,
       count(*) FILTER (WHERE o.order_id IS NULL) AS missing_order,
       count(*) FILTER (WHERE b.driver_id <> s.driver_id) AS wrong_driver,
       count(*) FILTER (WHERE b.bid_ts < s.shift_start OR b.bid_ts >= s.shift_end) AS outside_shift,
       count(*) FILTER (WHERE b.bid_ts < o.created_ts) AS before_order,
       count(*) FILTER (WHERE b.accept_ts < b.bid_ts OR b.done_ts < b.accept_ts) AS invalid_sequence,
       count(*) FILTER (WHERE b.pickup_m < 0 OR b.bid_price <= 0) AS invalid_distance_or_price
FROM drivee_data.bids b LEFT JOIN drivee_data.shifts s USING (shift_id)
LEFT JOIN drivee_data.orders o USING (order_id);

SELECT count(*) AS non_diagonal_zero_distance
FROM drivee_data.zone_distances WHERE zone_a <> zone_b AND distance_km <= 0;

WITH candidates AS (
    (SELECT 'short' AS kind, shift_id FROM drivee_data.shifts
       WHERE shift_end > shift_start AND rides > 0 ORDER BY shift_end-shift_start, shift_id LIMIT 1)
    UNION ALL
    (SELECT 'medium', shift_id FROM drivee_data.shifts
       WHERE shift_end-shift_start >= interval '4 hours' AND rides >= 4
       ORDER BY shift_end-shift_start, shift_id LIMIT 1)
    UNION ALL
    (SELECT 'longest', shift_id FROM drivee_data.shifts ORDER BY shift_end-shift_start DESC, shift_id LIMIT 1)
    UNION ALL
    (SELECT 'most_smart_notifications', shift_id FROM drivee_data.smart_notifications
       GROUP BY shift_id ORDER BY count(*) DESC, shift_id LIMIT 1)
    UNION ALL
    (SELECT 'most_bid_orders', shift_id FROM drivee_data.bids
       GROUP BY shift_id ORDER BY count(DISTINCT order_id) DESC, shift_id LIMIT 1)
    UNION ALL
    (SELECT 'no_rides', shift_id FROM drivee_data.shifts
       WHERE rides = 0 AND shift_end-shift_start > interval '15 minutes' ORDER BY shift_id LIMIT 1)
    UNION ALL
    (SELECT 'after_midnight', shift_id FROM drivee_data.shifts
       WHERE shift_start::date < shift_end::date AND shift_end::time > time '00:00:00'
         AND shift_end-shift_start < interval '10 minute' ORDER BY shift_id LIMIT 1)
)
SELECT kind, s.shift_id, s.shift_start, s.shift_end, s.rides FROM candidates c JOIN drivee_data.shifts s USING (shift_id);
ROLLBACK;
