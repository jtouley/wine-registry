-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT reference_id FROM {{ ref('dim_reference_wines') }} WHERE reference_id IS NOT NULL GROUP BY reference_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'reference_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE reference_id IS NULL) as broken_rows
union all
select 'corpus_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE corpus IS NULL) as broken_rows
union all
select 'corpus_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE corpus NOT IN ('winemag', 'winesensed', 'vivino')) as broken_rows
union all
select 'title_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE title IS NULL) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE colour NOT IN ('white', 'red', 'rose', 'orange')) as broken_rows
union all
select 'price_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE price_usd < 0) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'minerality_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE minerality < 0 OR minerality > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'oak_level_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE oak_level < 0 OR oak_level > 5) as broken_rows
union all
select 'fruit_ripeness_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE fruit_ripeness < 0 OR fruit_ripeness > 5) as broken_rows
union all
select 'aromatic_spice_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE aromatic_spice < 0 OR aromatic_spice > 5) as broken_rows
union all
select 'structure_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE structure_basis IS NULL) as broken_rows
union all
select 'structure_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_reference_wines') }} WHERE structure_basis NOT IN ('vivino', 'grape', 'unknown')) as broken_rows
)
where broken_rows > 0
