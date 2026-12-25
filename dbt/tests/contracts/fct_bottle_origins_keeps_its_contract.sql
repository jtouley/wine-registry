-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT bottle_id FROM {{ ref('fct_bottle_origins') }} WHERE bottle_id IS NOT NULL GROUP BY bottle_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'bottle_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE bottle_id IS NULL) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'display_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE display_name IS NULL) as broken_rows
union all
select 'came_by_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE came_by IS NULL) as broken_rows
union all
select 'came_by_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE came_by NOT IN ('subscription', 'gift', 'to_try', 'chosen', 'bought_again', 'unknown')) as broken_rows
union all
select 'said_of_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE said_of IS NULL) as broken_rows
union all
select 'said_of_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE said_of NOT IN ('bottle', 'wine', 'winery')) as broken_rows
union all
select 'words_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE words IS NULL) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_bottle_origins') }} WHERE recorded_at IS NULL) as broken_rows
)
where broken_rows > 0
