-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT photo_sha256 FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NOT NULL GROUP BY photo_sha256 HAVING COUNT(*) > 1)) as broken_rows
union all
select 'photo_sha256_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NULL) as broken_rows
union all
select 'photo_sha256_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE NOT regexp_matches(photo_sha256, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'photo_dhash_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE NOT regexp_matches(photo_dhash, '^[a-f0-9]{16}$')) as broken_rows
union all
select 'hf_blob_uri_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE hf_blob_uri IS NULL) as broken_rows
union all
select 'hf_blob_uri_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE NOT regexp_matches(hf_blob_uri, '^hf://datasets/.+/blobs/images/[a-f0-9]{2}/[a-f0-9]{64}\.[a-z]+$')) as broken_rows
union all
select 'media_type_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE media_type IS NULL) as broken_rows
union all
select 'media_type_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE media_type NOT IN ('image/jpeg', 'image/png', 'image/webp', 'image/heic')) as broken_rows
union all
select 'photo_role_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE photo_role IS NULL) as broken_rows
union all
select 'photo_role_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE photo_role NOT IN ('front_label', 'back_label', 'shelf_scan', 'haul_group', 'close_up', 'pour_color')) as broken_rows
union all
select 'extraction_status_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE extraction_status IS NULL) as broken_rows
union all
select 'extraction_status_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE extraction_status NOT IN ('read', 'illegible', 'refused', 'failed', 'skipped')) as broken_rows
union all
select 'near_duplicate_of_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE NOT regexp_matches(near_duplicate_of, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'captured_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE captured_at IS NULL) as broken_rows
union all
select 'captured_at_source_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE captured_at_source IS NULL) as broken_rows
union all
select 'captured_at_source_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE captured_at_source NOT IN ('exif', 'ingest')) as broken_rows
union all
select 'ingested_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_bottle_photos') }} WHERE ingested_at IS NULL) as broken_rows
)
where broken_rows > 0
