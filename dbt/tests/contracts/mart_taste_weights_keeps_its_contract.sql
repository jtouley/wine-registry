-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT evidence_id FROM {{ ref('mart_taste_weights') }} WHERE evidence_id IS NOT NULL GROUP BY evidence_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'evidence_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE evidence_id IS NULL) as broken_rows
union all
select 'source_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE source IS NULL) as broken_rows
union all
select 'source_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE source NOT IN ('aspect', 'origin', 'habit')) as broken_rows
union all
select 'direction_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE direction IS NULL) as broken_rows
union all
select 'direction_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE direction < -1 OR direction > 1) as broken_rows
union all
select 'weight_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE weight IS NULL) as broken_rows
union all
select 'weight_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE weight < 0) as broken_rows
union all
select 'is_earlier_favourite_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE is_earlier_favourite IS NULL) as broken_rows
union all
select 'wine_kinds_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_taste_weights') }} WHERE wine_kinds IS NULL) as broken_rows
)
where broken_rows > 0
