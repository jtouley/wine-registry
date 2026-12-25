-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT bottle_id FROM {{ ref('mart_cellar_current') }} WHERE bottle_id IS NOT NULL GROUP BY bottle_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'bottle_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE bottle_id IS NULL) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'display_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE display_name IS NULL) as broken_rows
union all
select 'is_sparkling_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE is_sparkling IS NULL) as broken_rows
union all
select 'grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE grapes IS NULL) as broken_rows
union all
select 'usual_grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE usual_grapes IS NULL) as broken_rows
union all
select 'grapes_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE grapes_basis IS NULL) as broken_rows
union all
select 'unknown_grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE unknown_grapes IS NULL) as broken_rows
union all
select 'facts_from_the_web_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE facts_from_the_web IS NULL) as broken_rows
union all
select 'status_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE status IS NULL) as broken_rows
union all
select 'status_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE status NOT IN ('in_cellar', 'opened')) as broken_rows
union all
select 'storage_temp_c_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE storage_temp_c IS NULL) as broken_rows
union all
select 'storage_temp_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE storage_temp_basis IS NULL) as broken_rows
union all
select 'window_source_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE window_source IS NULL) as broken_rows
union all
select 'drink_status_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE drink_status NOT IN ('HOLD', 'EARLY_WINDOW', 'PEAK', 'DRINK_SOON', 'PAST_PEAK')) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'minerality_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE minerality < 0 OR minerality > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'oak_level_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE oak_level < 0 OR oak_level > 5) as broken_rows
union all
select 'fruit_ripeness_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE fruit_ripeness < 0 OR fruit_ripeness > 5) as broken_rows
union all
select 'aromatic_spice_limits' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE aromatic_spice < 0 OR aromatic_spice > 5) as broken_rows
union all
select 'structure_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE structure_basis IS NULL) as broken_rows
union all
select 'stated_axes_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE stated_axes IS NULL) as broken_rows
union all
select 'needs_review_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE needs_review IS NULL) as broken_rows
union all
select 'as_of_required' as rule, (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE as_of IS NULL) as broken_rows
union all
select 'a_name_means_one_unit' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM (SELECT storage_name FROM {{ ref('mart_cellar_current') }} WHERE storage_name IS NOT NULL GROUP BY storage_name HAVING COUNT(DISTINCT storage_unit) > 1)) AS q(n)) as broken_rows
union all
select 'every_bottle_is_listed' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('fct_cellar_inventory') }} AS f WHERE f.is_current AND f.status IN ('in_cellar', 'opened') AND NOT EXISTS (SELECT 1 FROM {{ ref('mart_cellar_current') }} AS c WHERE c.bottle_id = f.bottle_id)) AS q(n)) as broken_rows
union all
select 'only_bottles_that_are_here' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} AS c WHERE NOT EXISTS (SELECT 1 FROM {{ ref('fct_cellar_inventory') }} AS f WHERE f.bottle_id = c.bottle_id AND f.is_current AND f.status IN ('in_cellar', 'opened'))) AS q(n)) as broken_rows
union all
select 'every_year_says_whether_it_is_an_estimate' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} WHERE (drink_from IS NULL) != (drink_from_is_estimate IS NULL) OR (peak_start IS NULL) != (peak_start_is_estimate IS NULL) OR (peak_end IS NULL) != (peak_end_is_estimate IS NULL) OR (drink_by IS NULL) != (drink_by_is_estimate IS NULL)) AS q(n)) as broken_rows
union all
select 'needs_review_is_what_the_queue_asks' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('mart_cellar_current') }} AS c WHERE c.needs_review <> EXISTS (SELECT 1 FROM {{ ref('mart_review_queue') }} AS q WHERE q.wine_id = c.wine_id AND q.severity = 'blocks_enrichment')) AS q(n)) as broken_rows
)
where broken_rows > 0
