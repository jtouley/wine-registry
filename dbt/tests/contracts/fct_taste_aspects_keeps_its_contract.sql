-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT aspect_id FROM {{ ref('fct_taste_aspects') }} WHERE aspect_id IS NOT NULL GROUP BY aspect_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'aspect_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE aspect_id IS NULL) as broken_rows
union all
select 'remark_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE remark_id IS NULL) as broken_rows
union all
select 'remark_id_exists_in_raw_taste_remarks' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE remark_id IS NOT NULL AND remark_id NOT IN (SELECT remark_id FROM {{ ref('raw_taste_remarks') }} WHERE remark_id IS NOT NULL)) as broken_rows
union all
select 'noted_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE noted_at IS NULL) as broken_rows
union all
select 'words_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE words IS NULL) as broken_rows
union all
select 'said_before_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE said_before IS NULL) as broken_rows
union all
select 'said_by_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE said_by NOT IN ('another_assistant', 'another_person')) as broken_rows
union all
select 'is_own_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE is_own IS NULL) as broken_rows
union all
select 'kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE kind IS NULL) as broken_rows
union all
select 'kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE kind NOT IN ('opinion', 'request', 'choice', 'refusal')) as broken_rows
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
select 'aspect_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE aspect_kind IS NULL) as broken_rows
union all
select 'aspect_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE aspect_kind NOT IN ('whole', 'axis', 'word', 'grape', 'place', 'style', 'occasion', 'dish', 'other')) as broken_rows
union all
select 'amount_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE amount NOT IN ('a_lot', 'a_little')) as broken_rows
union all
select 'feeling_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE feeling IS NULL) as broken_rows
union all
select 'feeling_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE feeling NOT IN ('liked', 'disliked', 'let_down', 'mixed', 'unsure')) as broken_rows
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
select 'is_faulty_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_taste_aspects') }} WHERE is_faulty IS NULL) as broken_rows
union all
select 'wines_on_record' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM (SELECT unnest(wine_ids) AS wine_id FROM {{ ref('fct_taste_aspects') }}) WHERE wine_id NOT IN (SELECT wine_id FROM {{ ref('raw_wine_records') }})) AS q(n)) as broken_rows
)
where broken_rows > 0
