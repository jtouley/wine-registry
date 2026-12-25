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
select 'said_by_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE said_by NOT IN ('another_assistant', 'another_person')) as broken_rows
union all
select 'replaces_exists_in_raw_taste_remarks' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE replaces IS NOT NULL AND replaces NOT IN (SELECT remark_id FROM {{ ref('raw_taste_remarks') }} WHERE remark_id IS NOT NULL)) as broken_rows
union all
select 'taken_back_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE taken_back IS NULL) as broken_rows
union all
select 'words_unless_taken_back' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE NOT taken_back AND trim(coalesce(words, '')) = '') AS q(n)) as broken_rows
union all
select 'about_says_what_it_names' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE (about_kind IS NULL) <> (len(coalesce(about, [])) = 0) OR trim(about_name) = '' OR trim(occasion) = '') AS q(n)) as broken_rows
union all
select 'about_what_is_on_record' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM (SELECT remark_id, about_kind, unnest(about) AS one FROM {{ ref('raw_taste_remarks') }}) AS a WHERE (about_kind = 'bottle' AND one NOT IN (SELECT bottle_id FROM {{ ref('raw_bottle_events') }})) OR (about_kind = 'wine' AND one NOT IN (SELECT wine_id FROM {{ ref('raw_wine_records') }})) OR trim(coalesce(one, '')) = '') AS q(n)) as broken_rows
union all
select 'said_by_somebody' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE (confirmed_on IS NOT NULL AND said_by IS NULL) OR (said_by IS NOT NULL AND len(coalesce(corrects, [])) > 0)) AS q(n)) as broken_rows
union all
select 'taken_back_on_a_day' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE (NOT taken_back AND coalesce(taken_back_on::VARCHAR, taken_back_words) IS NOT NULL) OR trim(taken_back_words) = '') AS q(n)) as broken_rows
union all
select 'any_vintage_of_a_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE any_vintage AND about_kind IS DISTINCT FROM 'wine') AS q(n)) as broken_rows
union all
select 'replaces_another' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_taste_remarks') }} WHERE replaces = remark_id OR list_contains(corrects, remark_id)) AS q(n)) as broken_rows
)
where broken_rows > 0
