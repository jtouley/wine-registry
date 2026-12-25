-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT record_id FROM {{ ref('raw_storage_units') }} WHERE record_id IS NOT NULL GROUP BY record_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'record_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE record_id IS NULL) as broken_rows
union all
select 'storage_unit_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE storage_unit IS NULL) as broken_rows
union all
select 'storage_unit_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE storage_unit NOT IN ('upstairs_pantry_fridge', 'basement_fridge_1', 'basement_fridge_2', 'walk_in_cellar', 'kitchen_fridge')) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'storage_name_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE NOT regexp_matches(storage_name, '^\S.{0,59}$')) as broken_rows
union all
select 'storage_temp_c_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE storage_temp_c < -5 OR storage_temp_c > 30) as broken_rows
union all
select 'says_something' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_storage_units') }} WHERE storage_name IS NULL AND storage_temp_c IS NULL) AS q(n)) as broken_rows
)
where broken_rows > 0
