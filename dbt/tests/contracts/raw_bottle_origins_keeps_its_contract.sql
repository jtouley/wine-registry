-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT origin_id FROM {{ ref('raw_bottle_origins') }} WHERE origin_id IS NOT NULL GROUP BY origin_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'origin_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE origin_id IS NULL) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'about_kind_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE about_kind IS NULL) as broken_rows
union all
select 'about_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE about_kind NOT IN ('bottle', 'wine', 'winery')) as broken_rows
union all
select 'about_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE about IS NULL) as broken_rows
union all
select 'came_by_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE came_by IS NULL) as broken_rows
union all
select 'came_by_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE came_by NOT IN ('subscription', 'gift', 'to_try', 'chosen', 'bought_again', 'unknown')) as broken_rows
union all
select 'taken_back_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE taken_back IS NULL) as broken_rows
union all
select 'words_unless_taken_back' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE NOT taken_back AND trim(coalesce(words, '')) = '') AS q(n)) as broken_rows
union all
select 'about_what_is_on_record' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_bottle_origins') }} WHERE (about_kind = 'bottle' AND about NOT IN (SELECT bottle_id FROM {{ ref('raw_bottle_events') }})) OR (about_kind = 'wine' AND about NOT IN (SELECT wine_id FROM {{ ref('raw_wine_records') }})) OR trim(about) = '') AS q(n)) as broken_rows
)
where broken_rows > 0
