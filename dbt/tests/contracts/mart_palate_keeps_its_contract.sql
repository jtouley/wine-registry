-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT wine_kind FROM {{ ref('mart_palate') }} WHERE wine_kind IS NOT NULL GROUP BY wine_kind HAVING COUNT(*) > 1)) as broken_rows
union all
select 'wine_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE wine_kind IS NULL) as broken_rows
union all
select 'wine_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE wine_kind NOT IN ('red', 'white', 'other')) as broken_rows
union all
select 'aspects_used_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE aspects_used IS NULL) as broken_rows
union all
select 'aspects_used_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE aspects_used < 1) as broken_rows
union all
select 'known_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE known IS NULL) as broken_rows
union all
select 'known_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE known < 0 OR known > 1) as broken_rows
union all
select 'lean_vector_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE lean_vector IS NULL) as broken_rows
union all
select 'average_vector_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE average_vector IS NULL) as broken_rows
union all
select 'spread_vector_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE spread_vector IS NULL) as broken_rows
union all
select 'as_of_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE as_of IS NULL) as broken_rows
)
where broken_rows > 0
