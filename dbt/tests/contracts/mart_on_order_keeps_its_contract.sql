-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT bottle_id FROM {{ ref('mart_on_order') }} WHERE bottle_id IS NOT NULL GROUP BY bottle_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'bottle_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} WHERE bottle_id IS NULL) as broken_rows
union all
select 'order_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} WHERE order_id IS NULL) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'display_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} WHERE display_name IS NULL) as broken_rows
union all
select 'grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} WHERE grapes IS NULL) as broken_rows
union all
select 'as_of_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} WHERE as_of IS NULL) as broken_rows
union all
select 'every_bottle_on_order_is_listed' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} AS f WHERE f.is_current AND f.status = 'on_order' AND NOT EXISTS (SELECT 1 FROM {{ ref('mart_on_order') }} AS o WHERE o.bottle_id = f.bottle_id)) AS q(n)) as broken_rows
union all
select 'only_bottles_on_order' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_on_order') }} AS o WHERE NOT EXISTS (SELECT 1 FROM {{ ref('fct_cellar_inventory') }} AS f WHERE f.bottle_id = o.bottle_id AND f.is_current AND f.status = 'on_order')) AS q(n)) as broken_rows
)
where broken_rows > 0
