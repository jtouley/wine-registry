-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT wine_id FROM {{ ref('dim_wines') }} WHERE wine_id IS NOT NULL GROUP BY wine_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'wine_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE wine_id IS NULL) as broken_rows
union all
select 'display_name_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE display_name IS NULL) as broken_rows
union all
select 'producer_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE producer IS NULL) as broken_rows
union all
select 'vintage_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE vintage < 1950) as broken_rows
union all
select 'is_nv_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE is_nv IS NULL) as broken_rows
union all
select 'vintage_status_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE vintage_status IS NULL) as broken_rows
union all
select 'vintage_status_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE vintage_status NOT IN ('stated', 'non_vintage', 'not_on_label', 'unknown')) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE colour NOT IN ('white', 'red', 'rose', 'orange')) as broken_rows
union all
select 'colour_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE colour_basis IS NULL) as broken_rows
union all
select 'colour_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE colour_basis NOT IN ('stated', 'label', 'appellation', 'page', 'grape', 'unknown')) as broken_rows
union all
select 'sweetness_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE sweetness NOT IN ('dry', 'off_dry', 'sweet')) as broken_rows
union all
select 'is_sparkling_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE is_sparkling IS NULL) as broken_rows
union all
select 'appellation_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE appellation_id IS NULL) as broken_rows
union all
select 'appellation_id_exists_in_dim_appellations' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE appellation_id IS NOT NULL AND appellation_id NOT IN (SELECT appellation_id FROM {{ ref('dim_appellations') }} WHERE appellation_id IS NOT NULL)) as broken_rows
union all
select 'country_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE country IS NULL) as broken_rows
union all
select 'grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE grapes IS NULL) as broken_rows
union all
select 'usual_grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE usual_grapes IS NULL) as broken_rows
union all
select 'grapes_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE grapes_basis IS NULL) as broken_rows
union all
select 'grapes_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE grapes_basis NOT IN ('stated', 'appellation', 'unknown')) as broken_rows
union all
select 'soils_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE soils IS NULL) as broken_rows
union all
select 'oak_regime_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE oak_regime NOT IN ('stainless_steel_only', 'unoaked', 'neutral_oak', 'partial_new_oak', 'new_oak', 'concrete_or_amphora')) as broken_rows
union all
select 'facts_from_the_web_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE facts_from_the_web IS NULL) as broken_rows
union all
select 'acidity_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE acidity < 0 OR acidity > 5) as broken_rows
union all
select 'minerality_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE minerality < 0 OR minerality > 5) as broken_rows
union all
select 'body_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE body < 0 OR body > 5) as broken_rows
union all
select 'tannin_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE tannin < 0 OR tannin > 5) as broken_rows
union all
select 'oak_level_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE oak_level < 0 OR oak_level > 5) as broken_rows
union all
select 'fruit_ripeness_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE fruit_ripeness < 0 OR fruit_ripeness > 5) as broken_rows
union all
select 'aromatic_spice_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE aromatic_spice < 0 OR aromatic_spice > 5) as broken_rows
union all
select 'structure_basis_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE structure_basis IS NULL) as broken_rows
union all
select 'structure_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE structure_basis NOT IN ('stated', 'vivino', 'appellation', 'grape', 'label', 'colour', 'unknown')) as broken_rows
union all
select 'stated_axes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE stated_axes IS NULL) as broken_rows
union all
select 'window_source_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE window_source IS NULL) as broken_rows
union all
select 'window_source_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE window_source NOT IN ('owner_override', 'published', 'appellation', 'vivino', 'grape', 'label', 'colour', 'none')) as broken_rows
union all
select 'vintage_shift_years_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE vintage_shift_years IS NULL) as broken_rows
union all
select 'serve_temp_basis_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE serve_temp_basis NOT IN ('stated', 'appellation', 'grape', 'label', 'colour')) as broken_rows
union all
select 'glass_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE glass NOT IN ('burgundy_bowl', 'ap_white', 'bordeaux', 'universal', 'tulip', 'dessert')) as broken_rows
union all
select 'a_grape_is_stated_or_only_usual' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE (len(grapes) > 0) <> (grapes_basis = 'stated') OR (len(usual_grapes) > 0 AND grapes_basis <> 'appellation')) AS q(n)) as broken_rows
union all
select 'stated_axes_are_named' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE structure_basis = 'stated' AND len(stated_axes) = 0) AS q(n)) as broken_rows
union all
select 'a_grape_tells_only_when_it_is_stated' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE grapes_basis <> 'stated' AND 'grape' IN (structure_basis, window_source, coalesce(serve_temp_basis, ''))) AS q(n)) as broken_rows
union all
select 'window_monotonicity' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE window_source <> 'none' AND NOT COALESCE(drink_from <= peak_start AND peak_start <= peak_end AND peak_end <= drink_by, FALSE)) AS q(n)) as broken_rows
union all
select 'peak_not_before_the_vintage' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE peak_start < vintage) AS q(n)) as broken_rows
union all
select 'every_year_says_whether_it_is_an_estimate' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE (drink_from IS NULL) != (drink_from_is_estimate IS NULL) OR (peak_start IS NULL) != (peak_start_is_estimate IS NULL) OR (peak_end IS NULL) != (peak_end_is_estimate IS NULL) OR (drink_by IS NULL) != (drink_by_is_estimate IS NULL)) AS q(n)) as broken_rows
union all
select 'colour_says_where_it_comes_from' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE (colour IS NULL) != (colour_basis = 'unknown')) AS q(n)) as broken_rows
union all
select 'no_computed_window_without_a_colour' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE colour IS NULL AND window_source NOT IN ('none', 'owner_override', 'published')) AS q(n)) as broken_rows
union all
select 'serving_range_in_order' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE serve_temp_min_c > serve_temp_max_c) AS q(n)) as broken_rows
union all
select 'no_window_without_a_vintage' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE vintage_status <> 'stated' AND window_source NOT IN ('none', 'owner_override')) AS q(n)) as broken_rows
union all
select 'vintage_bounds' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_wines') }} WHERE vintage > EXTRACT(YEAR FROM CURRENT_DATE) OR (vintage IS NULL) = (vintage_status = 'stated') OR is_nv <> (vintage_status = 'non_vintage')) AS q(n)) as broken_rows
)
where broken_rows > 0
