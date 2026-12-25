-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT note_id FROM {{ ref('fct_tasting_notes') }} WHERE note_id IS NOT NULL GROUP BY note_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'note_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE note_id IS NULL) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'display_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE display_name IS NULL) as broken_rows
union all
select 'photo_sha256_exists_in_raw_bottle_photos' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE photo_sha256 IS NOT NULL AND photo_sha256 NOT IN (SELECT photo_sha256 FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NOT NULL)) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'minerality_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE minerality < 0 OR minerality > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'oak_perception_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE oak_perception < 0 OR oak_perception > 5) as broken_rows
union all
select 'finish_length_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE finish_length < 0 OR finish_length > 5) as broken_rows
union all
select 'personal_score_10_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE personal_score_10 < 0 OR personal_score_10 > 10) as broken_rows
union all
select 'menu_price_usd_limits' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE menu_price_usd < 0) as broken_rows
union all
select 'menu_price_for_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE menu_price_for NOT IN ('glass', 'bottle')) as broken_rows
union all
select 'is_faulty_required' as rule, (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} WHERE is_faulty IS NULL) as broken_rows
union all
select 'bottle_exists' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_tasting_notes') }} AS n WHERE n.bottle_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {{ ref('fct_cellar_inventory') }} AS b WHERE b.bottle_id = n.bottle_id)) AS q(n)) as broken_rows
)
where broken_rows > 0
