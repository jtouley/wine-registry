-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT finding_id FROM {{ ref('mart_wine_descriptions') }} WHERE finding_id IS NOT NULL GROUP BY finding_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'finding_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE finding_id IS NULL) as broken_rows
union all
select 'wine_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE wine_name IS NULL) as broken_rows
union all
select 'taste_words_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE taste_words IS NULL) as broken_rows
union all
select 'url_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE url IS NULL) as broken_rows
union all
select 'publisher_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE publisher IS NULL) as broken_rows
union all
select 'publisher_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE publisher_kind IS NULL) as broken_rows
union all
select 'publisher_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE publisher_kind NOT IN ('producer', 'other')) as broken_rows
union all
select 'read_on_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_descriptions') }} WHERE read_on IS NULL) as broken_rows
)
where broken_rows > 0
