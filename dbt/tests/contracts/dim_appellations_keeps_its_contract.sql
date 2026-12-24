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
select 'region_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE region NOT IN ('Alsace', 'Beaujolais', 'Bordeaux', 'Burgundy', 'Champagne', 'Corsica', 'Jura', 'Languedoc-Roussillon', 'Loire', 'Provence', 'Rhône', 'Savoie', 'Southwest France', 'Abruzzo', 'Alto Adige', 'Campania', 'Emilia-Romagna', 'Friuli-Venezia Giulia', 'Liguria', 'Lombardy', 'Marche', 'Piedmont', 'Puglia', 'Sardinia', 'Sicily', 'Trentino', 'Tuscany', 'Umbria', 'Valle d''Aosta', 'Veneto', 'Catalonia', 'Galicia', 'Jerez', 'Ribera del Duero', 'Rioja', 'Rueda', 'Douro', 'Vinho Verde', 'Mosel', 'Nahe', 'Pfalz', 'Rheingau', 'Rheinhessen', 'Lower Austria', 'Burgenland', 'California', 'Finger Lakes', 'Oregon', 'Washington', 'South Australia', 'Victoria', 'Marlborough', 'Central Otago', 'Mendoza', 'Central Valley', 'Stellenbosch', 'Swartland')) as broken_rows
union all
select 'hierarchy_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE hierarchy IS NULL) as broken_rows
union all
select 'aliases_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE aliases IS NULL) as broken_rows
union all
select 'colours_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE colours IS NULL) as broken_rows
union all
select 'grapes_required' as rule, (SELECT COUNT(*) FROM {{ ref('dim_appellations') }} WHERE grapes IS NULL) as broken_rows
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
)
where broken_rows > 0
