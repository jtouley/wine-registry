-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT lookup_id FROM {{ ref('raw_vivino_lookups') }} WHERE lookup_id IS NOT NULL GROUP BY lookup_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'lookup_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE lookup_id IS NULL) as broken_rows
union all
select 'lookup_id_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE NOT regexp_matches(lookup_id, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'capability_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE capability IS NULL) as broken_rows
union all
select 'capability_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE capability NOT IN ('products/search', 'products/explore', 'products/wine')) as broken_rows
union all
select 'options_json_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE options_json IS NULL) as broken_rows
union all
select 'outcome_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE outcome IS NULL) as broken_rows
union all
select 'outcome_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE outcome NOT IN ('answered', 'failed')) as broken_rows
union all
select 'response_json_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE response_json IS NULL) as broken_rows
union all
select 'credits_used_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE credits_used < 0) as broken_rows
union all
select 'fetched_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_vivino_lookups') }} WHERE fetched_at IS NULL) as broken_rows
)
where broken_rows > 0
