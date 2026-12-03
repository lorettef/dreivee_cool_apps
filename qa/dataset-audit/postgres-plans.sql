-- Run only against the isolated QA database. Shift IDs refer to synthetic data.
\set ON_ERROR_STOP on
\pset pager off
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '30s';
SET LOCAL max_parallel_workers_per_gather = 0;
SELECT driver_id AS plan_driver FROM drivee_data.shifts WHERE shift_id = 42662 \gset

\echo replay.archive_shift
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT shift_id, driver_id, shift_start, shift_end, rides, earnings
FROM drivee_data.shifts WHERE shift_id = 42662;

\echo replay.archive_slice smart notifications
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT sent_ts, order_id, pickup_m, price FROM drivee_data.smart_notifications
WHERE shift_id = 42662 AND sent_ts >= timestamp '2025-12-12 06:51:12'
  AND sent_ts < timestamp '2025-12-12 07:01:12'
ORDER BY sent_ts, order_id;

\echo replay.archive_slice order fetch with sample key array from notices
SELECT ARRAY(
  SELECT DISTINCT order_id FROM drivee_data.smart_notifications WHERE shift_id = 42662
    AND sent_ts >= timestamp '2025-12-12 06:51:12' AND sent_ts < timestamp '2025-12-12 07:01:12'
)::text AS preview_order_ids \gset
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT order_id, created_ts, from_zone, to_zone, passenger_price, recommended_price, trip_duration_s
FROM drivee_data.orders WHERE order_id = ANY(:'preview_order_ids'::int[]);

\echo history.driver_shifts
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT shift_id, shift_start, shift_end, rides, earnings FROM drivee_data.shifts
WHERE driver_id = :plan_driver AND shift_start >= timestamp '2025-12-01'
  AND shift_start < timestamp '2025-12-22'
ORDER BY shift_start DESC LIMIT 10;

\echo history.driver_earnings
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT count(*)::int AS shifts, coalesce(sum(rides),0)::int AS rides,
       coalesce(sum(earnings),0)::int AS earnings, count(*) FILTER (WHERE rides = 0)::int AS shifts_without_rides
FROM drivee_data.shifts
WHERE driver_id = :plan_driver AND shift_start >= timestamp '2025-12-01'
  AND shift_start < timestamp '2025-12-22';

\echo history.bid_stats
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT outcome, count(*)::int AS bids, round(avg(bid_price))::int AS avg_price
FROM drivee_data.bids WHERE driver_id = :plan_driver AND bid_ts >= timestamp '2025-12-01'
  AND bid_ts < timestamp '2025-12-22' GROUP BY outcome ORDER BY count(*) DESC LIMIT 10;

\echo history.driver_orders
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT o.order_id, o.created_ts, o.from_zone, o.to_zone, o.status, o.final_price
FROM drivee_data.bids b JOIN drivee_data.orders o USING (order_id)
WHERE b.driver_id = :plan_driver AND b.bid_ts >= timestamp '2025-12-01' AND b.bid_ts < timestamp '2025-12-22'
ORDER BY b.bid_ts DESC LIMIT 10;

\echo history.notification_stats
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT status, count(*)::int AS notifications FROM drivee_data.smart_notifications
WHERE driver_id = :plan_driver AND sent_ts >= timestamp '2025-12-01' AND sent_ts < timestamp '2025-12-22'
GROUP BY status ORDER BY count(*) DESC LIMIT 10;

\echo shift_summary.archived_idle
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT b.order_id, b.accept_ts, b.done_ts, o.cancel_ts
FROM drivee_data.bids b JOIN drivee_data.orders o USING (order_id)
WHERE b.driver_id = :plan_driver AND b.shift_id = 42662 AND b.accept_ts IS NOT NULL
  AND b.bid_ts >= timestamp '2025-12-12 06:51:12' AND b.bid_ts < timestamp '2025-12-12 19:59:45';

\echo history.zone_demand
EXPLAIN (ANALYZE, BUFFERS, SETTINGS)
SELECT count(*)::int AS slots, coalesce(sum(orders),0)::int AS orders, coalesce(sum(rides),0)::int AS rides
FROM drivee_data.zone_demand WHERE zone = '1' AND slot_start >= timestamp '2025-12-12 06:00:00'
  AND slot_start < timestamp '2025-12-12 07:00:00';

\echo before-start notices that can overlap the simulator
SELECT count(*) AS pre_shift_notifications,
       count(*) FILTER (WHERE n.sent_ts + interval '15 seconds' > s.shift_start) AS still_active_on_entry,
       count(DISTINCT s.shift_id) FILTER (WHERE n.sent_ts + interval '15 seconds' > s.shift_start) AS affected_shifts
FROM drivee_data.smart_notifications n JOIN drivee_data.shifts s USING (shift_id)
WHERE n.sent_ts < s.shift_start;
SELECT count(*) FILTER (WHERE recommended_price IS NULL) AS null_recommended,
       count(*) FILTER (WHERE recommended_price <= 0) AS nonpositive_recommended
FROM drivee_data.orders;

\echo coverage of archive idle calculation with the current replay bounds
WITH input_stats AS (
  SELECT s.shift_id, count(DISTINCT b.order_id) FILTER (WHERE b.done_ts IS NOT NULL) AS done,
         bool_or(coalesce(b.done_ts, o.cancel_ts) IS NULL
                 OR coalesce(b.done_ts, o.cancel_ts) < b.accept_ts) AS unknown_stop
  FROM drivee_data.shifts s JOIN drivee_data.bids b USING (shift_id)
  JOIN drivee_data.orders o USING (order_id)
  WHERE b.driver_id = s.driver_id AND b.accept_ts IS NOT NULL
    AND b.bid_ts >= s.shift_start AND b.bid_ts < s.shift_end
  GROUP BY s.shift_id
)
SELECT count(*) FILTER (WHERE coalesce(a.done,0) <> s.rides) AS ride_count_mismatch,
       count(*) FILTER (WHERE coalesce(a.done,0) = s.rides AND a.unknown_stop) AS matching_count_missing_stop,
       count(*) FILTER (WHERE coalesce(a.done,0) <> s.rides OR a.unknown_stop) AS no_idle_estimate
FROM drivee_data.shifts s LEFT JOIN input_stats a USING (shift_id);
ROLLBACK;
