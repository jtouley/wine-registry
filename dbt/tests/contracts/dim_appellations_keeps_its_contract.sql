-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT appellation_id FROM {{ ref('dim_appellations') }} WHERE appellation_id IS NOT NULL GROUP BY appellation_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'appellation_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE appellation_id IS NULL) as broken_rows
union all
select 'name_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE name IS NULL) as broken_rows
union all
select 'level_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE level IS NULL) as broken_rows
union all
select 'level_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE level NOT IN ('country', 'region', 'subregion', 'appellation', 'cru_tier', 'climat')) as broken_rows
union all
select 'parent_id_exists_in_dim_appellations' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE parent_id IS NOT NULL AND parent_id NOT IN (SELECT appellation_id FROM {{ ref('dim_appellations') }} WHERE appellation_id IS NOT NULL)) as broken_rows
union all
select 'country_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE country IS NULL) as broken_rows
union all
select 'region_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE region NOT IN ('Alsace', 'Beaujolais', 'Bordeaux', 'Burgundy', 'Champagne', 'Corsica', 'Jura', 'Languedoc-Roussillon', 'Loire', 'Provence', 'Rhône', 'Savoie', 'Southwest France', 'Abruzzo', 'Alto Adige', 'Campania', 'Emilia-Romagna', 'Friuli-Venezia Giulia', 'Liguria', 'Lombardy', 'Marche', 'Piedmont', 'Puglia', 'Sardinia', 'Sicily', 'Trentino', 'Tuscany', 'Umbria', 'Valle d''Aosta', 'Veneto', 'Basilicata', 'Lazio', 'Calabria', 'Catalonia', 'Galicia', 'Jerez', 'Ribera del Duero', 'Rioja', 'Rueda', 'Bierzo', 'Toro', 'Castilla y León', 'Navarra', 'Campo de Borja', 'Calatayud', 'Cariñena', 'La Mancha', 'Jumilla', 'Yecla', 'Alicante', 'Utiel-Requena', 'Basque Country', 'Douro', 'Vinho Verde', 'Dão', 'Bairrada', 'Alentejo', 'Lisboa', 'Tejo', 'Setúbal', 'Madeira', 'Mosel', 'Nahe', 'Pfalz', 'Rheingau', 'Rheinhessen', 'Baden', 'Franken', 'Ahr', 'Lower Austria', 'Burgenland', 'Styria', 'Vienna', 'California', 'Finger Lakes', 'Oregon', 'Washington', 'Michigan', 'South Australia', 'Victoria', 'Margaret River', 'Hunter Valley', 'Tasmania', 'Marlborough', 'Central Otago', 'Hawke''s Bay', 'Martinborough', 'Waipara Valley', 'Mendoza', 'Salta', 'San Juan', 'Patagonia', 'Central Valley', 'Aconcagua Valley', 'Casablanca Valley', 'San Antonio Valley', 'Limarí Valley', 'Itata Valley', 'Stellenbosch', 'Swartland', 'Western Cape', 'Paarl', 'Franschhoek', 'Constantia', 'Walker Bay', 'Elgin', 'Santorini', 'Nemea', 'Naoussa', 'Tokaj')) as broken_rows
union all
select 'hierarchy_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE hierarchy IS NULL) as broken_rows
union all
select 'aliases_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE aliases IS NULL) as broken_rows
union all
select 'colours_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE colours IS NULL) as broken_rows
union all
select 'grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE grapes IS NULL) as broken_rows
union all
select 'prescribed_grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE prescribed_grapes IS NULL) as broken_rows
union all
select 'prescribed_unknown_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE prescribed_unknown IS NULL) as broken_rows
union all
select 'prescribed_is_complete_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE prescribed_is_complete IS NULL) as broken_rows
union all
select 'soils_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE soils IS NULL) as broken_rows
union all
select 'soils_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE NOT list_has_all(['kimmeridgian_limestone', 'portlandian_limestone', 'clay_limestone', 'fissured_limestone', 'gravel', 'gravel_limestone', 'sand', 'clay', 'granite', 'pink_granite', 'schist', 'slate', 'volcanic', 'chalk', 'calcareous_marl', 'sandstone', 'loess', 'alluvial', 'galets_roules', 'flint'], soils)) as broken_rows
union all
select 'climate_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE climate NOT IN ('cool_continental', 'continental', 'moderate_maritime', 'mediterranean', 'alpine', 'warm_dry')) as broken_rows
union all
select 'pdo_id_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE NOT regexp_matches(pdo_id, '^PDO-[A-Z]{2}-[A-Z]?[0-9]+$')) as broken_rows
union all
select 'source_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE source IS NULL) as broken_rows
union all
select 'source_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE source NOT IN ('ontology', 'pdo_register')) as broken_rows
union all
select 'usual_grapes_are_allowed' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE prescribed_is_complete AND NOT list_has_all(prescribed_grapes, grapes)) AS q(n)) as broken_rows
)
where broken_rows > 0
