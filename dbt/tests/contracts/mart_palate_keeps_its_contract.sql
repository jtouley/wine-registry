-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT palate_id FROM {{ ref('mart_palate') }} WHERE palate_id IS NOT NULL GROUP BY palate_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'palate_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE palate_id IS NULL) as broken_rows
union all
select 'basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE basis IS NULL) as broken_rows
union all
select 'basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE basis NOT IN ('scored_tastings', 'cold_start')) as broken_rows
union all
select 'wines_used_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE wines_used IS NULL) as broken_rows
union all
select 'wines_used_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE wines_used < 1) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'minerality_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE minerality < 0 OR minerality > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'oak_level_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE oak_level < 0 OR oak_level > 5) as broken_rows
union all
select 'fruit_ripeness_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE fruit_ripeness < 0 OR fruit_ripeness > 5) as broken_rows
union all
select 'aromatic_spice_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE aromatic_spice < 0 OR aromatic_spice > 5) as broken_rows
union all
select 'as_of_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_palate') }} WHERE as_of IS NULL) as broken_rows
)
where broken_rows > 0
