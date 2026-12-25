-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT wine_number FROM {{ ref('mart_wine_names') }} WHERE wine_number IS NOT NULL GROUP BY wine_number HAVING COUNT(*) > 1)) as broken_rows
union all
select 'wine_number_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE wine_number IS NULL) as broken_rows
union all
select 'producer_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE producer IS NULL) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE colour NOT IN ('white', 'red', 'rose', 'orange')) as broken_rows
union all
select 'grape_ids_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE grape_ids IS NULL) as broken_rows
union all
select 'vintages_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE vintages IS NULL) as broken_rows
union all
select 'producer_words_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE producer_words IS NULL) as broken_rows
union all
select 'name_words_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE name_words IS NULL) as broken_rows
union all
select 'other_words_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE other_words IS NULL) as broken_rows
union all
select 'reference_ids_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_names') }} WHERE reference_ids IS NULL) as broken_rows
union all
select 'every_reference_wine_with_a_producer_once' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT abs((SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE producer IS NOT NULL) - (SELECT COALESCE(SUM(len(reference_ids)), 0) FROM {{ ref('mart_wine_names') }}))) AS q(n)) as broken_rows
)
where broken_rows > 0
