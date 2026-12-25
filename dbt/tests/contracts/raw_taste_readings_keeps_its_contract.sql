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
select 'instructions_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE NOT regexp_matches(instructions, '^([0-9a-f]{12}|none)$')) as broken_rows
union all
select 'aspect_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind IS NULL) as broken_rows
union all
select 'aspect_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind NOT IN ('whole', 'axis', 'word', 'grape', 'place', 'style', 'occasion', 'dish', 'other', 'nothing')) as broken_rows
union all
select 'name_is_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE name_is NOT IN ('said', 'to_confirm', 'understood', 'confirmed')) as broken_rows
union all
select 'amount_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE amount NOT IN ('a_lot', 'a_little')) as broken_rows
union all
select 'feeling_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE feeling NOT IN ('liked', 'disliked', 'mixed', 'let_down', 'unsure')) as broken_rows
union all
select 'strength_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE strength NOT IN ('slight', 'plain', 'strong', 'favourite')) as broken_rows
union all
select 'sureness_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE sureness NOT IN ('clear', 'likely')) as broken_rows
union all
select 'an_aspect_is_complete' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE aspect_kind <> 'nothing' AND (feeling IS NULL OR strength IS NULL OR sureness IS NULL OR trim(coalesce(quote, '')) = '')) AS q(n)) as broken_rows
union all
select 'a_term_where_one_is_needed' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE (aspect_kind <> 'whole' AND (aspect_kind = 'nothing') <> (term IS NULL)) OR trim(term) = '') AS q(n)) as broken_rows
union all
select 'a_term_that_can_be' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE (aspect_kind = 'axis' AND term NOT IN ('acidity', 'minerality', 'body', 'tannin', 'oak_level', 'fruit_ripeness', 'aromatic_spice')) OR (aspect_kind = 'style' AND term NOT IN ('red', 'white', 'rose', 'orange', 'sparkling', 'dry', 'off_dry', 'sweet'))) AS q(n)) as broken_rows
union all
select 'only_a_name_is_heard' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE (heard IS NOT NULL AND aspect_kind NOT IN ('grape', 'place')) OR trim(heard) = '') AS q(n)) as broken_rows
union all
select 'a_name_says_how_it_is_known' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE (aspect_kind IN ('grape', 'place')) <> (name_is IS NOT NULL) OR (name_is <> 'said' AND heard IS NULL)) AS q(n)) as broken_rows
union all
select 'an_amount_where_there_is_one' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE CASE WHEN than IS NULL THEN amount IS NOT NULL AND aspect_kind NOT IN ('axis', 'word', 'style', 'other') ELSE amount IS NULL OR trim(than) = '' END) AS q(n)) as broken_rows
union all
select 'no_feeling_against_itself' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE feeling = 'disliked' AND (strength = 'favourite' OR (aspect_kind = 'whole' AND than IS NOT NULL AND amount = 'a_lot'))) AS q(n)) as broken_rows
union all
select 'let_down_by_a_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_readings') }} WHERE feeling = 'let_down' AND (aspect_kind NOT IN ('whole', 'other') OR than IS NOT NULL OR amount IS NOT NULL OR strength = 'favourite')) AS q(n)) as broken_rows
union all
select 'a_kind_of_wine_holds_together' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM (SELECT 1 FROM {{ ref('raw_taste_readings') }} WHERE part_of IS NOT NULL GROUP BY reading_id, part_of HAVING COUNT(*) < 2 OR COUNT(DISTINCT (feeling, strength, sureness)) > 1 OR bool_or(than IS NOT NULL OR aspect_kind NOT IN ('style', 'word', 'axis', 'grape', 'place', 'other')))) AS q(n)) as broken_rows
)
where broken_rows > 0
