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
select 'noted_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE noted_at IS NULL) as broken_rows
union all
select 'said_on_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE said_on IS NULL) as broken_rows
union all
select 'words_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE words IS NULL) as broken_rows
union all
select 'part_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE part IS NULL) as broken_rows
union all
select 'part_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE part < 1) as broken_rows
union all
select 'position_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE position IS NULL) as broken_rows
union all
select 'position_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE position < 1) as broken_rows
union all
select 'habit_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE habit IS NULL) as broken_rows
union all
select 'habit_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE habit NOT IN ('within', 'only', 'never', 'except', 'usually', 'seldom', 'comes_and_goes', 'stays')) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE colour NOT IN ('red', 'white', 'rose', 'orange')) as broken_rows
union all
select 'taken_back_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE taken_back IS NULL) as broken_rows
union all
select 'a_kind_of_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE coalesce(place, grape, colour, is_sparkling::VARCHAR, not_known) IS NULL OR trim(not_known) = '' OR trim(words) = '' OR trim(place) = '' OR trim(grape) = '' OR trim(said_by) = '' OR trim(to_confirm) = '') AS q(n)) as broken_rows
union all
select 'replaces_another' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE list_contains(replaces, statement_id)) AS q(n)) as broken_rows
union all
select 'a_limit_is_whole' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM (SELECT SUM(CASE WHEN habit = 'within' THEN 1 ELSE 0 END) AS scopes, SUM(CASE WHEN habit = 'except' THEN 1 ELSE 0 END) AS exceptions, SUM(CASE WHEN habit = 'only' THEN 1 ELSE 0 END) AS onlys, SUM(CASE WHEN habit = 'never' THEN 1 ELSE 0 END) AS nevers FROM {{ ref('raw_buying_habits') }} GROUP BY statement_id, part) AS p WHERE (scopes > 0 AND onlys + nevers = 0) OR (exceptions > 0 AND nevers = 0)) AS q(n)) as broken_rows
union all
select 'days_in_their_order' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_buying_habits') }} WHERE least(until, confirmed_on, taken_back_on) < said_on OR (confirmed_on IS NOT NULL AND to_confirm IS NOT NULL) OR taken_back <> (taken_back_on IS NOT NULL) OR (taken_back_words IS NOT NULL AND (NOT taken_back OR trim(taken_back_words) = ''))) AS q(n)) as broken_rows
)
where broken_rows > 0
