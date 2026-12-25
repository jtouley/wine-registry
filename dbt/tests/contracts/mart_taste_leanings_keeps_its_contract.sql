-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT leaning_id FROM {{ ref('mart_taste_leanings') }} WHERE leaning_id IS NOT NULL GROUP BY leaning_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'leaning_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE leaning_id IS NULL) as broken_rows
union all
select 'about_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE about IS NULL) as broken_rows
union all
select 'about_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE about NOT IN ('axis', 'word', 'quality', 'grape', 'place', 'style', 'winery', 'wine')) as broken_rows
union all
select 'term_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE term IS NULL) as broken_rows
union all
select 'wine_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE wine_kind NOT IN ('red', 'white', 'other')) as broken_rows
union all
select 'lean_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE lean IS NULL) as broken_rows
union all
select 'lean_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE lean < -10 OR lean > 10) as broken_rows
union all
select 'said_for_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE said_for IS NULL) as broken_rows
union all
select 'said_for_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE said_for < 0) as broken_rows
union all
select 'said_against_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE said_against IS NULL) as broken_rows
union all
select 'said_against_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE said_against < 0) as broken_rows
union all
select 'inferred_for_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE inferred_for IS NULL) as broken_rows
union all
select 'inferred_for_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE inferred_for < 0) as broken_rows
union all
select 'inferred_against_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE inferred_against IS NULL) as broken_rows
union all
select 'inferred_against_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE inferred_against < 0) as broken_rows
union all
select 'weight_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE weight IS NULL) as broken_rows
union all
select 'weight_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE weight < 0) as broken_rows
union all
select 'speaks_for_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE speaks_for IS NULL) as broken_rows
union all
select 'speaks_against_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE speaks_against IS NULL) as broken_rows
union all
select 'is_for_a_kind_of_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE CASE WHEN about IN ('word', 'quality', 'style') THEN wine_kind IS NOT NULL ELSE about <> 'wine' AND wine_kind IS NULL END) AS q(n)) as broken_rows
union all
select 'lean_within_bounds' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_taste_leanings') }} WHERE about <> 'axis' AND abs(lean) > 1) AS q(n)) as broken_rows
)
where broken_rows > 0
