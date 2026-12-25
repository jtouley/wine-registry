-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT event_id FROM {{ ref('raw_bottle_events') }} WHERE event_id IS NOT NULL GROUP BY event_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'event_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE event_id IS NULL) as broken_rows
union all
select 'bottle_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE bottle_id IS NULL) as broken_rows
union all
select 'bottle_id_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE NOT regexp_matches(bottle_id, '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')) as broken_rows
union all
select 'event_type_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE event_type IS NULL) as broken_rows
union all
select 'event_type_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE event_type NOT IN ('acquired', 'moved', 'corrected', 'opened', 'consumed', 'gifted', 'corked', 'flawed_premox', 'flawed_other', 'entered_by_mistake', 'ordered', 'cancelled', 'arrived_broken')) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'order_id_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE NOT regexp_matches(order_id, '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')) as broken_rows
union all
select 'photo_sha256_exists_in_raw_bottle_photos' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE photo_sha256 IS NOT NULL AND photo_sha256 NOT IN (SELECT photo_sha256 FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NOT NULL)) as broken_rows
union all
select 'photo_label_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE photo_label < 1) as broken_rows
union all
select 'storage_unit_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE storage_unit NOT IN ('upstairs_pantry_fridge', 'basement_fridge_1', 'basement_fridge_2', 'walk_in_cellar', 'kitchen_fridge')) as broken_rows
union all
select 'storage_temp_c_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE storage_temp_c < -5 OR storage_temp_c > 40) as broken_rows
union all
select 'purchase_price_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE purchase_price_usd < 0) as broken_rows
union all
select 'shipping_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE shipping_usd < 0) as broken_rows
union all
select 'duties_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE duties_usd < 0) as broken_rows
union all
select 'expected_arrival_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE NOT regexp_matches(expected_arrival, '^[0-9]{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?$')) as broken_rows
union all
select 'provenance_risk_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE provenance_risk NOT IN ('none', 'retail_warm_shelf')) as broken_rows
union all
select 'acquired_names_its_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE event_type = 'acquired' AND wine_id IS NULL) AS q(n)) as broken_rows
union all
select 'ordered_names_its_wine_and_its_order' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE event_type = 'ordered' AND (wine_id IS NULL OR order_id IS NULL)) AS q(n)) as broken_rows
union all
select 'only_drinking_and_orders_have_no_date' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE occurred_at IS NULL AND (event_type IN ('moved', 'corrected', 'entered_by_mistake') OR (event_type = 'acquired' AND order_id IS NULL))) AS q(n)) as broken_rows
union all
select 'what_is_not_here_has_no_place_photo_or_note' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_bottle_events') }} WHERE event_type IN ('ordered', 'cancelled', 'arrived_broken') AND COALESCE(storage_unit, rack_slot, storage_temp_c::VARCHAR, photo_sha256, photo_label::VARCHAR, note) IS NOT NULL) AS q(n)) as broken_rows
)
where broken_rows > 0
