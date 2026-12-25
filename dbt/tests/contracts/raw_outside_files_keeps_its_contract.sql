-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT record_id FROM {{ ref('raw_outside_files') }} WHERE record_id IS NOT NULL GROUP BY record_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'record_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE record_id IS NULL) as broken_rows
union all
select 'source_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE source IS NULL) as broken_rows
union all
select 'source_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE NOT regexp_matches(source, '^[a-z][a-z0-9_]*$')) as broken_rows
union all
select 'sha256_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE sha256 IS NULL) as broken_rows
union all
select 'sha256_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE NOT regexp_matches(sha256, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'size_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE size IS NULL) as broken_rows
union all
select 'size_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE size < 0) as broken_rows
union all
select 'url_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE url IS NULL) as broken_rows
union all
select 'url_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE NOT regexp_matches(url, '^https://.+$')) as broken_rows
union all
select 'licence_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE licence IS NULL) as broken_rows
union all
select 'version_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE version IS NULL) as broken_rows
union all
select 'cut_from_sha256_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE NOT regexp_matches(cut_from_sha256, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'cut_from_size_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE cut_from_size < 0) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'a_cut_says_how_it_was_made' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_outside_files') }} WHERE (cut_from_sha256 IS NULL) <> (cut_query IS NULL) OR (cut_from_sha256 IS NULL) <> (cut_from_size IS NULL)) AS q(n)) as broken_rows
)
where broken_rows > 0
