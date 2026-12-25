-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT reference_id FROM {{ ref('int_reference_corpus') }} WHERE reference_id IS NOT NULL GROUP BY reference_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'reference_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE reference_id IS NULL) as broken_rows
union all
select 'corpus_required' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE corpus IS NULL) as broken_rows
union all
select 'corpus_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE corpus NOT IN ('winemag', 'xwines', 'vivino')) as broken_rows
union all
select 'title_required' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE title IS NULL) as broken_rows
union all
select 'price_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE price_usd < 0) as broken_rows
union all
select 'text_sha_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE NOT regexp_matches(text_sha, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('int_reference_corpus') }} WHERE colour NOT IN ('white', 'red', 'rose', 'orange')) as broken_rows
)
where broken_rows > 0
