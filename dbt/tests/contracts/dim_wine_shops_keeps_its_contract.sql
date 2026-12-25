-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT shop_id FROM {{ ref('dim_wine_shops') }} WHERE shop_id IS NOT NULL GROUP BY shop_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'shop_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE shop_id IS NULL) as broken_rows
union all
select 'name_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE name IS NULL) as broken_rows
union all
select 'listed_as_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE listed_as IS NULL) as broken_rows
union all
select 'listed_as_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE listed_as NOT IN ('beer_wine_spirits_store', 'liquor_store', 'name')) as broken_rows
union all
select 'state_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE NOT regexp_matches(state, '^[A-Z]{2}$')) as broken_rows
union all
select 'zip_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE NOT regexp_matches(zip, '^[0-9]{5}$')) as broken_rows
union all
select 'latitude_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE latitude IS NULL) as broken_rows
union all
select 'latitude_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE latitude < -90 OR latitude > 90) as broken_rows
union all
select 'longitude_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE longitude IS NULL) as broken_rows
union all
select 'longitude_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE longitude < -180 OR longitude > 180) as broken_rows
union all
select 'is_open_stated_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE is_open_stated IS NULL) as broken_rows
union all
select 'confidence_limits' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE confidence < 0 OR confidence > 1) as broken_rows
union all
select 'release_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE release IS NULL) as broken_rows
union all
select 'release_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('dim_wine_shops') }} WHERE NOT regexp_matches(release, '^[0-9]{4}-[0-9]{2}-[0-9]{2}[.][0-9]+$')) as broken_rows
)
where broken_rows > 0
