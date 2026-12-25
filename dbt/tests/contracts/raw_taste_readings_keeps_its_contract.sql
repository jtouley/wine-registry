-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT aspect_id FROM {{ ref('raw_taste_readings') }} WHERE aspect_id IS NOT NULL GROUP BY aspect_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'aspect_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_id IS NULL) as broken_rows
union all
select 'reading_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE reading_id IS NULL) as broken_rows
union all
select 'remark_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE remark_id IS NULL) as broken_rows
union all
select 'remark_id_exists_in_raw_taste_remarks' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE remark_id IS NOT NULL AND remark_id NOT IN (SELECT remark_id FROM {{ ref('raw_taste_remarks') }} WHERE remark_id IS NOT NULL)) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'instructions_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE instructions IS NULL) as broken_rows
union all
select 'aspect_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind IS NULL) as broken_rows
union all
select 'aspect_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind NOT IN ('whole', 'axis', 'word', 'grape', 'place', 'style', 'occasion', 'dish', 'other', 'nothing')) as broken_rows
union all
select 'amount_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE amount NOT IN ('a_lot', 'a_little')) as broken_rows
union all
select 'feeling_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE feeling NOT IN ('liked', 'disliked', 'mixed', 'unsure')) as broken_rows
union all
select 'strength_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE strength NOT IN ('slight', 'plain', 'strong', 'favourite')) as broken_rows
union all
select 'sureness_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE sureness NOT IN ('clear', 'likely')) as broken_rows
union all
select 'an_aspect_is_complete' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind <> 'nothing' AND (feeling IS NULL OR strength IS NULL OR sureness IS NULL OR trim(coalesce(quote, '')) = '')) AS q(n)) as broken_rows
union all
select 'a_term_where_one_is_needed' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind <> 'whole' AND (aspect_kind = 'nothing') <> (term IS NULL)) AS q(n)) as broken_rows
union all
select 'only_a_name_is_heard' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE heard IS NOT NULL AND aspect_kind NOT IN ('grape', 'place')) AS q(n)) as broken_rows
union all
select 'an_amount_where_there_is_one' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE CASE WHEN than IS NULL THEN amount IS NOT NULL AND aspect_kind NOT IN ('axis', 'word', 'style', 'other') ELSE amount IS NULL END) AS q(n)) as broken_rows
)
where broken_rows > 0
