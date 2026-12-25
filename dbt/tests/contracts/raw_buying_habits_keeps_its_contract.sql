-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT habit_id FROM {{ ref('raw_buying_habits') }} WHERE habit_id IS NOT NULL GROUP BY habit_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'habit_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE habit_id IS NULL) as broken_rows
union all
select 'statement_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE statement_id IS NULL) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'said_on_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE said_on IS NULL) as broken_rows
union all
select 'words_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE words IS NULL) as broken_rows
union all
select 'habit_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE habit IS NULL) as broken_rows
union all
select 'habit_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE habit NOT IN ('only', 'never', 'usually', 'comes_and_goes', 'stays')) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE colour NOT IN ('red', 'white', 'rose', 'orange')) as broken_rows
union all
select 'taken_back_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE taken_back IS NULL) as broken_rows
union all
select 'a_kind_of_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE coalesce(place, grape, colour, is_sparkling::VARCHAR) IS NULL OR trim(words) = '' OR trim(place) = '' OR trim(grape) = '' OR trim(said_by) = '' OR trim(to_confirm) = '') AS q(n)) as broken_rows
union all
select 'replaces_another' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE replaces = statement_id) AS q(n)) as broken_rows
)
where broken_rows > 0
