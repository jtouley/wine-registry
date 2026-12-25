-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT photo_sha256, photo_label FROM {{ ref('raw_label_purposes') }} WHERE photo_sha256 IS NOT NULL GROUP BY photo_sha256, photo_label HAVING COUNT(*) > 1)) as broken_rows
union all
select 'photo_sha256_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE photo_sha256 IS NULL) as broken_rows
union all
select 'photo_sha256_exists_in_raw_bottle_photos' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE photo_sha256 IS NOT NULL AND photo_sha256 NOT IN (SELECT photo_sha256 FROM {{ ref('raw_bottle_photos') }} WHERE photo_sha256 IS NOT NULL)) as broken_rows
union all
select 'photo_label_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE photo_label IS NULL) as broken_rows
union all
select 'photo_label_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE photo_label < 1) as broken_rows
union all
select 'purpose_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE purpose IS NULL) as broken_rows
union all
select 'purpose_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE purpose NOT IN ('cellar', 'drinking', 'elsewhere', 'past', 'looking', 'ordered')) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_label_purposes') }} WHERE recorded_at IS NULL) as broken_rows
)
where broken_rows > 0
