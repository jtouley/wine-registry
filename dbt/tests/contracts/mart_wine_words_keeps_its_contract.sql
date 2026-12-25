-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT word FROM {{ ref('mart_wine_words') }} WHERE word IS NOT NULL GROUP BY word HAVING COUNT(*) > 1)) as broken_rows
union all
select 'word_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_words') }} WHERE word IS NULL) as broken_rows
union all
select 'producers_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_words') }} WHERE producers IS NULL) as broken_rows
union all
select 'producers_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_words') }} WHERE producers < 1) as broken_rows
union all
select 'wine_numbers_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_words') }} WHERE wine_numbers IS NULL) as broken_rows
)
where broken_rows > 0
