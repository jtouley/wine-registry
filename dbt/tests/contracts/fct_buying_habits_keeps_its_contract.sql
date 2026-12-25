-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT habit_id FROM {{ ref('fct_buying_habits') }} WHERE habit_id IS NOT NULL GROUP BY habit_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'habit_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE habit_id IS NULL) as broken_rows
union all
select 'statement_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE statement_id IS NULL) as broken_rows
union all
select 'said_on_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE said_on IS NULL) as broken_rows
union all
select 'words_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE words IS NULL) as broken_rows
union all
select 'part_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE part IS NULL) as broken_rows
union all
select 'position_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE position IS NULL) as broken_rows
union all
select 'habit_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE habit IS NULL) as broken_rows
union all
select 'habit_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_buying_habits') }} WHERE habit NOT IN ('within', 'only', 'never', 'except', 'usually', 'seldom', 'comes_and_goes', 'stays')) as broken_rows
)
where broken_rows > 0
