-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT aspect_id FROM {{ ref('fct_taste_aspects') }} WHERE aspect_id IS NOT NULL GROUP BY aspect_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'aspect_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE aspect_id IS NULL) as broken_rows
union all
select 'remark_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE remark_id IS NULL) as broken_rows
union all
select 'said_on_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE said_on IS NULL) as broken_rows
union all
select 'kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE kind IS NULL) as broken_rows
union all
select 'kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE kind NOT IN ('opinion', 'request', 'choice', 'refusal')) as broken_rows
union all
select 'words_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE words IS NULL) as broken_rows
union all
select 'meant_for_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE meant_for IS NULL) as broken_rows
union all
select 'meant_for_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE meant_for NOT IN ('themselves', 'someone_else', 'dish')) as broken_rows
union all
select 'about_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE about_kind NOT IN ('bottle', 'wine', 'winery')) as broken_rows
union all
select 'wineries_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE wineries IS NULL) as broken_rows
union all
select 'wine_ids_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE wine_ids IS NULL) as broken_rows
union all
select 'wine_kinds_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE wine_kinds IS NULL) as broken_rows
union all
select 'aspect_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE aspect_kind IS NULL) as broken_rows
union all
select 'aspect_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE aspect_kind NOT IN ('whole', 'axis', 'word', 'grape', 'place', 'style', 'occasion', 'dish', 'other')) as broken_rows
union all
select 'amount_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE amount NOT IN ('a_lot', 'a_little')) as broken_rows
union all
select 'feeling_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE feeling IS NULL) as broken_rows
union all
select 'feeling_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE feeling NOT IN ('liked', 'disliked', 'mixed', 'unsure')) as broken_rows
union all
select 'strength_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE strength IS NULL) as broken_rows
union all
select 'strength_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE strength NOT IN ('slight', 'plain', 'strong', 'favourite')) as broken_rows
union all
select 'sureness_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE sureness IS NULL) as broken_rows
union all
select 'sureness_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE sureness NOT IN ('clear', 'likely')) as broken_rows
union all
select 'quote_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE quote IS NULL) as broken_rows
union all
select 'is_earlier_favourite_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE is_earlier_favourite IS NULL) as broken_rows
union all
select 'direction_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE direction < -1 OR direction > 1) as broken_rows
union all
select 'weight_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE weight < 0) as broken_rows
union all
select 'a_direction_has_a_weight' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE (direction IS NULL) <> (weight IS NULL)) AS q(n)) as broken_rows
)
where broken_rows > 0
