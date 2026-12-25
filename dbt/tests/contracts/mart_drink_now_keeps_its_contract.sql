-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT bottle_id FROM {{ ref('mart_drink_now') }} WHERE bottle_id IS NOT NULL GROUP BY bottle_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'bottle_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE bottle_id IS NULL) as broken_rows
union all
select 'bottle_id_exists_in_mart_cellar_current' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE bottle_id IS NOT NULL AND bottle_id NOT IN (SELECT bottle_id FROM {{ ref('mart_cellar_current') }} WHERE bottle_id IS NOT NULL)) as broken_rows
union all
select 'queue_position_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE queue_position IS NULL) as broken_rows
union all
select 'queue_position_unique' as rule, (SELECT COUNT(*) FROM (SELECT queue_position FROM {{ ref('mart_drink_now') }} WHERE queue_position IS NOT NULL GROUP BY queue_position HAVING COUNT(*) > 1)) as broken_rows
union all
select 'queue_position_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE queue_position < 1) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'display_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE display_name IS NULL) as broken_rows
union all
select 'urgency_tier_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE urgency_tier IS NULL) as broken_rows
union all
select 'urgency_tier_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE urgency_tier NOT IN ('DRINK_IMMEDIATELY', 'DRINK_WITHIN_A_YEAR', 'ENJOY_NOW', 'HOLD', 'UNKNOWN')) as broken_rows
union all
select 'window_source_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE window_source IS NULL) as broken_rows
union all
select 'storage_temp_c_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE storage_temp_c IS NULL) as broken_rows
union all
select 'storage_temp_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE storage_temp_basis IS NULL) as broken_rows
union all
select 'serve_temp_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE serve_temp_basis NOT IN ('stated', 'appellation', 'grape', 'label', 'colour')) as broken_rows
union all
select 'reason_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE reason IS NULL) as broken_rows
union all
select 'as_of_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE as_of IS NULL) as broken_rows
union all
select 'drink_by_says_whether_it_is_an_estimate' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_drink_now') }} WHERE (drink_by IS NULL) != (drink_by_is_estimate IS NULL)) AS q(n)) as broken_rows
)
where broken_rows > 0
