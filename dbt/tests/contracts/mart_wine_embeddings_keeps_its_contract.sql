-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT text_sha FROM {{ ref('mart_wine_embeddings') }} WHERE text_sha IS NOT NULL GROUP BY text_sha HAVING COUNT(*) > 1)) as broken_rows
union all
select 'text_sha_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_embeddings') }} WHERE text_sha IS NULL) as broken_rows
union all
select 'text_sha_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_embeddings') }} WHERE NOT regexp_matches(text_sha, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'embedding_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_embeddings') }} WHERE embedding IS NULL) as broken_rows
union all
select 'embedding_model_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_wine_embeddings') }} WHERE embedding_model IS NULL) as broken_rows
)
where broken_rows > 0
