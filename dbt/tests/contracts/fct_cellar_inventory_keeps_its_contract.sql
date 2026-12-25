-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT event_id FROM {{ ref('fct_cellar_inventory') }} WHERE event_id IS NOT NULL GROUP BY event_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'event_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE event_id IS NULL) as broken_rows
union all
select 'bottle_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE bottle_id IS NULL) as broken_rows
union all
select 'event_seq_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE event_seq IS NULL) as broken_rows
union all
select 'event_seq_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE event_seq < 1) as broken_rows
union all
select 'event_type_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE event_type IS NULL) as broken_rows
union all
select 'event_type_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE event_type NOT IN ('acquired', 'moved', 'corrected', 'opened', 'consumed', 'gifted', 'flawed_premox')) as broken_rows
union all
select 'occurred_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE occurred_at IS NULL) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'photo_sha256_exists_in_raw_bottle_photos' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE photo_sha256 IS NOT NULL AND photo_sha256 NOT IN (SELECT photo_sha256 FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NOT NULL)) as broken_rows
union all
select 'storage_unit_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE storage_unit NOT IN ('upstairs_pantry_fridge', 'basement_fridge_1', 'basement_fridge_2', 'walk_in_cellar', 'kitchen_fridge')) as broken_rows
union all
select 'storage_temp_c_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE storage_temp_c IS NULL) as broken_rows
union all
select 'storage_temp_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE storage_temp_basis IS NULL) as broken_rows
union all
select 'storage_temp_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE storage_temp_basis NOT IN ('bottle', 'storage_unit', 'assumed')) as broken_rows
union all
select 'provenance_risk_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE provenance_risk NOT IN ('none', 'retail_warm_shelf')) as broken_rows
union all
select 'prior_status_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE prior_status NOT IN ('in_cellar', 'opened', 'consumed', 'gifted', 'flawed_premox')) as broken_rows
union all
select 'status_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE status IS NULL) as broken_rows
union all
select 'status_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE status NOT IN ('in_cellar', 'opened', 'consumed', 'gifted', 'flawed_premox')) as broken_rows
union all
select 'is_current_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE is_current IS NULL) as broken_rows
union all
select 'inventory_conservation' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE event_type IN ('opened', 'consumed', 'gifted', 'flawed_premox') AND COALESCE(prior_status, 'absent') NOT IN ('in_cellar', 'opened')) AS q(n)) as broken_rows
union all
select 'first_event_is_acquired' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} WHERE (event_seq = 1) <> (event_type = 'acquired')) AS q(n)) as broken_rows
union all
select 'one_current_row_per_bottle' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM (SELECT bottle_id FROM {{ ref('fct_cellar_inventory') }} GROUP BY bottle_id HAVING COUNT(*) FILTER (is_current) <> 1)) AS q(n)) as broken_rows
union all
select 'wine_is_known_or_queued' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} AS e WHERE e.is_current AND e.status IN ('in_cellar', 'opened') AND NOT EXISTS (SELECT 1 FROM {{ ref('dim_wines') }} AS w WHERE w.wine_id = e.wine_id) AND NOT EXISTS (SELECT 1 FROM {{ ref('mart_review_queue') }} AS q WHERE q.wine_id = e.wine_id AND q.kind = 'unmatched_appellation')) AS q(n)) as broken_rows
)
where broken_rows > 0
