-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT remark_id FROM {{ ref('raw_taste_remarks') }} WHERE remark_id IS NOT NULL GROUP BY remark_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'remark_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE remark_id IS NULL) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE kind IS NULL) as broken_rows
union all
select 'kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE kind NOT IN ('opinion', 'request', 'choice', 'refusal')) as broken_rows
union all
select 'about_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE about_kind NOT IN ('bottle', 'wine', 'winery')) as broken_rows
union all
select 'meant_for_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE meant_for IS NULL) as broken_rows
union all
select 'meant_for_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE meant_for NOT IN ('themselves', 'someone_else', 'dish')) as broken_rows
union all
select 'taken_back_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE taken_back IS NULL) as broken_rows
union all
select 'words_unless_taken_back' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE NOT taken_back AND trim(coalesce(words, '')) = '') AS q(n)) as broken_rows
union all
select 'about_says_what_it_names' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE (about_kind IS NULL) <> (len(coalesce(about, [])) = 0)) AS q(n)) as broken_rows
union all
select 'replaces_another' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE replaces = remark_id) AS q(n)) as broken_rows
)
where broken_rows > 0
