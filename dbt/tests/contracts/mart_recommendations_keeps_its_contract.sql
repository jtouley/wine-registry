-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT reference_id FROM {{ ref('mart_recommendations') }} WHERE reference_id IS NOT NULL GROUP BY reference_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'reference_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE reference_id IS NULL) as broken_rows
union all
select 'reference_id_exists_in_dim_reference_wines' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE reference_id IS NOT NULL AND reference_id NOT IN (SELECT reference_id FROM {{ ref('dim_reference_wines') }} WHERE reference_id IS NOT NULL)) as broken_rows
union all
select 'rank_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE rank IS NULL) as broken_rows
union all
select 'rank_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE rank < 1) as broken_rows
union all
select 'title_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE title IS NULL) as broken_rows
union all
select 'score_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE score IS NULL) as broken_rows
union all
select 'structure_similarity_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_recommendations') }} WHERE structure_similarity IS NULL) as broken_rows
)
where broken_rows > 0
