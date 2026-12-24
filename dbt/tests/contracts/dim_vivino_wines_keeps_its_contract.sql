-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT vivino_key FROM {{ ref('dim_vivino_wines') }} WHERE vivino_key IS NOT NULL GROUP BY vivino_key HAVING COUNT(*) > 1)) as broken_rows
union all
select 'vivino_key_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE vivino_key IS NULL) as broken_rows
union all
select 'vivino_wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE vivino_wine_id IS NULL) as broken_rows
union all
select 'vivino_wine_id_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE vivino_wine_id < 1) as broken_rows
union all
select 'name_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE name IS NULL) as broken_rows
union all
select 'vintage_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE vintage < 1800 OR vintage > 2100) as broken_rows
union all
select 'grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE grapes IS NULL) as broken_rows
union all
select 'abv_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE abv < 0 OR abv > 100) as broken_rows
union all
select 'rating_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE rating < 0 OR rating > 5) as broken_rows
union all
select 'ratings_count_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE ratings_count < 0) as broken_rows
union all
select 'price_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE price_usd < 0) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'sweetness_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE sweetness < 0 OR sweetness > 5) as broken_rows
union all
select 'window_start_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE window_start < 1800 OR window_start > 2200) as broken_rows
union all
select 'window_end_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE window_end < 1800 OR window_end > 2200) as broken_rows
union all
select 'foods_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE foods IS NULL) as broken_rows
union all
select 'fetched_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_vivino_wines') }} WHERE fetched_at IS NULL) as broken_rows
)
where broken_rows > 0
