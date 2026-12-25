-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT record_id FROM {{ ref('raw_wine_records') }} WHERE record_id IS NOT NULL GROUP BY record_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'record_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE record_id IS NULL) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'wine_id_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE NOT regexp_matches(wine_id, '^[a-z0-9]+(-[a-z0-9]+)*$')) as broken_rows
union all
select 'source_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE source IS NULL) as broken_rows
union all
select 'source_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE source NOT IN ('owner', 'seed', 'extraction', 'order', 'openfoodfacts')) as broken_rows
union all
select 'photo_sha256_exists_in_raw_bottle_photos' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE photo_sha256 IS NOT NULL AND photo_sha256 NOT IN (SELECT photo_sha256 FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NOT NULL)) as broken_rows
union all
select 'photo_label_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE photo_label < 1) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'vintage_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE vintage < 1950) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE colour NOT IN ('white', 'red', 'rose', 'orange')) as broken_rows
union all
select 'sweetness_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE sweetness NOT IN ('dry', 'off_dry', 'sweet')) as broken_rows
union all
select 'abv_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE abv < 0 OR abv > 25) as broken_rows
union all
select 'barcode_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE NOT regexp_matches(barcode, '^[0-9]{8,14}$')) as broken_rows
union all
select 'oak_regime_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE oak_regime NOT IN ('stainless_steel_only', 'unoaked', 'neutral_oak', 'partial_new_oak', 'new_oak', 'concrete_or_amphora')) as broken_rows
union all
select 'soil_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE soil NOT IN ('kimmeridgian_limestone', 'portlandian_limestone', 'clay_limestone', 'fissured_limestone', 'gravel', 'gravel_limestone', 'sand', 'clay', 'granite', 'pink_granite', 'schist', 'slate', 'volcanic', 'chalk', 'calcareous_marl', 'sandstone', 'loess', 'alluvial', 'galets_roules', 'flint')) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'minerality_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE minerality < 0 OR minerality > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'oak_level_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE oak_level < 0 OR oak_level > 5) as broken_rows
union all
select 'fruit_ripeness_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE fruit_ripeness < 0 OR fruit_ripeness > 5) as broken_rows
union all
select 'aromatic_spice_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE aromatic_spice < 0 OR aromatic_spice > 5) as broken_rows
union all
select 'peak_start_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE peak_start < 1950 OR peak_start > 2200) as broken_rows
union all
select 'peak_end_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE peak_end < 1950 OR peak_end > 2200) as broken_rows
union all
select 'serve_temp_min_c_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE serve_temp_min_c < 0 OR serve_temp_min_c > 30) as broken_rows
union all
select 'serve_temp_max_c_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE serve_temp_max_c < 0 OR serve_temp_max_c > 30) as broken_rows
union all
select 'decant_minutes_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE decant_minutes < 0) as broken_rows
union all
select 'peak_in_order' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE peak_start > peak_end) AS q(n)) as broken_rows
union all
select 'peak_not_before_the_vintage' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE LEAST(peak_start, peak_end) < vintage) AS q(n)) as broken_rows
union all
select 'one_share_for_each_grape' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE grape_shares IS NOT NULL AND (len(grape_shares) IS DISTINCT FROM len(grapes) OR list_count(grape_shares) = 0)) AS q(n)) as broken_rows
union all
select 'shares_are_percent' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE list_min(grape_shares) <= 0 OR list_max(grape_shares) > 100 OR list_sum(grape_shares) > 100 + len(grape_shares) / 2) AS q(n)) as broken_rows
union all
select 'no_share_in_a_grape' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE len(list_filter(grapes, lambda g: regexp_matches(g, '%|(^|[ (])([0-9]{1,2}([.,][0-9]+)?|100)([ ).,;:]|$)'))) > 0) AS q(n)) as broken_rows
union all
select 'vintage_not_in_the_future' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_wine_records') }} WHERE vintage > EXTRACT(YEAR FROM CURRENT_DATE)) AS q(n)) as broken_rows
)
where broken_rows > 0
